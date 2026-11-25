from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.routes.test_runs import require_api_key
from app.db.session import get_session
from app.services.baseline import get_baseline

router = APIRouter(prefix="/api/v1/baselines", dependencies=[Depends(require_api_key)])


@router.get("/{service}")
def get(service: str, environment: str = "staging", db: Session = Depends(get_session)):
    b = get_baseline(db, service, environment)
    if b is None:
        raise HTTPException(404, "no baseline")
    return {"service": b.service, "environment": b.environment, "run_id": b.run_id, "metrics": b.metrics}
