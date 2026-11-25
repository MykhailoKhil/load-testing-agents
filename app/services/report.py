from app.schemas.execution_spec import TestRunSpec


def build_report(run_id: str, spec: TestRunSpec, result: dict, findings: list[dict], analysis: dict | None) -> str:
    ok = result["sla"]["passed"]
    plan = " -> ".join(f"{s.target_tps} tps x {s.duration_seconds}s" for s in spec.stages)
    steps = spec.effective_steps()
    lines = [
        f"# Performance report: {spec.service} ({run_id})",
        "",
        f"**SLA: {'PASSED' if ok else 'FAILED'}** | environment: {spec.environment.value} | "
        "endpoint: " + (f"`{spec.method} {spec.path}`" if not spec.steps else "scenario " + " -> ".join(s.name for s in steps)),
        f"Workload: {plan}",
        "",
        *(["> WARNING: the load generator was saturated; numbers below may understate the target.", ""]
          if any(f["title"] == "Load generator saturated" for f in findings) else []),
        "## Results",
        "| Metric | Value | Limit | OK |", "|---|---|---|---|",
        f"| p95 | {result['p95_ms']:g} ms | {spec.sla.p95_ms} ms | {result['sla']['checks'].get('p95')} |",
        f"| p99 | {result['p99_ms']:g} ms | {spec.sla.p99_ms or '-'} | {result['sla']['checks'].get('p99', '-')} |",
        f"| error rate | {result['error_rate']:.4f} | {spec.sla.error_rate if spec.sla.error_rate is not None else '1% (default)'} "
        f"| {result['sla']['checks'].get('error_rate', '-')} |",
        f"| throughput | {result['rps']:.1f} rps | | |",
        f"| requests / failures | {result['requests']} / {result['failures']} | | |",
    ]
    tl = result.get("timeline")
    if tl:
        lines += ["", "## Load vs latency", f"- best sustained throughput: {tl['max_sustained_rps']} rps over {tl['seconds']} s"]
        for key, label in (("latency_breach", "p95 limit first exceeded"), ("error_breach", "error budget first exceeded")):
            b = tl.get(key)
            lines.append(f"- {label}: " + (f"from t={b['t']}s with {b['users']} virtual users (about {b['users']} iterations/s; measured {b['rps']} rps)" if b else "never"))
    om = result.get("open_model")
    if om:
        lines += ["", f"Open arrival model: {om['scheduled']} of about {om['planned']} planned iterations were started, "
                      f"{om['dropped']} dropped, at most {om['max_in_flight']} in flight at once"]
    if result.get("generator"):
        g = result["generator"]
        lines += ["", f"Load generator CPU: avg {g['cpu_avg']}% / max {g['cpu_max']}% of one core ({g['samples']} samples)"]
    if len(result.get("steps") or {}) > 1:
        lines += ["", "## Steps", "| Step | Requests | Failures | p95 ms | p99 ms |", "|---|---|---|---|---|"]
        lines += [f"| {n} | {s['requests']} | {s['failures']} | {s['p95_ms']:g} | {s['p99_ms']:g} |"
                  for n, s in result["steps"].items()]
    if result.get("infrastructure"):
        lines += ["", "## Infrastructure", *[f"- {k}: {v}" for k, v in result["infrastructure"].items()]]
    b = result.get("baseline")
    if b:
        lines += ["", "## Baseline"]
        lines += [f"- baseline run {b['run_id']}: " + (b.get("reason", "") if b.get("comparable") is False else
                  f"p95 {b['p95_change']:+.0%}, throughput {b['rps_change']:+.0%}, "
                  f"errors {b['error_rate_delta']:+.4f}, regression: {b['regression']}")]
    lines += ["", "## Findings (hypotheses, not confirmed root causes)"]
    for f in findings or [{"severity": "info", "title": "No issues detected", "evidence": [], "hypothesis": None, "next_steps": []}]:
        lines.append(f"### [{f['severity']}] {f['title']}")
        lines += [f"- evidence: {e}" for e in f["evidence"]]
        if f["hypothesis"]:
            lines.append(f"- hypothesis: {f['hypothesis']}")
        lines += [f"- next: {n}" for n in f["next_steps"]]
    lines += ["", "## AI summary (interpretation of the numbers above, not a measurement)"]
    if analysis:
        lines += [analysis["summary"], *[f"- experiment: {e}" for e in analysis["next_experiments"]]]
    else:
        lines.append("Not available (LLM not configured or failed).")
    return "\n".join(lines) + "\n"
