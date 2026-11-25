import json
import logging
from pathlib import Path

from sqlalchemy import select

from app.agents.graph import build_graph
from app.ai.client import LLM
from app.agents.analyst import analyst_agent
from app.analysis.rules import analyze
from app.config import settings
from app.db.models import AuditLog, Job, TestRun
from app.execution.policy import TARGETS
from app.monitoring.prometheus import PrometheusClient
from app.analysis.review import review_plan, summarize
from app.services.context import confluence_context
from app.redact import redact, safe_error
from app.services.metadata import build_metadata
from app.services.notify import notify_jira
from app.services.report import build_report
from app.services.baseline import detect_regression, get_baseline
from app.schemas.execution_spec import TestRunSpec
from app.db.session import SessionLocal

logger = logging.getLogger(__name__)


def artifact_dir(run_id: str) -> Path:
    """The run's folder, guaranteed to be inside ARTIFACTS_DIR even if a run id were ever malformed."""
    base = Path(settings.ARTIFACTS_DIR).resolve()
    out = (base / run_id).resolve()
    if base not in out.parents:
        raise ValueError(f"unsafe run id: {run_id!r}")
    return out


def _notify(db, run_id: str, issue_key: str | None, text: str) -> None:
    """Tell the Jira issue what happened. A notification failure is logged, never fatal."""
    try:
        if notify_jira(issue_key, redact(text)):
            db.add(AuditLog(run_id=run_id, actor="system", action="jira-comment"))
    except Exception as e:
        db.add(AuditLog(run_id=run_id, actor="system", action=f"jira-comment-failed: {type(e).__name__}"[:100]))


def plan_run(run_id: str, jira_issue: str, issue_text: str, llm: LLM) -> None:
    """Run Requirements -> Designer and store the plan, or the failure. Never raises."""
    # shortcut: FastAPI BackgroundTasks, lost on restart; move to Celery when runs must survive it.
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        try:
            context_text, context_notes = confluence_context(issue_text)
            out = build_graph(llm).invoke(
                {"run_id": run_id, "jira_issue": jira_issue, "issue_text": issue_text, "context_text": context_text,
                 "requirements": None, "test_plan": None}
            )
            plan = out["test_plan"]
            notes = context_notes + (out.get("openapi_notes") or [])
            run.spec, run.service, run.environment = plan, plan["service"], plan["environment"]
            run.review = review_plan(TestRunSpec.model_validate(plan))
            run.status, action = "pending_plan_approval", "plan-ready"
        except Exception as e:  # the failure is data for the human, not a crash
            run.status, run.error, action = "failed", safe_error(e), "plan-failed"
        db.add(AuditLog(run_id=run_id, actor="system", action=action))
        if run.status == "pending_plan_approval":
            s = run.spec
            _notify(db, run_id, jira_issue,
                    f"Test plan ready for {s['service']} ({s['environment']}): "
                    f"{s['method']} {s['path']}, peak {max(x['target_tps'] for x in s['stages'])} tps, "
                    f"{sum(x['duration_seconds'] for x in s['stages'])}s. Run id: {run_id}. "
                    f"Approve via POST /api/v1/test-runs/{run_id}/approve-plan."
                    + (f" Notes: {'; '.join(notes)}." if notes else "") + " " + summarize(run.review))
        else:
            _notify(db, run_id, jira_issue, f"Test planning failed for {run_id}: {run.error}")
        db.commit()


def collect_infra(spec: TestRunSpec, window_seconds: int) -> dict | None:
    if not settings.PROMETHEUS_URL:
        return None
    t = TARGETS[spec.target_id]
    return PrometheusClient(settings.PROMETHEUS_URL).service_metrics(t.namespace, t.pod_regex, window_seconds)


def collect_infra_series(spec: TestRunSpec, timeline: dict) -> dict | None:
    """Infrastructure time series for the run's window, to line up with the latency history."""
    if not settings.PROMETHEUS_URL or not timeline or not timeline.get("start_ts"):
        return None
    t = TARGETS[spec.target_id]
    seconds = timeline["seconds"]
    step = max(5, -(-seconds // 300))  # at most about 300 points per metric
    return PrometheusClient(settings.PROMETHEUS_URL).range_metrics(
        t.namespace, t.pod_regex, timeline["start_ts"], timeline["start_ts"] + seconds, step=step, window=max(15, step * 3))


def execute_run(run_id: str, runner, infra_collector=collect_infra, llm_factory=None,
                series_collector=collect_infra_series) -> None:
    """Run the approved spec and store results or the failure. Never raises."""
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        try:
            spec = TestRunSpec.model_validate(run.spec)
            base_url = TARGETS[spec.target_id].base_url
            result = runner(spec, base_url, artifact_dir(run_id))
            try:  # missing infra data must never fail a finished load test
                infra = infra_collector(spec, sum(s.duration_seconds for s in spec.stages))
                if infra is not None:
                    result["infrastructure"] = infra
            except Exception as e:
                result["infrastructure_error"] = safe_error(e, 300)
            try:  # time series let us say what moved when the latency broke
                series = series_collector(spec, result.get("timeline"))
                if series:
                    result["infrastructure_series"] = series
            except Exception as e:
                result["infrastructure_series_error"] = safe_error(e, 300)
            base = get_baseline(db, run.service, run.environment)
            if base is not None:
                if base.metrics.get("stages") == spec.model_dump(mode="json")["stages"]:
                    result["baseline"] = {"run_id": base.run_id, **detect_regression(base.metrics, result)}
                else:
                    result["baseline"] = {"run_id": base.run_id, "comparable": False,
                                          "reason": "workload differs from the baseline run"}
            try:  # a reporting bug must never discard a finished load test
                findings = analyze(spec, result)
                result["findings"] = findings
                analysis = None
                if llm_factory is not None:  # the AI summary is optional; findings and numbers are not
                    try:
                        analysis = analyst_agent(result, findings, llm_factory()).model_dump()
                    except Exception as e:
                        result["analysis_error"] = safe_error(e, 300)
                result["analysis"] = analysis
                run.report = build_report(run_id, spec, result, findings, analysis)
                out = artifact_dir(run_id)
                out.mkdir(parents=True, exist_ok=True)
                (out / "report.md").write_text(run.report)
            except Exception as e:
                result["report_error"] = safe_error(e, 300)
            run.result = result
            run.status, action = "finished", "run-finished"
        except Exception as e:
            run.status, run.error, action = "failed", safe_error(e), "run-failed"
        with db.no_autoflush:  # read the committed status without writing our pending outcome first
            current = db.scalar(select(TestRun.status).where(TestRun.id == run_id))
            final = "cancelled" if current == "cancelled" else run.status
            try:  # the fingerprint of the run, next to its artifacts; a write problem never changes the outcome
                out = artifact_dir(run_id)
                out.mkdir(parents=True, exist_ok=True)
                started = db.scalar(select(Job.started_at).where(Job.run_id == run_id, Job.kind == "execute").order_by(Job.id.desc()))
                meta = build_metadata(run_id, TestRunSpec.model_validate(run.spec), final, started, run.approved_by,
                                      run.plan_approved_by, None if final == "cancelled" else run.result)
                (out / "metadata.json").write_text(json.dumps(meta, indent=2, default=str))
            except Exception:
                logger.exception("could not write metadata.json for %s", run_id)
        if current == "cancelled":  # a cancel landed while the test was running
            run.status, run.result, run.report, run.error = "cancelled", None, None, None  # partial numbers must not look like a result
            db.add(AuditLog(run_id=run_id, actor="system", action="run-stopped"))
            db.commit()
            return
        db.add(AuditLog(run_id=run_id, actor="system", action=action))
        if run.status == "finished" and run.report:
            _notify(db, run_id, run.jira_issue, run.report)
        elif run.status == "failed":
            _notify(db, run_id, run.jira_issue, f"Performance test {run_id} failed: {run.error}")
        db.commit()
