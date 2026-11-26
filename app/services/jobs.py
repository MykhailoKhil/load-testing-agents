"""A small database-backed job queue. Replaces FastAPI BackgroundTasks so work survives a restart.

shortcut: one worker process is assumed. `recover()` treats every job left `running` at startup as
orphaned; with several workers use a heartbeat/lease column instead. Postgres claims use SKIP LOCKED,
so several workers would not take the same job, only recovery is single-worker.
"""
import logging
import threading
from datetime import datetime, timezone

from sqlalchemy import select

from app.ai.factory import get_llm
from app.redact import safe_error
from app.config import settings
from app.db.models import AuditLog, Job, TestRun
from app.db.session import SessionLocal
from app.execution.runner import select_runner
from app.services.test_run_service import collect_infra, execute_run, plan_run

logger = logging.getLogger(__name__)


def enqueue(db, kind: str, run_id: str, payload: dict | None = None) -> Job:
    job = Job(kind=kind, run_id=run_id, payload=payload, status="queued")
    db.add(job)
    return job  # the caller commits it together with its own changes


def claim():
    """Take the oldest queued job, or None. Returns (id, kind, run_id, payload)."""
    with SessionLocal() as db:
        job = db.scalars(select(Job).where(Job.status == "queued").order_by(Job.id).limit(1)
                         .with_for_update(skip_locked=True)).first()
        if job is None:
            return None
        job.status, job.attempts, job.started_at = "running", job.attempts + 1, datetime.now(timezone.utc)
        db.commit()
        return job.id, job.kind, job.run_id, job.payload or {}


def _finish(job_id: int, status: str, error: str | None = None) -> None:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        job.status, job.error = status, (error or "")[:500] or None
        db.commit()


def process(claimed, runner=None, llm_factory=None) -> None:
    """Run one claimed job. The handlers record their own failures on the run; this never raises."""
    job_id, kind, run_id, payload = claimed
    try:
        if kind == "plan":
            plan_run(run_id, payload["issue_key"], payload["text"], (llm_factory or get_llm)())
        elif kind == "execute":
            with SessionLocal() as db:
                run = db.get(TestRun, run_id)
                skip = run is None or run.status != "running"  # cancelled while it waited in the queue
            if not skip:
                execute_run(run_id, runner or select_runner(), collect_infra, llm_factory or get_llm)
        else:
            raise ValueError(f"unknown job kind {kind!r}")
        _finish(job_id, "done")
    except Exception as e:
        _finish(job_id, "failed", safe_error(e, 500))


def drain(runner=None, llm_factory=None) -> int:
    n = 0
    while (claimed := claim()) is not None:
        process(claimed, runner, llm_factory)
        n += 1
    return n


def recover() -> None:
    """Startup: jobs left `running` belong to a process that died.

    Planning is harmless to repeat, so it is queued again (up to JOB_MAX_ATTEMPTS). A load test is NOT
    repeated: a restart must never silently put load on a system twice, so its run is marked failed and
    needs a new approval.
    """
    with SessionLocal() as db:
        for job in db.scalars(select(Job).where(Job.status == "running")).all():
            run = db.get(TestRun, job.run_id)
            if job.kind == "plan" and job.attempts < settings.JOB_MAX_ATTEMPTS:
                job.status = "queued"
                db.add(AuditLog(run_id=job.run_id, actor="system", action="job-requeued-after-restart"))
            else:
                job.status, job.error = "failed", "interrupted by a restart"
                if run is not None and run.status in ("created", "running"):
                    run.status = "failed"
                    run.error = "interrupted by a restart; approve and start again"
                db.add(AuditLog(run_id=job.run_id, actor="system", action="job-interrupted-by-restart"))
        db.commit()


class Worker:
    last_error: str | None = None

    def __init__(self):
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="job-worker", daemon=True)

    def _loop(self):
        while not self._stop.is_set():
            try:
                claimed = claim()
                if claimed is None:
                    self._stop.wait(settings.WORKER_POLL_SECONDS)
                else:
                    process(claimed)
            except Exception as e:  # a database blip must not kill the worker for good
                self.last_error = safe_error(e)
                logger.exception("job worker error, retrying")
                self._stop.wait(max(settings.WORKER_POLL_SECONDS, 1.0))

    def start(self):
        recover()
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)
