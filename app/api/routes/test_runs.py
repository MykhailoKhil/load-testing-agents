from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth import Principal, actor_name, require
from app.config import settings
from app.db.models import AuditLog, TestRun
from app.db.session import get_session
from app.execution import runner as runner_module
from app.execution.locust import template_hash
from app.execution.policy import TARGETS, Approval, PolicyError, resolve_auth, resolve_users, validate_execution_policy
from app.schemas.execution_spec import TestRunSpec
from app.services.baseline import set_baseline
from app.ai.factory import get_llm
from app.integrations.jira.client import JiraClient
from app.services.intake import issue_text
from app.services.jobs import drain, enqueue


require_api_key = require("viewer")  # every endpoint needs at least a valid key; mutating ones also need a role


router = APIRouter(prefix="/api/v1/test-runs", dependencies=[Depends(require_api_key)])

PENDING, PLAN_OK, EXEC_OK, REJECTED, CANCELLED = (
    "pending_plan_approval", "plan_approved", "execution_approved", "rejected", "cancelled",
)
TERMINAL = {REJECTED, CANCELLED, "failed"}


class CreateRun(BaseModel):
    spec: TestRunSpec
    jira_issue: str | None = None


class Actor(BaseModel):
    approved_by: str | None = None  # only used with the shared API key; a personal key decides who you are


def _expired(ts: datetime | None) -> bool:
    if ts is None:
        return True
    if ts.tzinfo is None:  # SQLite drops the timezone
        ts = ts.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - ts > timedelta(seconds=settings.APPROVAL_TTL_SECONDS)


def _get(db: Session, run_id: str) -> TestRun:
    run = db.get(TestRun, run_id)
    if run is None:
        raise HTTPException(404, "test run not found")
    return run


def _move(db: Session, run: TestRun, actor: str, action: str, *, expect: set[str], to: str) -> None:
    if run.status not in expect:
        raise HTTPException(409, f"cannot {action} from status {run.status}")
    run.status = to
    db.add(AuditLog(run_id=run.id, actor=actor, action=action))
    db.commit()


def _view(run: TestRun) -> dict:
    return {
        "id": run.id, "status": run.status, "service": run.service,
        "environment": run.environment, "jira_issue": run.jira_issue,
        "approved_by": run.approved_by, "spec": run.spec, "review": run.review, "error": run.error, "result": run.result,
    }


@router.post("", status_code=201)
def create(body: CreateRun, who: Principal = Depends(require("operator")), db: Session = Depends(get_session)):
    if db.get(TestRun, body.spec.run_id):
        raise HTTPException(409, "run_id already exists")
    run = TestRun(
        id=body.spec.run_id, jira_issue=body.jira_issue, service=body.spec.service,
        environment=body.spec.environment.value, status=PENDING,
        spec=body.spec.model_dump(mode="json"),
    )
    db.add(run)
    db.add(AuditLog(run_id=run.id, actor=who.name if who.trusted_identity else "system", action="create"))
    db.commit()
    return _view(run)


@router.get("")
def list_runs(status: str | None = None, limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_session)):
    """Newest first. A summary per run; ask for one run to see its plan, review, results and error."""
    q = db.query(TestRun).order_by(TestRun.created_at.desc(), TestRun.id.desc())
    if status:
        q = q.filter(TestRun.status == status)
    return [{"id": r.id, "status": r.status, "service": r.service, "environment": r.environment,
             "jira_issue": r.jira_issue, "created_at": r.created_at, "error": r.error} for r in q.limit(limit).all()]


@router.get("/{run_id}/audit")
def audit(run_id: str, db: Session = Depends(get_session)):
    _get(db, run_id)
    rows = db.query(AuditLog).filter(AuditLog.run_id == run_id).order_by(AuditLog.id).all()
    return [{"at": a.at, "actor": a.actor, "action": a.action} for a in rows]


@router.get("/{run_id}")
def get(run_id: str, db: Session = Depends(get_session)):
    return _view(_get(db, run_id))


@router.get("/{run_id}/plan")
def plan(run_id: str, db: Session = Depends(get_session)):
    spec = _get(db, run_id).spec
    if spec is None:
        raise HTTPException(409, "plan not ready")
    return spec


@router.post("/{run_id}/approve-plan")
def approve_plan(run_id: str, body: Actor = Actor(), who: Principal = Depends(require("approver")), db: Session = Depends(get_session)):
    name = actor_name(who, body.approved_by)
    run = _get(db, run_id)
    if run.status != PENDING:
        raise HTTPException(409, f"cannot approve-plan from status {run.status}")
    run.plan_fingerprint = TestRunSpec.model_validate(run.spec).fingerprint()
    run.plan_approved_at = datetime.now(timezone.utc)
    run.plan_approved_by = name
    _move(db, run, name, "approve-plan", expect={PENDING}, to=PLAN_OK)
    return _view(run)


@router.post("/{run_id}/approve-execution")
def approve_execution(run_id: str, body: Actor = Actor(), who: Principal = Depends(require("approver")), db: Session = Depends(get_session)):
    name = actor_name(who, body.approved_by)
    run = _get(db, run_id)
    if run.status != PLAN_OK:
        raise HTTPException(409, f"cannot approve-execution from status {run.status}")
    if settings.REQUIRE_TWO_PERSON_APPROVAL and run.plan_approved_by == name:
        raise HTTPException(403, "two-person rule: the execution must be approved by someone other than who approved the plan")
    if _expired(run.plan_approved_at):
        raise HTTPException(409, "plan approval expired, approve the plan again")
    spec = TestRunSpec.model_validate(run.spec)
    try:
        validate_execution_policy(spec, Approval(name, run.plan_fingerprint or ""),
                                  current_script_sha=template_hash())
    except PolicyError as e:
        raise HTTPException(422, str(e))
    run.approved_by = name
    run.exec_approved_at = datetime.now(timezone.utc)
    _move(db, run, name, "approve-execution", expect={PLAN_OK}, to=EXEC_OK)
    return _view(run)


def get_runner():
    return runner_module.select_runner()


def stop(run_id: str) -> bool:
    return runner_module.stop(run_id)


@router.post("/{run_id}/start", status_code=202)
def start(run_id: str, background: BackgroundTasks, body: Actor = Actor(), who: Principal = Depends(require("operator")),
          db: Session = Depends(get_session), runner=Depends(get_runner)):
    name = actor_name(who, body.approved_by)
    run = _get(db, run_id)
    if run.status != EXEC_OK:
        raise HTTPException(409, f"cannot start from status {run.status}")
    if _expired(run.exec_approved_at):
        raise HTTPException(409, "execution approval expired, approve execution again")
    spec = TestRunSpec.model_validate(run.spec)
    try:  # the engine re-checks everything itself right before it runs
        validate_execution_policy(spec, Approval(run.approved_by or "", run.plan_fingerprint or ""),
                                  current_script_sha=template_hash())
    except PolicyError as e:
        raise HTTPException(422, str(e))
    running = [TestRunSpec.model_validate(r.spec) for r in db.query(TestRun).filter(TestRun.status == "running").all()]
    peak = max(s.target_tps for s in spec.stages)
    # shortcut: check-then-set, two simultaneous starts can both pass. Add a DB lock when runs go multi-worker.
    if len(running) >= settings.MAX_PARALLEL_RUNS:
        raise HTTPException(409, f"parallel run limit reached ({settings.MAX_PARALLEL_RUNS})")
    if sum(max(s2.target_tps for s2 in r.stages) for r in running) + peak > settings.MAX_TOTAL_TPS:
        raise HTTPException(409, f"global TPS budget exceeded ({settings.MAX_TOTAL_TPS})")
    try:  # fail now, not after the test is queued, if the credentials are not configured
        resolve_auth(TARGETS[spec.target_id])
        resolve_users(TARGETS[spec.target_id], spec)
    except PolicyError as e:
        raise HTTPException(422, str(e))
    enqueue(db, "execute", run_id)  # committed together with the status change: no "running" run without a job
    _move(db, run, name, "start", expect={EXEC_OK}, to="running")
    if settings.WORKER_MODE == "inline":  # tests: run it right after the response, with the injected runner
        background.add_task(drain, runner, get_llm)
    return _view(run)


@router.get("/{run_id}/results")
def results(run_id: str, db: Session = Depends(get_session)):
    run = _get(db, run_id)
    if run.result is None:
        raise HTTPException(409, f"no results (status {run.status})")
    return run.result


@router.get("/{run_id}/report", response_class=PlainTextResponse)
def report(run_id: str, db: Session = Depends(get_session)):
    run = _get(db, run_id)
    if run.report is None:
        raise HTTPException(409, f"no report (status {run.status})")
    return run.report


@router.post("/{run_id}/set-baseline")
def make_baseline(run_id: str, body: Actor = Actor(), who: Principal = Depends(require("operator")), db: Session = Depends(get_session)):
    name = actor_name(who, body.approved_by)
    run = _get(db, run_id)
    if run.status != "finished" or run.result is None:
        raise HTTPException(409, f"only a finished run can be a baseline (status {run.status})")
    if not run.result.get("sla", {}).get("passed"):
        raise HTTPException(409, "run did not meet its SLA, refusing to make it the baseline")
    b = set_baseline(db, run)
    db.add(AuditLog(run_id=run.id, actor=name, action="set-baseline"))
    db.commit()
    return {"service": b.service, "environment": b.environment, "run_id": b.run_id, "metrics": b.metrics}


@router.post("/{run_id}/reject")
def reject(run_id: str, body: Actor = Actor(), who: Principal = Depends(require("approver")), db: Session = Depends(get_session)):
    name = actor_name(who, body.approved_by)
    run = _get(db, run_id)
    _move(db, run, name, "reject", expect={PENDING, PLAN_OK}, to=REJECTED)
    return _view(run)


REPLANNABLE = {"failed", REJECTED, PENDING, PLAN_OK, EXEC_OK}


@router.post("/{run_id}/replan", status_code=202)
def replan(run_id: str, background: BackgroundTasks, body: Actor = Actor(), who: Principal = Depends(require("operator")),
           db: Session = Depends(get_session), llm=Depends(get_llm)):
    """Plan again from the current text of the Jira issue (it was edited, or planning failed). Approvals are dropped."""
    name = actor_name(who, body.approved_by)
    run = _get(db, run_id)
    if run.status not in REPLANNABLE:
        raise HTTPException(409, f"cannot replan from status {run.status}")
    if not run.jira_issue:
        raise HTTPException(409, "run has no Jira issue to read the text from")
    if not (settings.JIRA_BASE_URL and settings.JIRA_EMAIL and settings.JIRA_API_TOKEN):
        raise HTTPException(409, "Jira is not configured (JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN)")
    try:  # never fall back to old text: the point is to plan from the new one
        fields = JiraClient(settings.JIRA_BASE_URL, settings.JIRA_EMAIL, settings.JIRA_API_TOKEN).get_issue(run.jira_issue).get("fields") or {}
    except httpx.HTTPError as e:
        raise HTTPException(502, f"cannot read {run.jira_issue} from Jira: {type(e).__name__}")
    run.spec = run.review = run.error = run.plan_fingerprint = None
    run.approved_by = run.plan_approved_by = run.plan_approved_at = run.exec_approved_at = None
    run.status = "created"
    db.add(AuditLog(run_id=run.id, actor=name, action="replan"))
    enqueue(db, "plan", run.id, {"issue_key": run.jira_issue, "text": issue_text(fields)})
    db.commit()
    if settings.WORKER_MODE == "inline":
        background.add_task(drain, None, lambda: llm)
    return _view(run)


@router.post("/{run_id}/cancel")
def cancel(run_id: str, body: Actor = Actor(), who: Principal = Depends(require("operator")), db: Session = Depends(get_session)):
    name = actor_name(who, body.approved_by)
    run = _get(db, run_id)
    if run.status in TERMINAL:
        raise HTTPException(409, f"already {run.status}")
    was_running = run.status == "running"
    _move(db, run, name, "cancel", expect={"created", PENDING, PLAN_OK, EXEC_OK, "running"}, to=CANCELLED)
    if was_running:
        stop(run.id)  # status is already committed, so execute_run sees "cancelled" when the process exits
    return _view(run)


@router.post("/stop-all")
def stop_all(body: Actor = Actor(), who: Principal = Depends(require("operator")), db: Session = Depends(get_session)):
    name = actor_name(who, body.approved_by)
    """Emergency stop: cancel every running test."""
    stopped = []
    for run in db.query(TestRun).filter(TestRun.status == "running").all():
        _move(db, run, name, "emergency-stop", expect={"running"}, to=CANCELLED)
        stop(run.id)
        stopped.append(run.id)
    return {"stopped": stopped}
