import pytest
from pydantic import ValidationError

from app.execution import locust as lm
from app.execution.profiles import MAX_STAGES, expand, users_at
from app.schemas.test_plan import LoadProfile, TestPlanSchema


def test_steps_and_ramps_give_the_right_users():
    stages = [{"duration_seconds": 10, "target_tps": 10},
              {"duration_seconds": 10, "target_tps": 30, "ramp": True},
              {"duration_seconds": 10, "target_tps": 30}]
    assert users_at(stages, 0) == 10 and users_at(stages, 9.9) == 10  # step: flat
    assert users_at(stages, 10) == 10 and users_at(stages, 15) == 20 and users_at(stages, 19.99) == 30  # ramp 10 -> 30
    assert users_at(stages, 25) == 30 and users_at(stages, 30) is None  # run over
    assert users_at([{"duration_seconds": 10, "target_tps": 20, "ramp": True}], 0) == 1  # first ramp starts near 0, never 0 users


def test_sine_starts_at_base_peaks_mid_cycle_and_stays_in_range():
    st = expand("sine", 10, 50, duration_seconds=60, period_seconds=60)
    tps = [s["target_tps"] for s in st]
    assert tps[0] == 10 and max(tps) == 50 and min(tps) >= 10 and sum(s["duration_seconds"] for s in st) == 60
    assert tps.index(max(tps)) == len(tps) // 2  # peak half-way through the cycle


def test_spike_goes_base_peak_base_and_keeps_the_total_duration():
    st = expand("spike", 5, 100, duration_seconds=60, spike_seconds=10)
    assert [s["target_tps"] for s in st] == [5, 100, 5] and sum(s["duration_seconds"] for s in st) == 60
    assert [s["duration_seconds"] for s in st][1] == 10


def test_long_sine_stays_within_the_stage_limit():
    assert len(expand("sine", 1, 9, duration_seconds=7200, period_seconds=600)) <= MAX_STAGES


@pytest.mark.parametrize("bad", [
    dict(kind="sine", base_tps=10, peak_tps=5, duration_seconds=60, period_seconds=30),  # peak below base
    dict(kind="sine", base_tps=1, peak_tps=5, duration_seconds=60),  # no period
    dict(kind="sine", base_tps=1, peak_tps=5, duration_seconds=60, period_seconds=120),  # period longer than run
    dict(kind="spike", base_tps=1, peak_tps=5, duration_seconds=60, spike_seconds=60),  # spike as long as the run
    dict(kind="saw", base_tps=1, peak_tps=5, duration_seconds=60),  # unknown shape
])
def test_bad_profiles_are_rejected(bad):
    with pytest.raises(ValidationError):
        LoadProfile(**bad)


def test_a_plan_needs_stages_or_a_profile_and_the_profile_wins():
    with pytest.raises(ValidationError):
        TestPlanSchema(test_type="load", workers=1)
    p = TestPlanSchema(test_type="load", workers=1, stages=[{"duration_seconds": 5, "target_tps": 1}],
                       profile=dict(kind="spike", base_tps=2, peak_tps=9, duration_seconds=30, spike_seconds=6))
    assert max(s.target_tps for s in p.effective_stages()) == 9


def test_real_ramp_sends_fewer_requests_than_a_flat_step(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from tests.unit.test_locust_runner import spec

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(201)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}"
        ramp = lm.run_locust(spec(run_id="ramp", stages=[{"duration_seconds": 6, "target_tps": 6, "ramp": True}]), url, tmp_path / "a")
        flat = lm.run_locust(spec(run_id="flat", stages=[{"duration_seconds": 6, "target_tps": 6}]), url, tmp_path / "b")
    finally:
        srv.shutdown()
    assert ramp["failures"] == 0 and 0 < ramp["requests"] < flat["requests"]  # ~18 vs ~36


def test_tps_at_matches_the_stages_and_users_at_is_its_ceiling():
    from app.execution.profiles import tps_at

    st = [{"duration_seconds": 10, "target_tps": 10}, {"duration_seconds": 10, "target_tps": 30, "ramp": True}]
    assert tps_at(st, 5) == 10.0 and tps_at(st, 15) == 20.0 and tps_at(st, 20) is None
    assert users_at(st, 12, 1) == 14 and users_at(st, 12, 4) == 4  # 14 tps: 14 users at 1 rps each, ceil(14/4)=4 at 4 rps
