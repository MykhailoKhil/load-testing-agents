import httpx

from app.analysis.correlate import at_breach, correlations, explain, pearson
from app.analysis.rules import analyze
from app.monitoring.prometheus import PrometheusClient
from app.schemas.execution_spec import TestRunSpec


def test_pearson_needs_enough_points_and_variation():
    assert pearson([1, 2, 3], [1, 2, 3]) is None  # too few
    assert pearson([1.0] * 10, list(range(10))) is None  # flat series
    assert round(pearson(list(range(10)), [2 * i + 1 for i in range(10)]), 2) == 1.0
    assert round(pearson(list(range(10)), [-i for i in range(10)]), 2) == -1.0


def latency(n=60, breach=30):
    return [[t, t + 1, 50.0 if t < breach else 50.0 + (t - breach) * 20] for t in range(n)]


def infra(throttle_after=30, n=60, step=5):
    return {"cpu_throttling_ratio": [[t, 0.02 if t < throttle_after else 0.02 + (t - throttle_after) * 0.015] for t in range(0, n, step)],
            "memory_bytes": [[t, 200e6] for t in range(0, n, step)],
            "cpu_cores": [[t, 0.5] for t in range(0, n, step)]}


def timeline(breach_t=30):
    return {"series": latency(breach=breach_t), "latency_breach": {"t": breach_t, "users": 31, "rps": 25.0},
            "max_sustained_rps": 40.0, "seconds": 60, "error_breach": None}


def test_only_the_metric_that_moved_is_reported_with_its_correlation():
    out = explain(timeline(), infra())
    assert [m["metric"] for m in out] == ["cpu_throttling_ratio"]  # flat memory and CPU are not blamed
    assert "from 2% to" in out[0]["description"] and out[0]["correlation"] > 0.8
    assert "CPU limits" in out[0]["hypothesis"]


def test_a_series_without_a_label_is_ignored_instead_of_crashing_the_analysis():
    series = infra()
    series["pod_restarts"] = [[t, float(t > 30)] for t in range(0, 60, 5)]  # the real Prometheus client returns this too
    assert [m["metric"] for m in explain(timeline(), series)] == ["cpu_throttling_ratio"]


def test_nothing_moved_no_breach_or_no_data_means_no_claims():
    flat = {k: [[t, 1.0] for t in range(0, 60, 5)] for k in ("cpu_cores", "cpu_throttling_ratio", "memory_bytes")}
    assert explain(timeline(), flat) == []
    assert explain({"series": latency(), "latency_breach": None}, infra()) == []
    assert explain(timeline(), {}) == []
    assert at_breach(infra(), 2.0) == {}  # not enough samples before the breach to call a baseline


def spec():
    return TestRunSpec(run_id="r", service="s", environment="staging", test_type="load", target_id="t", method="GET",
                       path="/x", workers=1, sla={"p95_ms": 100}, script_commit_sha="x",
                       stages=[{"duration_seconds": 60, "target_tps": 50}])


def test_the_finding_names_what_rose_and_replaces_the_coarse_throttling_rule():
    res = {"requests": 1000, "failures": 0, "error_rate": 0.0, "rps": 40.0, "p95_ms": 90.0, "p99_ms": 99.0,
           "sla": {"passed": False, "checks": {"p95": False}}, "timeline": timeline(),
           "infrastructure": {"cpu_throttling_ratio": 0.4, "pod_restarts": 0}, "infrastructure_series": infra()}
    titles = [f["title"] for f in analyze(spec(), res)]
    assert "CPU throttling rose when latency broke" in titles
    assert "CPU throttling coincides with degradation" not in titles  # said once, with the time evidence
    f = [x for x in analyze(spec(), res) if x["title"].startswith("CPU throttling rose")][0]
    assert "when the latency limit was first exceeded" in f["evidence"][0] and "r=+" in f["evidence"][1]


def test_range_metrics_returns_relative_seconds_and_rejects_unsafe_labels():
    seen = []

    def handler(req):
        seen.append(req.url.params)
        vals = [[1000 + i * 5, str(i)] for i in range(4)]
        return httpx.Response(200, json={"status": "success", "data": {"result": [{"values": vals}]}})

    c = PrometheusClient("http://prom", transport=httpx.MockTransport(handler))
    out = c.range_metrics("staging", "orders-.*", 1000, 1015, step=5)
    assert out["cpu_cores"] == [[0.0, 0.0], [5.0, 1.0], [10.0, 2.0], [15.0, 3.0]]
    assert len(seen) == 4 and seen[0]["step"] == "5" and seen[0]["start"] == "1000"  # four whitelisted queries only
    try:
        c.range_metrics('x"} or up #', "p", 0, 10)
        raise AssertionError("unsafe value accepted")
    except ValueError:
        pass
