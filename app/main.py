from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import baselines, test_runs, webhooks
from app.db.session import init_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="AI Performance Testing System", lifespan=lifespan)
app.include_router(test_runs.router)
app.include_router(webhooks.router)
app.include_router(baselines.router)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
