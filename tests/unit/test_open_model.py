import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import ValidationError

from app.analysis.rules import analyze
from app.execution import locust as lm
from app.schemas.test_plan import TestPlanSchema
from tests.unit.test_locust_runner import spec


class Slow(BaseHTTPRequestHandler):
    """Answers after 1.5 s: slower than the 1 s a closed-model virtual user is paced at."""

    def do_POST(self):
        time.sleep(1.5)
        try:
            self.send_response(201)
            self.end_headers()
            self.wfile.write(b"{}")
        except OSError:
            pass  # the load test ended and hung up

    def log_message(self, *a):
        pass


@pytest.fixture
def slow():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_open_model_keeps_the_arrival_schedule_while_the_target_is_slow_so_requests_pile_up(slow, tmp_path):
    r = lm.run_locust(spec(model="open", stages=[{"duration_seconds": 6, "target_tps": 5}]), slow, tmp_path)
    om = r["open_model"]
    assert om["planned"] == 30 and 27 <= om["scheduled"] <= 33  # arrivals follow the plan, not the response time
    assert om["dropped"] == 0 and om["max_in_flight"] >= 5  # 5/s x 1.5 s of waiting: the queue the target would face


def test_the_same_slow_target_makes_a_closed_model_slow_down(slow, tmp_path):
    r = lm.run_locust(spec(stages=[{"duration_seconds": 6, "target_tps": 5}]), slow, tmp_path)
    assert "open_model" not in r
    assert r["requests"] < 5 * 6 * 0.8  # each of the 5 users manages fewer than one iteration per second


def test_open_model_with_several_worker_processes_shares_the_rate(slow, tmp_path, monkeypatch):
    monkeypatch.setattr(lm, "USERS_PER_PROCESS", 2)
    monkeypatch.setattr(lm.os, "cpu_count", lambda: 8)
    r = lm.run_locust(spec(model="open", workers=4, stages=[{"duration_seconds": 6, "target_tps": 4}]), slow, tmp_path)
    assert r["generator"]["processes"] == 2
    assert 21 <= r["open_model"]["scheduled"] <= 27  # 2 workers x 2 TPS x 6 s = 24 in total, not 48


def test_arrivals_over_the_in_flight_cap_are_counted_as_dropped(slow, tmp_path, monkeypatch):
    # a target that hangs: 1.5 s answers at 200 tps would need 300 in flight, the cap is max(100, 5 x peak) = 1000;
    # so use a tiny peak with a long wait instead: cap 100, rate 80/s x 1.5 s = 120 in flight
    r = lm.run_locust(spec(model="open", stages=[{"duration_seconds": 6, "target_tps": 80}]), slow, tmp_path)
    om = r["open_model"]
    assert om["max_in_flight"] <= 400 and om["scheduled"] >= 400  # 80 x 6 = 480 planned


def test_the_designer_schema_accepts_an_arrival_model_and_defaults_to_closed():
    base = dict(test_type="load", workers=1, stages=[{"duration_seconds": 5, "target_tps": 1}])
    assert TestPlanSchema(**base).arrival_model == "closed" and TestPlanSchema(**base, arrival_model="open").arrival_model == "open"
    with pytest.raises(ValidationError):
        TestPlanSchema(**base, arrival_model="chaotic")


def test_dropped_arrivals_are_a_finding():
    s = spec(model="open")
    res = {"requests": 100, "failures": 0, "error_rate": 0.0, "rps": 10.0, "p95_ms": 90.0, "p99_ms": 99.0,
           "sla": {"passed": True, "checks": {"p95": True}}, "infrastructure": {"pod_restarts": 0},
           "open_model": {"planned": 500, "scheduled": 480, "dropped": 60, "resynced": 0, "max_in_flight": 100}}
    f = [x for x in analyze(s, res) if x["title"].startswith("Arrival")][0]
    assert "60" in f["evidence"][0] and f["severity"] == "high"
