"""Deterministic findings. Plain Python reads the numbers; the LLM only explains them later.

Every finding is a hypothesis with evidence, never a confirmed root cause.
"""
from app.analysis.correlate import LABELS, explain
from app.execution.locust import DEFAULT_MAX_ERROR_RATE
from app.schemas.execution_spec import TestRunSpec

GENERATOR_CPU_HIGH = 85  # % of one core, average over the run
ITERATION_LIMIT_MS = 1000  # one virtual user is paced at one scenario iteration per second
THROTTLING_HIGH = 0.25  # shortcut: fixed threshold, tune with real data
RPS_SHORTFALL = 0.80


def _planned_avg_tps(spec: TestRunSpec) -> float:
    total, area, prev = 0, 0.0, 0.0
    for s in spec.stages:
        level = (prev + s.target_tps) / 2 if s.ramp else s.target_tps  # a ramp averages its two ends
        area += level * s.duration_seconds
        total += s.duration_seconds
        prev = s.target_tps
    return area / total


def analyze(spec: TestRunSpec, result: dict) -> list[dict]:
    findings = []

    def add(severity, title, evidence, hypothesis, next_steps):
        findings.append({"severity": severity, "title": title, "evidence": evidence,
                         "hypothesis": hypothesis, "next_steps": next_steps})

    sla = result.get("sla", {})
    limits = {"p95": (result["p95_ms"], spec.sla.p95_ms, "ms"),
              "p99": (result["p99_ms"], spec.sla.p99_ms, "ms"),
              "error_rate": (result["error_rate"], spec.sla.error_rate if spec.sla.error_rate is not None else DEFAULT_MAX_ERROR_RATE, "")}
    for name, ok in sla.get("checks", {}).items():
        if not ok:
            got, limit, unit = limits[name]
            add("high", f"SLA violated: {name}", [f"measured {got:g}{unit}, limit {limit:g}{unit}"],
                None, ["Compare with the baseline run", "Check infrastructure metrics for the same window"])

    base = result.get("baseline") or {}
    if base.get("regression"):
        add("high", "Regression vs baseline",
            [f"p95 change {base['p95_change']:+.0%}", f"throughput change {base['rps_change']:+.0%}",
             f"error rate delta {base['error_rate_delta']:+.4f}"] + base["flags"],
            None, ["Diff the application version and configuration against the baseline run",
                   "Repeat the test to rule out noise"])

    infra = result.get("infrastructure") or {}
    moved = explain(result.get("timeline"), result.get("infrastructure_series") or {})
    next_steps = {"cpu_throttling_ratio": ["Inspect CPU limits", "Take a CPU profile under load", "Repeat with higher CPU limits"],
                  "cpu_cores": ["Take a CPU profile under load", "Check autoscaling and CPU requests/limits"],
                  "memory_bytes": ["Check memory limits and garbage-collection logs", "Look for a leak across repeated runs"]}
    for m in moved:
        ev = [m["description"] + " when the latency limit was first exceeded"]
        if m["correlation"] is not None:
            ev.append(f"correlation with p95 over the run: r={m['correlation']:+.2f}")
        add("medium", f"{LABELS[m['metric']]} rose when latency broke", ev, m["hypothesis"], next_steps[m["metric"]])
    degraded = bool(findings)
    throttle = infra.get("cpu_throttling_ratio")
    covered = any(m["metric"] == "cpu_throttling_ratio" for m in moved)  # the time-based finding says it better
    if throttle is not None and throttle > THROTTLING_HIGH and degraded and not covered:
        add("medium", "CPU throttling coincides with degradation",
            [f"throttling ratio {throttle:.0%} (threshold {THROTTLING_HIGH:.0%})"],
            "CPU limits may be constraining request processing",
            ["Inspect CPU limits", "Take a CPU profile under load", "Repeat with higher CPU limits"])
    if (infra.get("pod_restarts") or 0) > 0:
        add("high", "Pod restarts during the test", [f"{infra['pod_restarts']:g} restart(s)"],
            "Application instability (OOM kill or crash) under load",
            ["Check pod events and previous container logs", "Check memory limits"])

    planned = _planned_avg_tps(spec) * spec.iteration_requests()  # requests/s, as Locust reports
    if result["rps"] < RPS_SHORTFALL * planned:
        add("medium", "Throughput below plan",
            [f"achieved {result['rps']:.1f} rps, planned average {planned:.1f} tps"],
            "Either the target is saturated or the load generator is the limit",
            ["Check load-generator CPU and network", "Check target saturation metrics"])

    gen = result.get("generator")
    if gen and gen["cpu_avg"] >= GENERATOR_CPU_HIGH:
        add("high", "Load generator saturated",
            [f"Locust used {gen['cpu_avg']:.0f}% of a core on average (max {gen['cpu_max']:.0f}%)"],
            "The generator, not the target, may be the limit: measured throughput and latency can understate what the target can do",
            ["Treat these numbers as a lower bound", "Lower the TPS, or use more generator processes or machines"])
    if gen and gen.get("processes_wanted", 1) > gen.get("processes", 1):
        add("medium", "Not enough generator processes on this machine",
            [f"the peak load needs about {gen['processes_wanted']} Locust processes, {gen['processes']} could be used (cores or plan.workers)"],
            "One process cannot drive the planned peak, so the peak was probably not reached",
            ["Run on a machine with more cores", "Use distributed workers (Kubernetes), not available yet"])
    per_step = result.get("steps") or {}
    names = [s.name for s in spec.effective_steps() if not s.once]
    if names and all(n in per_step and "avg_ms" in per_step[n] for n in names):
        iteration_ms = sum(per_step[n]["avg_ms"] for n in names)
        if iteration_ms > ITERATION_LIMIT_MS:
            add("medium", "Virtual users cannot keep the planned rate",
                [f"one scenario iteration takes about {iteration_ms:.0f} ms, but each virtual user is paced at one iteration per {ITERATION_LIMIT_MS} ms"],
                "The achieved rate is capped by response time, so the planned TPS was not applied to the target",
                ["Lower the planned TPS expectation or add virtual users per TPS"])
    tl = result.get("timeline") or {}
    if tl.get("latency_breach"):
        b = tl["latency_breach"]
        add("high", "Latency limit first exceeded under load",
            [f"p95 stayed above {spec.sla.p95_ms} ms from t={b['t']}s, with {b['users']} virtual users (planned load about {b['users']} iterations/s; "
             f"measured {b['rps']} rps, a lagging 10 s average)",
             f"best sustained throughput of the run: {tl['max_sustained_rps']} rps"],
            None, [f"Look at infrastructure metrics around t={b['t']}s", "Repeat with a ramp ending just below this load"])
    if tl.get("error_breach"):
        b = tl["error_breach"]
        add("high", "Error budget first exceeded under load",
            [f"errors exceeded the budget from t={b['t']}s, with {b['users']} virtual users (planned load about {b['users']} iterations/s; "
             f"measured {b['rps']} rps, a lagging 10 s average)"],
            None, [f"Check target logs and saturation around t={b['t']}s"])
    om = result.get("open_model")
    if om and om["dropped"]:
        add("high", "Arrival schedule could not be kept",
            [f"{om['dropped']} of {om['scheduled']} arrivals were dropped because {om['max_in_flight']} iterations were already in flight"],
            "The target slowed or hung so much that the generator hit its in-flight cap; the load actually applied was lower than planned",
            ["Treat the result as a failure of the target under this arrival rate", "Look at the target's saturation at the time"])
    pool = result.get("user_pool")
    if pool and pool["rows"] < pool["peak_virtual_users"]:
        add("info", "Test accounts reused",
            [f"{pool['rows']} accounts for up to {pool['peak_virtual_users']} virtual users"],
            "Several virtual users share an account; if the system limits concurrent sessions or locks carts, results are skewed",
            ["Add more test accounts to the users file"])
    for name, st in (result.get("steps") or {}).items():
        if st["failures"] and st["failures"] == st["requests"] and len(result["steps"]) > 1:
            add("high", f"Step always fails: {name}", [f"{st['failures']} of {st['requests']} requests failed"],
                "Later steps that depend on it never ran; check the endpoint, credentials and test data",
                ["Run this step alone against the target", "Check the test accounts"])
    if not infra:
        add("info", "No infrastructure data",
            ["no infrastructure metrics for this run"] + ([result["infrastructure_error"]] if result.get("infrastructure_error") else []),
            None, ["Set PROMETHEUS_URL and the target's namespace/pod regex"])
    return findings
