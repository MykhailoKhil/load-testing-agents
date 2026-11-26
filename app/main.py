from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.api.routes import baselines, ops, test_runs, webhooks
from app.config import settings
from app.db.session import init_db
from app.services import jira_poll
from app.services.jobs import Worker


PLACEHOLDER = "change-me"  # the value .env.example ships with


def refuse_placeholder_secrets() -> None:
    """A shared server must not start with the example secrets. SQLite (demos, tests) is exempt."""
    from app.db.session import engine

    if engine.dialect.name == "sqlite":
        return
    bad = [name for name, value in (("API_KEY", settings.API_KEY), ("JIRA_WEBHOOK_SECRET", settings.JIRA_WEBHOOK_SECRET),
                                    ("the database password (POSTGRES_PASSWORD)", settings.DATABASE_URL)) if PLACEHOLDER in value]
    if bad:
        raise RuntimeError(f"refusing to start: {', '.join(bad)} still has the placeholder value from .env.example; "
                           f"set a real secret (python3 -c \"import secrets;print(secrets.token_urlsafe(32))\")")


@asynccontextmanager
async def lifespan(_: FastAPI):
    refuse_placeholder_secrets()
    init_db()
    worker = None
    if settings.WORKER_MODE == "thread":
        worker = Worker()
        worker.start()
    poller = None
    if jira_poll.configured() and settings.WORKER_MODE != "inline":
        poller = jira_poll.Poller()
        poller.start()
    yield
    for t in (worker, poller):
        if t:
            t.stop()


app = FastAPI(title="AI Performance Testing System", lifespan=lifespan)
app.include_router(test_runs.router)
app.include_router(webhooks.router)
app.include_router(baselines.router)
app.include_router(ops.router)


MAX_BODY_BYTES = 2_000_000


@app.middleware("http")
async def reject_huge_bodies(request, call_next):
    """A plan, an approval or a webhook is small. Refuse a declared huge body before it is read."""
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_BODY_BYTES:
        return JSONResponse({"detail": "request body too large"}, status_code=413)
    return await call_next(request)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
