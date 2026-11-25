"""Static review of a plan before a human approves it. Plain Python, advisory: it never blocks.

Policy (limits, sandbox payments) blocks what is forbidden; this points at plans that are allowed but
likely to produce misleading results or surprise someone.
"""
import re

from app.execution.locust import USERS_PER_PROCESS
from app.schemas.execution_spec import TestRunSpec

MIN_TOTAL_SECONDS = 30
MIN_PEAK_HOLD_SECONDS = 60
SMALL_PEAK = 20  # below this, warm-up and hold time hardly matter
ABRUPT_FACTOR = 5
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
_PLACEHOLDER = re.compile(r"\{\{.*?\}\}")


def _has_placeholder(*parts) -> bool:
    return any(_PLACEHOLDER.search(str(p)) for p in parts)


def review_plan(spec: TestRunSpec) -> list[dict]:
    out: list[dict] = []

    def add(severity: str, check: str, message: str):
        out.append({"severity": severity, "check": check, "message": message})

    stages = spec.stages
    peak = max(s.target_tps for s in stages)
    total = sum(s.duration_seconds for s in stages)

    if peak >= SMALL_PEAK:
        first = stages[0]
        if not first.ramp and first.target_tps >= 0.5 * peak:
            add("warn", "no warm-up", f"the load starts at {first.target_tps} TPS straight away; a cold target "
                f"(caches, connection pools, autoscaling) will distort the first minutes")
        hold = sum(s.duration_seconds for s in stages if s.target_tps >= 0.9 * peak and not s.ramp)
        if hold < MIN_PEAK_HOLD_SECONDS:
            add("warn", "short peak", f"the peak ({peak} TPS) is held for only {hold}s; percentiles need about "
                f"{MIN_PEAK_HOLD_SECONDS}s at the peak to settle")
    if total < MIN_TOTAL_SECONDS:
        add("warn", "very short test", f"the whole test is {total}s; results will be noisy")
    prev = None
    for s in stages:
        if prev and not s.ramp and s.target_tps > ABRUPT_FACTOR * prev and s.target_tps >= SMALL_PEAK:
            add("info", "abrupt jump", f"load jumps from {prev} to {s.target_tps} TPS in one step (use a ramp to find where it breaks)")
            break
        prev = s.target_tps

    steps = spec.effective_steps()
    mutating = [s for s in steps if s.method in MUTATING]
    if mutating:
        names = ", ".join(f"{s.method} {s.path}" for s in mutating)
        add("info", "creates data", f"these requests change data in {spec.environment.value}: {names}")
    for s in mutating:
        r = s.request
        if (r.body or r.query) and not _has_placeholder(s.path, r.body, r.query, r.headers):
            add("warn", "identical requests", f"'{s.name}' sends exactly the same data every time; uniqueness rules, "
                f"duplicate checks or caches may make the results unrepresentative (use {{{{uuid}}}}, {{{{seq}}}} or {{{{int:1-100}}}})")
        if s.is_payment and not any(h.lower() == "idempotency-key" for h in r.headers):
            add("warn", "payment without idempotency key", f"'{s.name}' looks like a payment but sends no Idempotency-Key header")
        if s.method in MUTATING and not s.expect_status:
            add("info", "any success status", f"'{s.name}' counts every status below 400 as success; set expect_status (for example [201])")

    if spec.model == "open":
        add("info", "open model", f"iterations start at the planned rate whatever the target does; if it slows down, requests pile up "
            f"(in flight is capped at max(100, 5 x peak) = {max(100, 5 * peak)}) instead of the load easing off")
    if spec.sla.p99_ms is None and spec.sla.error_rate is None:
        add("info", "thin SLA", "only p95 is specified; the default error cap of 1% applies and p99 is not checked")
    if peak > USERS_PER_PROCESS and spec.workers < 2:
        add("warn", "one worker for a big peak", f"{peak} TPS needs about {-(-peak // USERS_PER_PROCESS)} Locust processes, the plan allows {spec.workers}")
    return out


def summarize(review: list[dict]) -> str:
    warns = [r for r in review if r["severity"] == "warn"]
    if not review:
        return "Review: no concerns."
    head = f"Review: {len(warns)} warning(s), {len(review) - len(warns)} note(s)."
    return head + " " + " ".join(f"[{r['severity']}] {r['message']}." for r in sorted(review, key=lambda r: r["severity"] != "warn"))
