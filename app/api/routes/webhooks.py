import hashlib
import hmac

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.ai.client import LLM, make_llm
from app.config import settings
from app.db.models import AuditLog, TestRun
from app.db.session import get_session
from app.services.test_run_service import plan_run

router = APIRouter(prefix="/api/v1/webhooks")

TRIGGER_LABEL = "performance-test"


def get_llm() -> LLM:
    if settings.FAKE_LLM:  # local demo without an OpenAI key
        from app.ai.fake import FakeLLM

        return FakeLLM()
    return make_llm(settings.LLM_PROVIDER)


def _signature_ok(body: bytes, header: str) -> bool:
    if not settings.JIRA_WEBHOOK_SECRET:  # fail closed
        return False
    want = "sha256=" + hmac.new(settings.JIRA_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, header)


@router.post("/jira", status_code=202)
async def jira(
    request: Request,
    background: BackgroundTasks,
    x_hub_signature: str = Header(default=""),
    db: Session = Depends(get_session),
    llm: LLM = Depends(get_llm),
):
    body = await request.body()
    if not _signature_ok(body, x_hub_signature):
        raise HTTPException(401, "invalid signature")

    issue = (await request.json()).get("issue") or {}
    key, fields = issue.get("key"), issue.get("fields") or {}
    if not key or TRIGGER_LABEL not in (fields.get("labels") or []):
        return {"status": "ignored"}

    run_id = f"perf-{key}"  # one run per issue: a repeated webhook is a no-op
    if db.get(TestRun, run_id):
        return {"status": "duplicate", "run_id": run_id}
    db.add(TestRun(id=run_id, jira_issue=key, status="created"))
    db.add(AuditLog(run_id=run_id, actor="jira", action="webhook"))
    db.commit()

    text = f"{fields.get('summary', '')}\n\n{fields.get('description') or ''}"
    background.add_task(plan_run, run_id, key, text, llm)
    return {"status": "accepted", "run_id": run_id}
