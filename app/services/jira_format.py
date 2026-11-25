"""Comments for Jira, as Atlassian Document Format (ADF): real headings, tables, panels and lists.

Plain text or Markdown looks broken in Jira (the v2 comment API reads wiki markup: '#' becomes a numbered list, tables
and **bold** do not render). ADF is structured JSON, so nothing needs escaping and it renders the same everywhere.
"""
from app.schemas.execution_spec import TestRunSpec

MAX_ITEMS = 12  # a comment is read by a person: cap long lists
SEVERITY = {"high": "HIGH", "medium": "MEDIUM", "info": "NOTE", "warn": "WARNING"}
CLI = "python -m app.cli"


# --- tiny ADF builder -------------------------------------------------------------------------------------------
def t(text: str, *marks: str) -> dict:
    node = {"type": "text", "text": str(text)}
    if marks:
        node["marks"] = [{"type": m} for m in marks]
    return node


def _inline(parts) -> list[dict]:
    out = [p if isinstance(p, dict) else t(p) for p in parts if p not in ("", None)]
    return [n for n in out if n.get("type") != "text" or n["text"] != ""]


def p(*parts) -> dict:
    return {"type": "paragraph", "content": _inline(parts)}


def h(level: int, text: str) -> dict:
    return {"type": "heading", "attrs": {"level": level}, "content": [t(text)]}


def ul(items: list) -> dict:
    return {"type": "bulletList", "content": [
        {"type": "listItem", "content": [i if isinstance(i, dict) and i.get("type") in ("paragraph", "bulletList") else
                                         p(*(i if isinstance(i, (list, tuple)) else [i]))]} for i in items[:MAX_ITEMS]]}


def cell(value, header: bool = False) -> dict:
    return {"type": "tableHeader" if header else "tableCell", "attrs": {},
            "content": [p(*(value if isinstance(value, (list, tuple)) else [value]))]}


def table(header: list[str] | None, rows: list[list]) -> dict:
    """With a header: a header row. With header=None: a facts table whose FIRST COLUMN is the header (label | value)."""
    if header:
        return {"type": "table", "attrs": {"isNumberColumnEnabled": False, "layout": "default"}, "content": [
            {"type": "tableRow", "content": [cell(c, True) for c in header]},
            *[{"type": "tableRow", "content": [cell(c) for c in row]} for row in rows]]}
    return {"type": "table", "attrs": {"isNumberColumnEnabled": False, "layout": "default"}, "content": [
        {"type": "tableRow", "content": [cell(row[0], True), *[cell(c) for c in row[1:]]]} for row in rows]}


def panel(kind: str, *content) -> dict:  # kind: info | note | success | warning | error
    return {"type": "panel", "attrs": {"panelType": kind}, "content": list(content)}


def code_block(text: str, language: str = "bash") -> dict:
    return {"type": "codeBlock", "attrs": {"language": language}, "content": [t(text)]}


def doc(*nodes) -> dict:
    return {"type": "doc", "version": 1, "content": [n for n in nodes if n]}


def flatten(node) -> str:
    """The plain text of a document (for logs and tests)."""
    if isinstance(node, dict):
        return node["text"] if node.get("type") == "text" else " ".join(flatten(c) for c in node.get("content", []))
    return " ".join(flatten(c) for c in node)


# --- wording ----------------------------------------------------------------------------------------------------
def _what(spec: TestRunSpec) -> str:
    if spec.steps:
        return "scenario: " + " → ".join(s.name for s in spec.steps)
    return f"{spec.method} {spec.path}"


def _workload(spec: TestRunSpec) -> str:
    return " → ".join(f"{s.target_tps} TPS{' (ramp)' if s.ramp else ''} × {s.duration_seconds}s" for s in spec.stages)


def _sla(spec: TestRunSpec) -> str:
    s = spec.sla
    parts = [f"p95 ≤ {s.p95_ms} ms"]
    if s.p99_ms:
        parts.append(f"p99 ≤ {s.p99_ms} ms")
    parts.append(f"errors ≤ {s.error_rate:.1%}" if s.error_rate is not None else "errors ≤ 1% (default)")
    return " · ".join(parts)


def _short(text: str, limit: int = 700) -> str:
    """A comment is read by a person: cut a long summary at a sentence end and point to the full text."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: end + 1] if end > limit // 2 else cut.rstrip()) + " … (the full text is in report.md)"


def _facts(spec: TestRunSpec, run_id: str) -> dict:
    """The key facts as a short list. (A label | value table rendered with a stray empty bar on top in Jira.)"""
    peak = max(s.target_tps for s in spec.stages)
    total = sum(s.duration_seconds for s in spec.stages)
    return ul([
        [t("Run: ", "strong"), t(run_id, "code")],
        [t("Target: ", "strong"), f"{spec.service} ({spec.environment.value})"],
        [t("What: ", "strong"), t(_what(spec), "code") if not spec.steps else _what(spec)],
        [t("Load: ", "strong"), _workload(spec)],
        [t("Peak / duration: ", "strong"), f"{peak} TPS · {total}s · {spec.model} model"],
        [t("SLA: ", "strong"), _sla(spec)],
    ])


def _evidence(f: dict) -> list[dict]:
    out = [ul(f["evidence"])] if f.get("evidence") else []
    if f.get("hypothesis"):
        out.append(p(t("Hypothesis (not a confirmed cause): ", "em"), f["hypothesis"]))
    if f.get("next_steps"):
        out += [p(t("Next:", "strong")), ul(f["next_steps"])]
    return out


# --- comments ---------------------------------------------------------------------------------------------------
def plan_comment(run_id: str, spec: TestRunSpec, review: list[dict], notes: list[str]) -> dict:
    warns = [r for r in review if r["severity"] == "warn"]
    items = sorted(review, key=lambda r: r["severity"] != "warn")
    return doc(
        panel("info", p(t("Test plan ready for approval", "strong"), " — nothing has been run yet.")),
        _facts(spec, run_id),
        h(4, f"Review: {len(warns)} warning(s), {len(review) - len(warns)} note(s)" if review else "Review: no concerns"),
        ul([[t(SEVERITY.get(r["severity"], r["severity"]).capitalize() + ": ", "strong"), r["message"]] for r in items]) if items else None,
        h(4, "Added from the API document and linked pages") if notes else None,
        ul(notes) if notes else None,
        h(4, "To go ahead"),
        p("Approve the plan, then the execution (two people if the two-person rule is on), then start it:"),
        code_block(f"{CLI} approve-plan {run_id} --by <you>\n{CLI} approve-execution {run_id} --by <you>\n{CLI} start {run_id} --by <you>"),
    )


def failure_comment(what: str, run_id: str, error: str) -> dict:
    return doc(panel("error", p(t(what, "strong"))), p(t("Run ", "strong"), t(run_id, "code")), p(t("Reason: ", "strong"), error or "unknown"))


def report_comment(run_id: str, spec: TestRunSpec, result: dict) -> dict:
    ok = result["sla"]["passed"]
    checks = result["sla"]["checks"]
    mark = lambda k: "✔" if checks.get(k) else ("✘" if k in checks else "–")  # noqa: E731
    gen = result.get("generator")
    findings = result.get("findings") or []
    analysis = result.get("analysis")
    nodes = [
        panel("success" if ok else "error", p(
            t(f"SLA {'PASSED' if ok else 'FAILED'}", "strong"),
            f" — p95 {result['p95_ms']:g} ms (limit {spec.sla.p95_ms} ms), {result['rps']:.1f} requests/s, "
            f"{result['requests']} requests, {result['failures']} failed")),
        *([panel("warning", p(t("The load generator was saturated", "strong"), " — the numbers may understate what the target can do."))]
          if any(f["title"] == "Load generator saturated" for f in findings) else []),
        _facts(spec, run_id),
        h(4, "Results"),
        table(["Metric", "Measured", "Limit", ""], [
            ["p95", f"{result['p95_ms']:g} ms", f"{spec.sla.p95_ms} ms", mark("p95")],
            ["p99", f"{result['p99_ms']:g} ms", f"{spec.sla.p99_ms} ms" if spec.sla.p99_ms else "–", mark("p99")],
            ["Error rate", f"{result['error_rate']:.2%}", f"{spec.sla.error_rate:.1%}" if spec.sla.error_rate is not None else "1% (default)", mark("error_rate")],
            ["Throughput", f"{result['rps']:.1f} rps", "", ""],
        ]),
    ]
    steps = result.get("steps") or {}
    if len(steps) > 1:
        nodes += [h(4, "Steps"), table(["Step", "Requests", "Failed", "p95 ms", "p99 ms"],
                                       [[n, str(s["requests"]), str(s["failures"]), f"{s['p95_ms']:g}", f"{s['p99_ms']:g}"] for n, s in steps.items()])]
    tl = result.get("timeline")
    if tl:
        rows = [f"Best sustained throughput: {tl['max_sustained_rps']} rps over {tl['seconds']} s"]
        for key, label in (("latency_breach", "p95 limit first exceeded"), ("error_breach", "Error budget first exceeded")):
            b = tl.get(key)
            rows.append(f"{label}: " + (f"from t={b['t']}s with {b['users']} virtual users" if b else "never"))
        nodes += [h(4, "Load versus latency"), ul(rows)]
    if result.get("infrastructure"):
        names = {"cpu_cores": "CPU (cores)", "cpu_throttling_ratio": "CPU throttling", "memory_bytes": "Memory", "pod_restarts": "Pod restarts"}
        fmt = {"cpu_throttling_ratio": lambda v: f"{v:.1%}", "memory_bytes": lambda v: f"{v / 1e6:.0f} MB"}
        nodes += [h(4, "Infrastructure"), ul([f"{names.get(k, k)}: " + ("no data" if v is None else fmt.get(k, lambda x: f'{x:.2f}')(v))
                                              for k, v in result["infrastructure"].items()])]
    b = result.get("baseline")
    if b:
        nodes += [h(4, "Compared with the baseline"), ul([
            b.get("reason", "") if b.get("comparable") is False else
            f"p95 {b['p95_change']:+.0%}, throughput {b['rps_change']:+.0%}, error rate {b['error_rate_delta']:+.4f}"
            + (" — REGRESSION" if b["regression"] else " — no regression")])]
    om = result.get("open_model")
    if om:
        nodes.append(p(t("Open arrival model: ", "strong"), f"{om['scheduled']} of about {om['planned']} planned iterations started, "
                       f"{om['dropped']} dropped, at most {om['max_in_flight']} in flight."))
    if gen:
        nodes.append(p(t("Load generator CPU: ", "strong"), f"average {gen['cpu_avg']}% / peak {gen['cpu_max']}% of one core."))
    nodes.append(h(4, "Findings (hypotheses with evidence, not confirmed causes)"))
    real = [f for f in findings if f["severity"] != "info"]
    notes = [f for f in findings if f["severity"] == "info"]
    if not real:
        nodes.append(p("No problems found."))
    for f in real[:MAX_ITEMS]:
        nodes += [p(t(f"[{SEVERITY.get(f['severity'], f['severity'])}] ", "strong"), t(f["title"], "strong")), *_evidence(f)]
    if notes:
        nodes += [p(t("Notes", "strong")), ul([[n["title"] + (": " + "; ".join(n["evidence"]) if n.get("evidence") else "")] for n in notes])]
    if analysis:
        nodes += [h(4, "AI summary (an interpretation of the numbers above, not a measurement)"), p(_short(analysis["summary"]))]
        if analysis.get("next_experiments"):
            nodes += [p(t("Suggested follow-ups:", "strong")), ul(analysis["next_experiments"])]
    nodes += [{"type": "rule"}, p(t(f"Files: artifacts/{run_id}/ (report.md, metadata.json, Locust CSV and HTML). "
                                    f"Show it: {CLI} show {run_id}", "em"))]
    return doc(*nodes)
