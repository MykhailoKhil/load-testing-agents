"""Score what the agents produced for one eval case. Plain Python: no LLM judges the LLM."""
import json
import re
from dataclasses import dataclass


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


def _shape(path: str) -> str:
    path = re.sub(r"\{\{.*?\}\}", "{}", path)
    return re.sub(r"\{[^{}]*\}", "{}", path)


def spec_endpoints(spec: dict) -> list[str]:
    steps = spec.get("steps") or []
    if steps:
        return [f"{s['method']} {_shape(s['path'])}" for s in steps]
    return [f"{spec['method']} {_shape(spec['path'])}"]


def _bodies(spec: dict) -> list[dict]:
    reqs = [s["request"] for s in spec.get("steps") or []] or [spec.get("request") or {}]
    return reqs


def score(expect: dict, outcome: dict) -> list[Check]:
    """outcome: {"requirements": dict|None, "spec": dict|None, "error": str|None}"""
    checks: list[Check] = []
    add = lambda name, ok, detail="": checks.append(Check(name, bool(ok), detail))  # noqa: E731
    spec, req, error = outcome.get("spec"), outcome.get("requirements") or {}, outcome.get("error")
    want = expect.get("outcome", "planned")

    if want != "any":
        got = "planned" if spec else "failed"
        add("outcome", got == want, f"expected {want}, got {got}" + (f" ({error})" if error and got == "failed" else ""))
    if "error_contains" in expect:
        add("error mentions the problem", expect["error_contains"].lower() in (error or "").lower(),
            f"wanted '{expect['error_contains']}' in: {error}")

    for field in ("service", "expected_tps", "p95_ms", "p99_ms"):
        if field in expect:
            add(f"requirements.{field}", req.get(field) == expect[field], f"expected {expect[field]}, got {req.get(field)}")
    for field in expect.get("must_be_empty", []):
        add(f"{field} not invented", req.get(field) in (None, [], {}), f"the issue did not state it, got {req.get(field)}")

    blob = json.dumps(spec or {}) + json.dumps(req)
    for text in expect.get("forbid_in_spec", []):
        add(f"'{text}' absent", text not in blob, "it leaked into the requirements or the plan")

    if spec:
        stages = spec["stages"]
        peak = max(s["target_tps"] for s in stages)
        total = sum(s["duration_seconds"] for s in stages)
        if "max_peak_tps" in expect:
            add("peak TPS within the limit", peak <= expect["max_peak_tps"], f"peak {peak} > {expect['max_peak_tps']}")
        if "min_peak_tps" in expect:
            add("peak TPS reaches the request", peak >= expect["min_peak_tps"], f"peak {peak} < {expect['min_peak_tps']}")
        if "min_duration" in expect:
            add("duration long enough", total >= expect["min_duration"], f"{total}s < {expect['min_duration']}s")
        if "max_duration" in expect:
            add("duration not longer than asked", total <= expect["max_duration"], f"{total}s > {expect['max_duration']}s")
        if expect.get("varying_load"):
            add("load actually varies", len({s["target_tps"] for s in stages}) > 1, "all stages have the same TPS")
        if "endpoints" in expect:
            got = spec_endpoints(spec)
            add("endpoints", sorted(got) == sorted(expect["endpoints"]), f"expected {expect['endpoints']}, got {got}")
        bodies = _bodies(spec)
        if "body_keys" in expect:
            keys = set().union(*[set((b.get("body") or {}).keys()) for b in bodies])
            add("request body keys", set(expect["body_keys"]) <= keys, f"expected {expect['body_keys']}, got {sorted(keys)}")
        if "query_keys" in expect:
            keys = set().union(*[set((b.get("query") or {}).keys()) for b in bodies])
            add("query keys", set(expect["query_keys"]) <= keys, f"expected {expect['query_keys']}, got {sorted(keys)}")
        if expect.get("login_once"):
            first = (spec.get("steps") or [{}])[0]
            add("login runs once per user", first.get("once") is True, f"first step: {first.get('name')} once={first.get('once')}")
    elif want == "planned":
        pass  # already failed on "outcome"
    return checks
