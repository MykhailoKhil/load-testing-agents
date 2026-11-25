import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.execution.locust import check_sla, run_locust
from app.schemas.execution_spec import TestRunSpec


def spec(**over):
    base = dict(run_id="r1", service="s", environment="staging", test_type="smoke", target_id="orders-api",
                method="POST", path="/api/orders", stages=[{"duration_seconds": 4, "target_tps": 5}],
                workers=1, sla={"p95_ms": 500}, script_commit_sha="x")
    return TestRunSpec(**{**base, **over})


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(201 if self.path == "/api/orders" else 404)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_real_locust_run_produces_results(server, tmp_path):
    r = run_locust(spec(), server, tmp_path)
    assert r["requests"] > 0 and r["failures"] == 0
    assert r["sla"]["passed"] is True
    assert (tmp_path / "report.html").exists()


def test_failures_are_counted_and_fail_sla(server, tmp_path):
    r = run_locust(spec(path="/nope", sla={"p95_ms": 500, "error_rate": 0.01}), server, tmp_path)
    assert r["failures"] == r["requests"] > 0
    assert r["sla"]["checks"]["error_rate"] is False and r["sla"]["passed"] is False


def test_check_sla_skips_unstated_limits():
    out = check_sla(spec(), {"p95_ms": 100, "p99_ms": 9999, "error_rate": 0.0})
    assert out == {"passed": True, "checks": {"p95": True, "error_rate": True}}


def test_unstated_error_budget_still_fails_a_broken_run():
    out = check_sla(spec(), {"p95_ms": 100, "p99_ms": 9999, "error_rate": 0.9})
    assert out["passed"] is False and out["checks"]["error_rate"] is False


def test_stop_terminates_a_running_test_quickly(server, tmp_path):
    import threading
    import time

    from app.execution.locust import PROCS, stop

    long = spec(run_id="stopme", stages=[{"duration_seconds": 60, "target_tps": 5}])
    outcome = {}

    def go():
        try:
            outcome["r"] = run_locust(long, server, tmp_path)
        except Exception as e:  # a stopped run may or may not leave stats behind
            outcome["e"] = e

    t = threading.Thread(target=go)
    t0 = time.time()
    t.start()
    for _ in range(50):  # wait until the process is registered
        if "stopme" in PROCS:
            break
        time.sleep(0.1)
    time.sleep(3)
    assert stop("stopme") is True
    t.join(timeout=30)
    assert not t.is_alive() and time.time() - t0 < 40  # far less than the 60s stage
    assert "stopme" not in PROCS
    assert stop("stopme") is False


def test_generator_cpu_is_sampled_during_a_real_run(server, tmp_path):
    r = run_locust(spec(stages=[{"duration_seconds": 5, "target_tps": 5}]), server, tmp_path)
    g = r["generator"]
    assert g["samples"] >= 2 and 0 <= g["cpu_avg"] <= g["cpu_max"] and "avg_ms" in r["steps"]["POST /api/orders"]


def test_a_real_run_has_a_timeline_without_breaches_on_a_fast_target(server, tmp_path):
    r = run_locust(spec(stages=[{"duration_seconds": 8, "target_tps": 5}]), server, tmp_path)
    tl = r["timeline"]
    assert tl["max_sustained_rps"] > 1 and tl["latency_breach"] is None and tl["error_breach"] is None
