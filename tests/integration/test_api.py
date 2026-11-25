import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["API_KEY"] = "k"
os.environ["JIRA_WEBHOOK_SECRET"] = "s"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db import session as dbs  # noqa: E402
from app.execution.locust import template_hash  # noqa: E402
from app.services.jira_format import flatten  # noqa: E402
from app.db.models import Base, TestRun  # noqa: E402
from app.main import app  # noqa: E402

# in-memory sqlite needs one shared connection
dbs.engine.dispose()
dbs.engine = dbs.create_engine(
    "sqlite+pysqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False}
)
dbs.SessionLocal.configure(bind=dbs.engine)

SPEC = {
    "run_id": "r1", "service": "orders-api", "environment": "staging", "test_type": "load",
    "target_id": "orders-api", "method": "POST", "path": "/api/orders", "workers": 10, "script_commit_sha": template_hash(),
    "stages": [{"duration_seconds": 600, "target_tps": 1000}],
    "sla": {"p95_ms": 300, "p99_ms": 500, "error_rate": 0.01},
}
H = {"X-API-Key": "k"}
WHO = {"approved_by": "mike"}


@pytest.fixture
def c():
    Base.metadata.drop_all(dbs.engine)
    Base.metadata.create_all(dbs.engine)
    with TestClient(app) as client:
        yield client


def make(c, spec=SPEC):
    return c.post("/api/v1/test-runs", json={"spec": spec}, headers=H)


def test_api_key_required(c):
    assert c.post("/api/v1/test-runs", json={"spec": SPEC}).status_code == 401
    assert c.get("/api/v1/test-runs/r1", headers={"X-API-Key": "bad"}).status_code == 401


def test_happy_path(c):
    assert make(c).status_code == 201
    assert c.get("/api/v1/test-runs/r1", headers=H).json()["status"] == "pending_plan_approval"
    assert c.post("/api/v1/test-runs/r1/approve-plan", json=WHO, headers=H).json()["status"] == "plan_approved"
    r = c.post("/api/v1/test-runs/r1/approve-execution", json=WHO, headers=H)
    assert r.json()["status"] == "execution_approved"


def test_cannot_skip_plan_approval(c):
    make(c)
    assert c.post("/api/v1/test-runs/r1/approve-execution", json=WHO, headers=H).status_code == 409


def test_policy_blocks_execution_approval(c):
    make(c, {**SPEC, "environment": "prod"})
    c.post("/api/v1/test-runs/r1/approve-plan", json=WHO, headers=H)
    r = c.post("/api/v1/test-runs/r1/approve-execution", json=WHO, headers=H)
    assert r.status_code == 422 and "environment" in r.json()["detail"]


def test_spec_tampered_after_plan_approval_is_rejected(c):
    make(c)
    c.post("/api/v1/test-runs/r1/approve-plan", json=WHO, headers=H)
    with dbs.SessionLocal() as db:
        run = db.get(TestRun, "r1")
        run.spec = {**run.spec, "workers": 11}
        db.commit()
    r = c.post("/api/v1/test-runs/r1/approve-execution", json=WHO, headers=H)
    assert r.status_code == 422 and "changed after approval" in r.json()["detail"]


def test_cancel_then_no_more_actions(c):
    make(c)
    assert c.post("/api/v1/test-runs/r1/cancel", json=WHO, headers=H).json()["status"] == "cancelled"
    assert c.post("/api/v1/test-runs/r1/approve-plan", json=WHO, headers=H).status_code == 409
    assert c.post("/api/v1/test-runs/r1/cancel", json=WHO, headers=H).status_code == 409


def test_duplicate_run_id_and_404(c):
    make(c)
    assert make(c).status_code == 409
    assert c.get("/api/v1/test-runs/nope", headers=H).status_code == 404


def fake_runner(spec, base_url, out_dir):
    return {"requests": 10, "failures": 0, "error_rate": 0.0, "rps": 8.0, "p95_ms": 5.0, "p99_ms": 6.0,
            "base_url": base_url, "sla": {"passed": True, "checks": {"p95": True}}}


def test_start_runs_only_after_both_approvals_and_stores_results(c):
    from app.api.routes.test_runs import get_runner

    app.dependency_overrides[get_runner] = lambda: fake_runner
    try:
        make(c)
        assert c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H).status_code == 409
        c.post("/api/v1/test-runs/r1/approve-plan", json=WHO, headers=H)
        assert c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H).status_code == 409
        c.post("/api/v1/test-runs/r1/approve-execution", json=WHO, headers=H)
        assert c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H).status_code == 202
        run = c.get("/api/v1/test-runs/r1", headers=H).json()
        assert run["status"] == "finished"
        assert c.get("/api/v1/test-runs/r1/results", headers=H).json()["requests"] == 10
        # the URL comes from the server-side registry, not from the spec
        assert run["result"]["base_url"].startswith("http://localhost")
    finally:
        app.dependency_overrides.clear()


def test_runner_failure_is_recorded(c):
    from app.api.routes.test_runs import get_runner

    def boom(*a):
        raise RuntimeError("target down")

    app.dependency_overrides[get_runner] = lambda: boom
    try:
        make(c)
        for step in ("approve-plan", "approve-execution", "start"):
            c.post(f"/api/v1/test-runs/r1/{step}", json=WHO, headers=H)
        run = c.get("/api/v1/test-runs/r1", headers=H).json()
        assert run["status"] == "failed" and "target down" in run["error"]
    finally:
        app.dependency_overrides.clear()


def _finish(c, run_id, runner, spec=SPEC):
    from app.api.routes.test_runs import get_runner

    app.dependency_overrides[get_runner] = lambda: runner
    try:
        make(c, {**spec, "run_id": run_id})
        for step in ("approve-plan", "approve-execution", "start"):
            c.post(f"/api/v1/test-runs/{run_id}/{step}", json=WHO, headers=H)
    finally:
        app.dependency_overrides.clear()
    return c.get(f"/api/v1/test-runs/{run_id}", headers=H).json()


def result(p95, rps=1000.0, err=0.0, passed=True):
    return lambda spec, url, out: {"requests": 100, "failures": 0, "error_rate": err, "rps": rps,
                                   "p95_ms": p95, "p99_ms": p95, "sla": {"passed": passed, "checks": {}}}


def test_baseline_then_regression_is_flagged(c):
    assert _finish(c, "b1", result(100.0))["status"] == "finished"
    assert c.post("/api/v1/test-runs/b1/set-baseline", json=WHO, headers=H).status_code == 200
    assert c.get("/api/v1/baselines/orders-api", headers=H).json()["run_id"] == "b1"
    run = _finish(c, "b2", result(200.0))
    assert run["result"]["baseline"]["regression"] is True
    assert "p95 latency increased" in run["result"]["baseline"]["flags"]


def test_different_workload_is_not_compared(c):
    _finish(c, "b1", result(100.0))
    c.post("/api/v1/test-runs/b1/set-baseline", json=WHO, headers=H)
    other = {**SPEC, "stages": [{"duration_seconds": 60, "target_tps": 10}]}
    run = _finish(c, "b3", result(500.0), other)
    assert run["result"]["baseline"]["comparable"] is False


def test_failed_sla_run_cannot_be_baseline(c):
    _finish(c, "bad", result(900.0, passed=False))
    assert c.post("/api/v1/test-runs/bad/set-baseline", json=WHO, headers=H).status_code == 409
    assert c.get("/api/v1/baselines/orders-api", headers=H).status_code == 404


def test_infrastructure_failure_does_not_fail_the_run(c, monkeypatch):
    from app.services import test_run_service as svc

    def boom(spec, window):
        raise RuntimeError("prometheus down")

    monkeypatch.setattr(svc.settings, "PROMETHEUS_URL", "http://x")
    monkeypatch.setattr(svc, "PrometheusClient", lambda url: (_ for _ in ()).throw(RuntimeError("prometheus down")))
    run = _finish(c, "i1", result(100.0))
    assert run["status"] == "finished" and "prometheus down" in run["result"]["infrastructure_error"]


def test_report_is_generated_and_served(c):
    run = _finish(c, "rep", result(100.0))
    assert run["result"]["findings"]  # at least the "no infrastructure data" note
    text = c.get("/api/v1/test-runs/rep/report", headers=H).text
    assert "# Performance report" in text and "SLA: PASSED" in text and "hypotheses" in text
    assert "Not available" in text  # no LLM key in tests: report still produced


def test_report_not_ready_before_finish(c):
    make(c)
    assert c.get("/api/v1/test-runs/r1/report", headers=H).status_code == 409


def _running_row(run_id, tps=100):
    from app.db.models import TestRun

    spec = {**SPEC, "run_id": run_id, "stages": [{"duration_seconds": 60, "target_tps": tps}]}
    with dbs.SessionLocal() as db:
        db.add(TestRun(id=run_id, service="orders-api", environment="staging", status="running", spec=spec))
        db.commit()


def _ready(c, run_id="r1"):
    make(c, {**SPEC, "run_id": run_id})
    for step in ("approve-plan", "approve-execution"):
        c.post(f"/api/v1/test-runs/{run_id}/{step}", json=WHO, headers=H)


def test_parallel_run_limit(c):
    _running_row("busy")
    _ready(c)
    r = c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H)
    assert r.status_code == 409 and "parallel" in r.json()["detail"]


def test_global_tps_budget(c, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "MAX_PARALLEL_RUNS", 5)
    monkeypatch.setattr(settings, "MAX_TOTAL_TPS", 1500)
    _running_row("busy", tps=1000)
    _ready(c)  # SPEC peaks at 1000 tps
    r = c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H)
    assert r.status_code == 409 and "TPS budget" in r.json()["detail"]


def test_cancel_running_run_stops_the_process(c, monkeypatch):
    from app.api.routes import test_runs

    stopped = []
    monkeypatch.setattr(test_runs, "stop", lambda run_id: stopped.append(run_id) or True)
    _running_row("busy")
    assert c.post("/api/v1/test-runs/busy/cancel", json=WHO, headers=H).json()["status"] == "cancelled"
    assert stopped == ["busy"]


def test_stop_all_cancels_every_running_run(c, monkeypatch):
    from app.api.routes import test_runs

    stopped = []
    monkeypatch.setattr(test_runs, "stop", lambda run_id: stopped.append(run_id) or True)
    _running_row("a")
    _running_row("b")
    assert sorted(c.post("/api/v1/test-runs/stop-all", json=WHO, headers=H).json()["stopped"]) == ["a", "b"]
    assert sorted(stopped) == ["a", "b"]
    assert c.get("/api/v1/test-runs/a", headers=H).json()["status"] == "cancelled"


def test_result_of_a_cancelled_run_is_discarded(c):
    from app.db.models import TestRun
    from app.services.test_run_service import execute_run

    _ready(c)
    with dbs.SessionLocal() as db:
        db.get(TestRun, "r1").status = "running"
        db.commit()

    def cancelled_midway(spec, base_url, out_dir):
        c.post("/api/v1/test-runs/r1/cancel", json=WHO, headers=H)  # cancel lands while the test runs
        return fake_runner(spec, base_url, out_dir)

    execute_run("r1", cancelled_midway)
    run = c.get("/api/v1/test-runs/r1", headers=H).json()
    assert run["status"] == "cancelled" and run["result"] is None


def test_finished_run_posts_report_to_its_jira_issue(c, monkeypatch):
    from app.services import test_run_service as svc

    comments = []
    monkeypatch.setattr(svc, "notify_jira", lambda key, text: comments.append((key, text)) or True)
    from app.api.routes.test_runs import get_runner

    app.dependency_overrides[get_runner] = lambda: result(100.0)
    try:
        c.post("/api/v1/test-runs", json={"spec": {**SPEC, "run_id": "j1"}, "jira_issue": "PERF-9"}, headers=H)
        for step in ("approve-plan", "approve-execution", "start"):
            c.post(f"/api/v1/test-runs/j1/{step}", json=WHO, headers=H)
    finally:
        app.dependency_overrides.clear()
    assert comments and comments[-1][0] == "PERF-9" and "SLA PASSED" in flatten(comments[-1][1]) and comments[-1][1]["type"] == "doc"


def test_template_edit_after_plan_voids_the_approval(c, monkeypatch):
    from app.api.routes import test_runs

    make(c)
    c.post("/api/v1/test-runs/r1/approve-plan", json=WHO, headers=H)
    monkeypatch.setattr(test_runs, "template_hash", lambda: "someone-edited-the-template")
    r = c.post("/api/v1/test-runs/r1/approve-execution", json=WHO, headers=H)
    assert r.status_code == 422 and "script changed" in r.json()["detail"]


def test_template_edit_after_execution_approval_blocks_start(c, monkeypatch):
    from app.api.routes import test_runs

    _ready(c)
    monkeypatch.setattr(test_runs, "template_hash", lambda: "edited")
    r = c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H)
    assert r.status_code == 422 and "script changed" in r.json()["detail"]


def test_expired_plan_approval_is_rejected(c, monkeypatch):
    from app.config import settings

    make(c)
    c.post("/api/v1/test-runs/r1/approve-plan", json=WHO, headers=H)
    monkeypatch.setattr(settings, "APPROVAL_TTL_SECONDS", 0)
    r = c.post("/api/v1/test-runs/r1/approve-execution", json=WHO, headers=H)
    assert r.status_code == 409 and "expired" in r.json()["detail"]


def test_expired_execution_approval_blocks_start(c, monkeypatch):
    from app.config import settings

    _ready(c)
    monkeypatch.setattr(settings, "APPROVAL_TTL_SECONDS", 0)
    r = c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H)
    assert r.status_code == 409 and "expired" in r.json()["detail"]


def test_start_is_refused_when_the_auth_secret_is_missing(c, monkeypatch):
    from app.api.routes import test_runs
    from app.execution.policy import TargetPolicy

    _ready(c)
    t = test_runs.TARGETS["orders-api"]
    needs_secret = TargetPolicy(t.base_url, t.allowed_environments, t.max_tps, t.max_duration_seconds, t.max_workers,
                                auth_type="bearer", auth_env="NO_SUCH_SECRET_VAR")
    monkeypatch.setitem(test_runs.TARGETS, "orders-api", needs_secret)
    monkeypatch.delenv("NO_SUCH_SECRET_VAR", raising=False)
    r = c.post("/api/v1/test-runs/r1/start", json=WHO, headers=H)
    assert r.status_code == 422 and "NO_SUCH_SECRET_VAR" in r.json()["detail"]
    assert c.get("/api/v1/test-runs/r1", headers=H).json()["status"] == "execution_approved"  # not stuck in running


def test_start_is_refused_when_the_users_file_is_missing(c, monkeypatch):
    from app.api.routes import test_runs
    from app.execution.policy import TargetPolicy

    spec = {**SPEC, "run_id": "u1", "method": None, "path": None,
            "steps": [{"name": "login", "method": "POST", "path": "/login",
                       "request": {"body": {"e": "{{user.email}}"}}}]}
    make(c, spec)
    t = test_runs.TARGETS["orders-api"]
    monkeypatch.setitem(test_runs.TARGETS, "orders-api", TargetPolicy(
        t.base_url, t.allowed_environments, t.max_tps, t.max_duration_seconds, t.max_workers, users_file="/no/such.csv"))
    for step in ("approve-plan", "approve-execution"):
        c.post(f"/api/v1/test-runs/u1/{step}", json=WHO, headers=H)
    r = c.post("/api/v1/test-runs/u1/start", json=WHO, headers=H)
    assert r.status_code == 422 and "users file" in r.json()["detail"]


def test_report_warns_when_the_generator_was_saturated(c):
    def sat(spec, url, out):
        r = result(100.0)(spec, url, out)
        r["generator"] = {"cpu_avg": 99.0, "cpu_max": 100.0, "samples": 10}
        return r

    _finish(c, "sat", sat)
    text = c.get("/api/v1/test-runs/sat/report", headers=H).text
    assert "WARNING: the load generator was saturated" in text and "Load generator CPU: avg 99.0%" in text


def test_infrastructure_series_failure_does_not_fail_the_run_and_a_good_one_is_stored(c):
    from app.db.models import TestRun
    from app.services.test_run_service import execute_run

    for run_id, collector in (("s1", lambda spec, tl: {"cpu_cores": [[0, 1.0], [5, 1.2]]}),
                              ("s2", lambda spec, tl: (_ for _ in ()).throw(RuntimeError("prometheus down")))):
        _ready(c, run_id)
        with dbs.SessionLocal() as db:
            db.get(TestRun, run_id).status = "running"
            db.commit()
        execute_run(run_id, fake_runner, lambda spec, window: None, None, series_collector=collector)
    ok = c.get("/api/v1/test-runs/s1", headers=H).json()
    bad = c.get("/api/v1/test-runs/s2", headers=H).json()
    assert ok["status"] == "finished" and ok["result"]["infrastructure_series"]["cpu_cores"][1] == [5, 1.2]
    assert bad["status"] == "finished" and "prometheus down" in bad["result"]["infrastructure_series_error"]


def test_list_runs_newest_first_with_status_filter_and_limit(c):
    for i in (1, 2, 3):
        make(c, {**SPEC, "run_id": f"l{i}"})
    c.post("/api/v1/test-runs/l2/cancel", json=WHO, headers=H)
    ids = [r["id"] for r in c.get("/api/v1/test-runs", headers=H).json()]
    assert ids == ["l3", "l2", "l1"]
    assert [r["id"] for r in c.get("/api/v1/test-runs?status=cancelled", headers=H).json()] == ["l2"]
    assert len(c.get("/api/v1/test-runs?limit=2", headers=H).json()) == 2
    assert c.get("/api/v1/test-runs?limit=0", headers=H).status_code == 422
    assert c.get("/api/v1/test-runs").status_code == 401  # listing needs the key too


def test_audit_trail_of_a_run(c):
    _ready(c)
    audit = c.get("/api/v1/test-runs/r1/audit", headers=H).json()
    assert [a["action"] for a in audit] == ["create", "approve-plan", "approve-execution"]
    assert audit[1]["actor"] == "mike" and c.get("/api/v1/test-runs/nope/audit", headers=H).status_code == 404


def test_jobs_and_targets_overview(c):
    from app.db.models import Job

    with dbs.SessionLocal() as db:
        db.add_all([Job(kind="plan", run_id="a", status="done"), Job(kind="execute", run_id="b", status="failed", error="boom")])
        db.commit()
    j = c.get("/api/v1/jobs", headers=H).json()
    assert j["counts"] == {"done": 1, "failed": 1} and j["recent_failed"][0]["error"] == "boom"
    t = c.get("/api/v1/targets", headers=H).json()["orders-api"]
    assert {"environments", "max_tps", "sandbox", "auth", "test_users", "openapi"} <= set(t)
    assert "auth_env" not in t and "base_url" not in t  # nothing that locates a secret or the system
    assert c.get("/api/v1/jobs").status_code == 401 and c.get("/api/v1/targets").status_code == 401


def test_every_run_leaves_a_metadata_file_that_says_how_to_repeat_it_and_holds_no_secret(c, monkeypatch):
    import json
    from pathlib import Path

    from app.config import settings
    from app.execution.policy import TargetPolicy

    from app.api.routes import test_runs

    t = test_runs.TARGETS["orders-api"]
    monkeypatch.setitem(test_runs.TARGETS, "orders-api", TargetPolicy(
        t.base_url, t.allowed_environments, t.max_tps, t.max_duration_seconds, t.max_workers,
        auth_type="bearer", auth_env="META_SECRET_VAR"))
    monkeypatch.setenv("META_SECRET_VAR", "s3cr3t-token-value")
    monkeypatch.setenv("GIT_SHA", "abc123def")
    run = _finish(c, "meta1", result(100.0))
    assert run["status"] == "finished"
    text = (Path(settings.ARTIFACTS_DIR) / "meta1" / "metadata.json").read_text()
    meta = json.loads(text)
    assert meta["run_id"] == "meta1" and meta["status"] == "finished" and meta["platform_git_sha"] == "abc123def"
    assert len(meta["spec_fingerprint"]) == 64
    assert meta["script_hash"] == template_hash() and meta["spec"]["target_id"] == "orders-api"
    assert meta["versions"]["locust"] and meta["processes"]["wanted"] == 2 and 1 <= meta["processes"]["used"] <= 2  # a 1000 TPS peak needs two processes
    assert meta["target"]["auth_type"] == "bearer" and meta["result_summary"]["requests"] == 100
    assert meta["plan_approved_by"] == "mike" and meta["execution_approved_by"] == "mike"
    assert "s3cr3t-token-value" not in text and "META_SECRET_VAR" not in text  # neither the secret nor where it lives


def test_a_cancelled_run_is_recorded_as_cancelled_with_no_result_in_its_metadata(c):
    import json
    from pathlib import Path

    from app.config import settings
    from app.db.models import TestRun
    from app.services.test_run_service import execute_run

    _ready(c, "meta2")
    with dbs.SessionLocal() as db:
        db.get(TestRun, "meta2").status = "running"
        db.commit()

    def cancelled_midway(spec, base_url, out_dir):
        c.post("/api/v1/test-runs/meta2/cancel", json=WHO, headers=H)
        return fake_runner(spec, base_url, out_dir)

    execute_run("meta2", cancelled_midway)
    meta = json.loads((Path(settings.ARTIFACTS_DIR) / "meta2" / "metadata.json").read_text())
    assert meta["status"] == "cancelled" and meta["result_summary"] is None


def test_platform_metrics_in_prometheus_format(c):
    from app.db.models import Job

    make(c)
    with dbs.SessionLocal() as db:
        db.add(Job(kind="plan", run_id="x", status="queued"))
        db.commit()
    text = c.get("/api/v1/metrics", headers=H).text
    assert 'aipts_runs{status="pending_plan_approval"} 1' in text and 'aipts_jobs{status="queued"} 1' in text
    assert "# TYPE aipts_oldest_queued_job_age_seconds gauge" in text and "aipts_running_tests 0" in text
    assert c.get("/api/v1/metrics").status_code == 401
