import time

from sqlalchemy import select

from app.config import settings
from app.db import session as dbs
from app.db.models import AuditLog, Job, TestRun
from app.services import jobs
from tests.integration.test_api import H, WHO, SPEC, c, make  # noqa: F401  (c is the shared fixture)
from tests.integration.test_jira_flow import GOOD, FakeLLM, hook


def external(monkeypatch):
    monkeypatch.setattr(settings, "WORKER_MODE", "external")  # the request only enqueues


def status(c, run_id):
    return c.get(f"/api/v1/test-runs/{run_id}", headers=H).json()["status"]


def test_webhook_only_enqueues_and_a_worker_does_the_planning(c, monkeypatch):
    external(monkeypatch)
    hook(c, FakeLLM(GOOD))
    assert status(c, "perf-PERF-1") == "created"  # nothing ran yet
    with dbs.SessionLocal() as db:
        assert [(j.kind, j.status) for j in db.scalars(select(Job)).all()] == [("plan", "queued")]
    assert jobs.drain(llm_factory=lambda: FakeLLM(GOOD)) == 1
    assert status(c, "perf-PERF-1") == "pending_plan_approval"
    with dbs.SessionLocal() as db:
        assert db.scalars(select(Job)).one().status == "done"


def test_jobs_run_oldest_first(c, monkeypatch):
    external(monkeypatch)
    hook(c, FakeLLM(GOOD), key="PERF-1")
    hook(c, FakeLLM(GOOD), key="PERF-2")
    assert jobs.claim()[2] == "perf-PERF-1" and jobs.claim()[2] == "perf-PERF-2" and jobs.claim() is None


def test_restart_requeues_planning_but_gives_up_after_max_attempts(c, monkeypatch):
    external(monkeypatch)
    hook(c, FakeLLM(GOOD))
    jobs.claim()  # the "old process" took the job and died
    jobs.recover()
    with dbs.SessionLocal() as db:
        job = db.scalars(select(Job)).one()
        assert job.status == "queued" and job.attempts == 1
        assert "job-requeued-after-restart" in [a.action for a in db.scalars(select(AuditLog)).all()]
    for _ in range(settings.JOB_MAX_ATTEMPTS):  # keeps dying
        jobs.claim()
        jobs.recover()
    with dbs.SessionLocal() as db:
        assert db.scalars(select(Job)).one().status == "failed"
        assert db.get(TestRun, "perf-PERF-1").status == "failed"


def test_a_load_test_interrupted_by_a_restart_is_not_run_again(c, monkeypatch):
    external(monkeypatch)
    make(c)
    for step in ("approve-plan", "approve-execution", "start"):
        c.post(f"/api/v1/test-runs/r1/{step}", json=WHO, headers=H)
    assert jobs.claim()[1] == "execute"  # taken by a process that then died
    jobs.recover()
    ran = []
    assert jobs.drain(runner=lambda *a: ran.append(1)) == 0  # nothing to run
    assert ran == []
    run = c.get("/api/v1/test-runs/r1", headers=H).json()
    assert run["status"] == "failed" and "restart" in run["error"]


def test_a_test_cancelled_while_queued_never_runs(c, monkeypatch):
    external(monkeypatch)
    make(c)
    for step in ("approve-plan", "approve-execution", "start"):
        c.post(f"/api/v1/test-runs/r1/{step}", json=WHO, headers=H)
    c.post("/api/v1/test-runs/r1/cancel", json=WHO, headers=H)
    ran = []
    jobs.drain(runner=lambda *a: ran.append(1))
    assert ran == [] and status(c, "r1") == "cancelled"
    with dbs.SessionLocal() as db:
        assert db.scalars(select(Job)).one().status == "done"


def file_db(tmp_path, monkeypatch):
    """The in-memory test database is ONE shared connection, which two threads must not use at once.
    A worker thread needs a real file database with a connection per thread, like production."""
    from sqlalchemy import create_engine

    from app.db.models import Base

    eng = create_engine(f"sqlite:///{tmp_path}/q.db", connect_args={"timeout": 30})
    Base.metadata.create_all(eng)
    old = dbs.SessionLocal.kw["bind"]
    dbs.SessionLocal.configure(bind=eng)
    monkeypatch.setattr(dbs, "engine", eng)
    return old


def wait_until_planned(c, w):
    for _ in range(600):
        if status(c, "perf-PERF-1") != "created":
            return
        time.sleep(0.05)


def test_worker_thread_processes_jobs_on_its_own(c, monkeypatch, tmp_path):
    old = file_db(tmp_path, monkeypatch)
    try:
        external(monkeypatch)
        monkeypatch.setattr(settings, "WORKER_POLL_SECONDS", 0.05)
        monkeypatch.setattr(jobs, "get_llm", lambda: FakeLLM(GOOD))
        hook(c, FakeLLM(GOOD))
        w = jobs.Worker()
        w.start()
        try:
            wait_until_planned(c, w)
        finally:
            w.stop()
        with dbs.SessionLocal() as db:
            state = [(j.kind, j.status, j.attempts, j.error) for j in db.scalars(select(Job)).all()]
        assert w.last_error is None, w.last_error
        assert status(c, "perf-PERF-1") == "pending_plan_approval", state
    finally:
        dbs.SessionLocal.configure(bind=old)


def test_the_worker_survives_a_database_error(c, monkeypatch, tmp_path):
    old = file_db(tmp_path, monkeypatch)
    try:
        external(monkeypatch)
        monkeypatch.setattr(settings, "WORKER_POLL_SECONDS", 0.05)
        monkeypatch.setattr(jobs, "get_llm", lambda: FakeLLM(GOOD))
        real, calls = jobs.claim, {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("connection reset")
            return real()

        monkeypatch.setattr(jobs, "claim", flaky)
        hook(c, FakeLLM(GOOD))
        w = jobs.Worker()
        w.start()
        try:
            wait_until_planned(c, w)
        finally:
            w.stop()
        assert "connection reset" in w.last_error
        assert status(c, "perf-PERF-1") == "pending_plan_approval"  # it kept going after the error
    finally:
        dbs.SessionLocal.configure(bind=old)


def test_planning_without_an_llm_key_fails_the_run_not_the_request(c, monkeypatch):
    external(monkeypatch)
    monkeypatch.setattr(jobs.settings, "FAKE_LLM", False)

    class NoKey:
        def structured_output(self, *a):
            raise RuntimeError("OPENAI_API_KEY is not set")

    hook(c, FakeLLM(GOOD))  # accepted: building the client is deferred to the job
    jobs.drain(llm_factory=lambda: NoKey())
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert run["status"] == "failed" and "OPENAI_API_KEY" in run["error"]


def test_the_worker_uses_the_configured_execution_backend_not_just_the_api_route(c, monkeypatch):
    """Regression: in thread/external worker mode the runner chosen by the route was ignored, so EXECUTION_BACKEND=kubernetes
    quietly ran Locust on the API host. Found by running the whole platform against a real cluster."""
    from app.execution import k8s
    from tests.integration.test_api import SPEC, WHO, fake_runner

    external(monkeypatch)
    monkeypatch.setattr(settings, "EXECUTION_BACKEND", "kubernetes")
    used = []
    monkeypatch.setattr(k8s, "run_on_kubernetes", lambda spec, base_url, out_dir: used.append("k8s") or fake_runner(spec, base_url, out_dir))
    make(c)
    for step in ("approve-plan", "approve-execution", "start"):
        c.post(f"/api/v1/test-runs/r1/{step}", json=WHO, headers=H)
    assert jobs.drain() == 1  # no runner passed in: the worker has to choose
    assert used == ["k8s"] and status(c, "r1") == "finished"


def test_the_backend_choice_and_stop_follow_the_setting(monkeypatch):
    from app.execution import k8s, locust, runner

    monkeypatch.setattr(settings, "EXECUTION_BACKEND", "local")
    assert runner.select_runner() is runner.run_locust
    calls = []
    monkeypatch.setattr(locust, "stop", lambda rid: calls.append(("local", rid)) or True)
    monkeypatch.setattr(runner, "stop_local", locust.stop)
    monkeypatch.setattr(k8s, "stop_job", lambda rid: calls.append(("k8s", rid)) or True)
    runner.stop("a")
    monkeypatch.setattr(settings, "EXECUTION_BACKEND", "kubernetes")
    assert runner.select_runner() is k8s.run_on_kubernetes
    runner.stop("b")
    assert calls == [("local", "a"), ("k8s", "b")]
