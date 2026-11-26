import hashlib
import hmac
import json

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.ai.client import LLM
from app.ai.factory import get_llm  # noqa: F401  (re-exported: tests override it through this module)
from app.config import settings
from app.db.session import get_session
from app.services.intake import register_issue
from app.throttle import THROTTLE, client_ip
from app.services.jobs import drain

router = APIRouter(prefix="/api/v1/webhooks")


MAX_WEBHOOK_BYTES = 1_000_000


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
    ip = client_ip(request)
    THROTTLE.check(ip)
    body = await _read_limited(request)  # before the signature check, so the limit also protects the unauthenticated path
    if not _signature_ok(body, x_hub_signature):
        THROTTLE.failure(ip)
        raise HTTPException(401, "invalid signature")

    try:  # the body was consumed while counting its size, so parse the bytes we kept
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "webhook body is not JSON")
    issue = (payload.get("issue") if isinstance(payload, dict) else None) or {}
    out = register_issue(db, issue, "webhook")
    if out["status"] == "accepted" and settings.WORKER_MODE == "inline":  # tests: run it right after the response
        background.add_task(drain, None, lambda: llm)
    return out
