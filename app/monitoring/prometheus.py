import re

import httpx

# Only these queries can run. Targets supply namespace/pod regex, never PromQL.
QUERIES = {
    "cpu_cores": 'sum(rate(container_cpu_usage_seconds_total{{namespace="{ns}",pod=~"{pod}"}}[{w}s]))',
    "cpu_throttling_ratio": (
        'sum(rate(container_cpu_cfs_throttled_periods_total{{namespace="{ns}",pod=~"{pod}"}}[{w}s]))'
        ' / clamp_min(sum(rate(container_cpu_cfs_periods_total{{namespace="{ns}",pod=~"{pod}"}}[{w}s])), 0.000001)'
    ),
    "memory_bytes": 'sum(container_memory_working_set_bytes{{namespace="{ns}",pod=~"{pod}"}})',
    "pod_restarts": 'sum(increase(kube_pod_container_status_restarts_total{{namespace="{ns}",pod=~"{pod}"}}[{w}s]))',
}
# Label values must be plain: no quotes/braces that could break out of the selector.
_SAFE = re.compile(r"^[A-Za-z0-9_.*+|()\[\]-]+$")


class PrometheusClient:
    def __init__(self, url: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=url.rstrip("/"), timeout=15, transport=transport)

    def _scalar(self, promql: str) -> float | None:
        r = self._http.get("/api/v1/query", params={"query": promql})
        r.raise_for_status()
        body = r.json()
        if body.get("status") != "success":
            raise RuntimeError("Prometheus query failed")
        result = body["data"]["result"]
        return float(result[0]["value"][1]) if result else None

    def range_metrics(self, namespace: str, pod_regex: str, start: float, end: float, step: int = 5,
                      window: int = 15) -> dict[str, list[list[float]]]:
        """Time series of the whitelisted metrics between start and end (unix seconds), as [[seconds since start, value]]."""
        for v in (namespace, pod_regex):
            if not _SAFE.match(v):
                raise ValueError(f"unsafe label value: {v!r}")
        out = {}
        for name, q in QUERIES.items():
            r = self._http.get("/api/v1/query_range", params={
                "query": q.format(ns=namespace, pod=pod_regex, w=window), "start": start, "end": end, "step": step})
            r.raise_for_status()
            body = r.json()
            if body.get("status") != "success":
                raise RuntimeError("Prometheus query failed")
            series = body["data"]["result"]
            out[name] = [[float(t) - start, float(v)] for t, v in series[0]["values"]] if series else []
        return out

    def service_metrics(self, namespace: str, pod_regex: str, window_seconds: int) -> dict:
        """Aggregated infrastructure summary over the last `window_seconds`. None = no data."""
        for v in (namespace, pod_regex):
            if not _SAFE.match(v):
                raise ValueError(f"unsafe label value: {v!r}")
        w = max(int(window_seconds), 1)
        return {name: self._scalar(q.format(ns=namespace, pod=pod_regex, w=w)) for name, q in QUERIES.items()}
