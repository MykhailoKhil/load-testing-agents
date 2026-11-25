from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.routes.test_runs import require_api_key
from app.db.models import Job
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
