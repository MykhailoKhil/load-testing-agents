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
