from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import baselines, ops, test_runs, webhooks
from app.config import settings
from app.db.session import init_db
from app.services.jobs import Worker


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    worker = None
    if settings.WORKER_MODE == "thread":
        worker = Worker()
        worker.start()
    yield
    if worker:
        worker.stop()


app = FastAPI(title="AI Performance Testing System", lifespan=lifespan)
app.include_router(test_runs.router)
app.include_router(webhooks.router)
app.include_router(baselines.router)
app.include_router(ops.router)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
