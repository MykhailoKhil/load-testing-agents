import httpx
import pytest

from app.monitoring.prometheus import PrometheusClient
from app.services.baseline import detect_regression

BASE = {"p95_ms": 100.0, "rps": 1000.0, "error_rate": 0.001}


def client(handler):
    return PrometheusClient("http://prom", transport=httpx.MockTransport(handler))


def ok(value):
    return {"status": "success", "data": {"result": [{"value": [0, str(value)]}] if value is not None else []}}


def test_service_metrics_runs_only_whitelisted_queries():
    seen = []

    def handler(req):
        seen.append(req.url.params["query"])
        return httpx.Response(200, json=ok(0.5))

    out = client(handler).service_metrics("staging", "orders-api-.*", 600)
    assert set(out) == {"cpu_cores", "cpu_throttling_ratio", "memory_bytes", "pod_restarts"}
    assert all(v == 0.5 for v in out.values())
    assert all('namespace="staging"' in q and "[600s]" in q or "memory" in q for q in seen)


def test_no_data_is_none_not_zero():
    out = client(lambda r: httpx.Response(200, json=ok(None))).service_metrics("a", "b-.*", 60)
    assert all(v is None for v in out.values())


@pytest.mark.parametrize("ns", ['x"} or vector(1) #', "a b", "a{b}"])
def test_unsafe_label_values_rejected(ns):
    with pytest.raises(ValueError):
        client(lambda r: httpx.Response(200, json=ok(1))).service_metrics(ns, "p-.*", 60)


def test_prometheus_error_raises():
    with pytest.raises(RuntimeError):
        client(lambda r: httpx.Response(200, json={"status": "error"})).service_metrics("a", "b", 60)


def test_regression_detected_and_not():
    bad = detect_regression(BASE, {"p95_ms": 150.0, "rps": 800.0, "error_rate": 0.03})
    assert bad["regression"] and len(bad["flags"]) == 3
    good = detect_regression(BASE, {"p95_ms": 105.0, "rps": 990.0, "error_rate": 0.001})
    assert not good["regression"] and good["flags"] == []
