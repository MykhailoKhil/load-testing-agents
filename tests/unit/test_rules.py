from app.analysis.rules import analyze
from app.schemas.execution_spec import TestRunSpec

SPEC = TestRunSpec(run_id="r", service="orders-api", environment="staging", test_type="load",
                   target_id="orders-api", method="GET", path="/x", workers=1, script_commit_sha="x",
                   stages=[{"duration_seconds": 100, "target_tps": 100}],
                   sla={"p95_ms": 300, "p99_ms": 500, "error_rate": 0.01})


def res(**over):
    base = {"requests": 1000, "failures": 0, "error_rate": 0.0, "rps": 100.0, "p95_ms": 100.0, "p99_ms": 120.0,
            "sla": {"passed": True, "checks": {"p95": True, "p99": True, "error_rate": True}},
            "infrastructure": {"cpu_throttling_ratio": 0.0, "pod_restarts": 0}}
    return {**base, **over}


def titles(r):
    return [f["title"] for f in analyze(SPEC, r)]


def test_healthy_run_has_no_findings():
    assert titles(res()) == []


def test_sla_violation_reports_numbers():
    r = res(p95_ms=450.0, sla={"passed": False, "checks": {"p95": False}})
    f = analyze(SPEC, r)[0]
    assert f["title"] == "SLA violated: p95" and "450" in f["evidence"][0] and "300" in f["evidence"][0]


def test_throttling_only_flagged_when_degraded():
    hot = {"cpu_throttling_ratio": 0.4, "pod_restarts": 0}
    assert "CPU throttling coincides with degradation" not in titles(res(infrastructure=hot))
    bad = res(infrastructure=hot, p95_ms=450.0, sla={"passed": False, "checks": {"p95": False}})
    assert "CPU throttling coincides with degradation" in titles(bad)


def test_restarts_and_shortfall_and_missing_infra():
    assert "Pod restarts during the test" in titles(res(infrastructure={"pod_restarts": 2}))
    assert "Throughput below plan" in titles(res(rps=50.0))
    assert "No infrastructure data" in titles({k: v for k, v in res().items() if k != "infrastructure"})


def test_regression_finding():
    base = {"regression": True, "p95_change": 0.5, "rps_change": -0.2, "error_rate_delta": 0.0, "flags": ["p95 latency increased"]}
    assert "Regression vs baseline" in titles(res(baseline=base))


def test_scenario_findings_step_always_fails_and_reused_accounts():
    steps = {"login": {"requests": 5, "failures": 5, "p95_ms": 9, "p99_ms": 9},
             "pay": {"requests": 0, "failures": 0, "p95_ms": 0, "p99_ms": 0}}
    r = res(steps=steps, user_pool={"rows": 2, "peak_virtual_users": 10})
    t = titles(r)
    assert "Step always fails: login" in t and "Test accounts reused" in t
    assert "Step always fails: pay" not in t


def test_saturated_generator_is_flagged_and_a_busy_but_fine_one_is_not():
    t = titles(res(generator={"cpu_avg": 97.0, "cpu_max": 100.0, "samples": 30}))
    assert "Load generator saturated" in t
    assert "Load generator saturated" not in titles(res(generator={"cpu_avg": 40.0, "cpu_max": 70.0, "samples": 30}))
    f = [x for x in analyze(SPEC, res(generator={"cpu_avg": 97.0, "cpu_max": 100.0, "samples": 3})) if "saturated" in x["title"]][0]
    assert f["severity"] == "high" and "lower bound" in f["next_steps"][0]


def test_slow_iterations_are_flagged_because_virtual_users_cannot_keep_the_rate():
    from app.schemas.execution_spec import Step

    sc = SPEC.model_copy(update={"method": None, "path": None, "steps": [
        Step(name="login", method="POST", path="/l", once=True), Step(name="a", method="GET", path="/a"),
        Step(name="b", method="GET", path="/b")]})
    def mk(**avg):
        return {n: {"requests": 10, "failures": 0, "avg_ms": a, "p95_ms": a, "p99_ms": a} for n, a in avg.items()}

    fast = mk(login=900, a=200, b=300)  # 500 ms per iteration: fine, login runs once per user
    slow = mk(login=10, a=700, b=600)   # 1300 ms: too slow
    assert "Virtual users cannot keep the planned rate" not in [f["title"] for f in analyze(sc, res(steps=fast))]
    f = [x for x in analyze(sc, res(steps=slow)) if x["title"].startswith("Virtual users")][0]
    assert "1300" in f["evidence"][0]


def test_too_few_local_processes_for_the_peak_is_flagged():
    f = titles(res(generator={"cpu_avg": 20.0, "cpu_max": 30.0, "samples": 9, "processes": 2, "processes_wanted": 6}))
    assert "Not enough generator processes on this machine" in f
    assert "Not enough generator processes on this machine" not in titles(
        res(generator={"cpu_avg": 20.0, "cpu_max": 30.0, "samples": 9, "processes": 6, "processes_wanted": 6}))
