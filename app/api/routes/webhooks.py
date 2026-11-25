import hashlib
import hmac
import json
import re

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.ai.client import LLM
from app.ai.factory import get_llm  # noqa: F401  (re-exported: tests override it through this module)
from app.config import settings
from app.db.models import AuditLog, TestRun
from app.db.session import get_session
from app.services.jobs import drain, enqueue

router = APIRouter(prefix="/api/v1/webhooks")

TRIGGER_LABEL = "performance-test"


MAX_WEBHOOK_BYTES = 1_000_000
_JIRA_KEY = re.compile(r"^[A-Z][A-Z0-9_]{1,19}-\d{1,9}$")  # becomes part of the run id, which becomes a directory name


async def _read_limited(request: Request) -> bytes:
    if int(request.headers.get("content-length") or 0) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "webhook body too large")
    chunks, size = [], 0
    async for chunk in request.stream():  # a body without Content-Length is counted as it arrives
        size += len(chunk)
        if size > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "webhook body too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _signature_ok(body: bytes, header: str) -> bool:
    if not settings.JIRA_WEBHOOK_SECRET:  # fail closed
        return False
    want = "sha256=" + hmac.new(settings.JIRA_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want.encode(), header.encode())  # bytes: str would raise on non-ASCII input


@router.post("/jira", status_code=202)
async def jira(
    request: Request,
    background: BackgroundTasks,
    x_hub_signature: str = Header(default=""),
    db: Session = Depends(get_session),
    llm: LLM = Depends(get_llm),
):
    body = await _read_limited(request)  # before the signature check, so the limit also protects the unauthenticated path
    if not _signature_ok(body, x_hub_signature):
        raise HTTPException(401, "invalid signature")

    try:  # the body was consumed while counting its size, so parse the bytes we kept
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "webhook body is not JSON")
    issue = (payload.get("issue") if isinstance(payload, dict) else None) or {}
    key, fields = issue.get("key"), issue.get("fields") or {}
    if not key or not _JIRA_KEY.match(str(key)) or TRIGGER_LABEL not in (fields.get("labels") or []):
        return {"status": "ignored"}

    run_id = f"perf-{key}"  # one run per issue: a repeated webhook is a no-op
    if db.get(TestRun, run_id):
        return {"status": "duplicate", "run_id": run_id}
    db.add(TestRun(id=run_id, jira_issue=key, status="created"))
    db.add(AuditLog(run_id=run_id, actor="jira", action="webhook"))
    text = f"{fields.get('summary', '')}\n\n{fields.get('description') or ''}"
    enqueue(db, "plan", run_id, {"issue_key": key, "text": text})
    db.commit()  # run, audit entry and job together: a crash cannot leave a run nobody will plan
    if settings.WORKER_MODE == "inline":  # tests: run it right after the response, with the injected LLM
        background.add_task(drain, None, lambda: llm)
    return {"status": "accepted", "run_id": run_id}
