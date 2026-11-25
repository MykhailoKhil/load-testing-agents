from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.routes.test_runs import require_api_key
from datetime import datetime, timezone

from app.db.models import Job, TestRun
from app.db.session import get_session
from app.execution.policy import TARGETS

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_api_key)])


@router.get("/jobs")
def jobs(db: Session = Depends(get_session)):
    """Queue health: how many jobs per status, and the latest failures."""
    counts = dict(db.query(Job.status, func.count()).group_by(Job.status).all())
    failed = db.query(Job).filter(Job.status == "failed").order_by(Job.id.desc()).limit(10).all()
    return {"counts": counts, "recent_failed": [{"id": j.id, "kind": j.kind, "run_id": j.run_id, "error": j.error} for j in failed]}


@router.get("/targets")
def targets():
    """What a test may hit and with which limits. Never returns secrets or the env var names that hold them."""
    return {name: {"environments": sorted(e.value for e in t.allowed_environments), "max_tps": t.max_tps,
                   "max_duration_seconds": t.max_duration_seconds, "max_workers": t.max_workers, "sandbox": t.sandbox,
                   "auth": t.auth_type, "test_users": bool(t.users_file), "openapi": bool(t.openapi_url)}
            for name, t in TARGETS.items()}


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(db: Session = Depends(get_session)):
    """The platform's own health in Prometheus text format (same X-API-Key as the rest). An alert on
    aipts_oldest_queued_job_age_seconds growing means nothing is picking up work."""
    runs = dict(db.query(TestRun.status, func.count()).group_by(TestRun.status).all())
    jobs_by = dict(db.query(Job.status, func.count()).group_by(Job.status).all())
    oldest = db.query(func.min(Job.created_at)).filter(Job.status == "queued").scalar()
    age = 0.0
    if oldest is not None:
        oldest = oldest if oldest.tzinfo else oldest.replace(tzinfo=timezone.utc)  # SQLite drops the timezone
        age = max(0.0, (datetime.now(timezone.utc) - oldest).total_seconds())
    lines = ["# HELP aipts_runs Test runs by status", "# TYPE aipts_runs gauge",
             *[f'aipts_runs{{status="{s}"}} {n}' for s, n in sorted(runs.items())],
             "# HELP aipts_jobs Queue jobs by status", "# TYPE aipts_jobs gauge",
             *[f'aipts_jobs{{status="{s}"}} {n}' for s, n in sorted(jobs_by.items())],
             "# HELP aipts_oldest_queued_job_age_seconds Age of the oldest job still waiting (0 when the queue is empty)",
             "# TYPE aipts_oldest_queued_job_age_seconds gauge", f"aipts_oldest_queued_job_age_seconds {age:.0f}",
             "# HELP aipts_running_tests Load tests running now", "# TYPE aipts_running_tests gauge",
             f"aipts_running_tests {runs.get('running', 0)}"]
    return "\n".join(lines) + "\n"
