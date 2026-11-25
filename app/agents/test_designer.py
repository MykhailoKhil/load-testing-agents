from app.ai.client import LLM
from app.execution.locust import template_hash
from app.execution.policy import TARGETS
from app.schemas.execution_spec import SLA, Environment, RequestTemplate, TestRunSpec
from app.schemas.requirements import RequirementsSchema
from app.schemas.test_plan import TestPlanSchema

PROMPT = """Design a performance test plan for these requirements (JSON):
{requirements}

Return test_type, stages (duration_seconds, target_tps, ramp: true to move linearly from the previous
stage's TPS; use stages for warm-up, ramp-up, steady state, cool-down), workers and a short rationale. If the requirements ask for sinusoidal or spike load, return `profile` (kind sine or spike, base_tps,
peak_tps, duration_seconds, period_seconds for sine, spike_seconds for spike) instead of stages.
Set arrival_model to "open" only when the requirements describe traffic that arrives at a given rate
regardless of how fast the system answers (requests per second from many independent clients); use
"closed" (default) for a fixed number of concurrent users.
Do not return SLA values; they come from the requirements.
If the requirements contain workload_notes, follow them exactly: the shape, the peak and the total duration
(for example a 2-minute spike test is 120 seconds, not more). target_tps means scenario iterations per second. Use only numbers supported by the requirements. HARD LIMITS (the plan is rejected if exceeded):
- target_tps in every stage <= {max_tps}
- sum of all stage duration_seconds <= {max_duration}
- workers <= {max_workers}
{feedback}"""


class IncompleteRequirements(Exception):
    pass


def test_designer_agent(state: dict, llm: LLM) -> dict:
    req = RequirementsSchema.model_validate(state["requirements"])
    # Code, not the LLM, decides whether we know enough to plan.
    needed = {
        "service": req.service, "expected_tps": req.expected_tps, "p95_ms": req.p95_ms,
        "endpoint": (req.endpoints[0] if req.endpoints else None) or (req.steps[0] if req.steps else None),
    }
    missing = [k for k, v in needed.items() if v is None]
    # Only fields the plan cannot exist without block it; other gaps (auth, p99...) the human sees in the plan.
    if missing:
        raise IncompleteRequirements(f"missing: {missing}")

    # Same limits the Execution Plane enforces, so a plan that passes here can be approved.
    # An unknown service has no limits yet: the policy rejects it at execution approval.
    t = TARGETS.get(req.service)
    # target_tps is scenario iterations per second; the policy limits requests per second.
    per_iteration = max(1, sum(1 for s in req.steps if not s.once)) if req.steps else 1
    max_tps = min(req.expected_tps, t.max_tps // per_iteration) if t else req.expected_tps
    max_duration = t.max_duration_seconds if t else 7200
    max_workers = t.max_workers if t else 100

    feedback = ""
    for _ in range(2):  # one retry, with the violations spelled out
        plan = llm.structured_output(
            PROMPT.format(requirements=req.model_dump_json(), max_tps=max_tps,
                          max_duration=max_duration, max_workers=max_workers, feedback=feedback),
            TestPlanSchema,
        )
        stages = plan.effective_stages()
        problems = []
        if max(s.target_tps for s in stages) > max_tps:
            problems.append(f"a stage exceeds {max_tps} TPS")
        if sum(s.duration_seconds for s in stages) > max_duration:
            problems.append(f"total duration exceeds {max_duration}s")
        if plan.workers > max_workers:
            problems.append(f"workers exceed {max_workers}")
        if not problems:
            break
        feedback = "Your previous plan was rejected: " + "; ".join(problems) + ". Fix it."
    else:
        raise ValueError("plan violates limits: " + "; ".join(problems))

    spec = TestRunSpec(
        run_id=state["run_id"],
        service=req.service,
        environment=Environment.STAGING,  # AI never picks the environment
        test_type=plan.test_type,
        target_id=req.service,
        stages=stages,
        model=plan.arrival_model,
        workers=plan.workers,
        **(
            {"steps": req.steps}
            if req.steps
            else {
                "method": req.endpoints[0].method.upper(),
                "path": req.endpoints[0].path,
                "request": RequestTemplate(query=req.query_params, body=req.request_body, headers=req.headers),
            }
        ),
        sla=SLA(p95_ms=req.p95_ms, p99_ms=req.p99_ms, error_rate=req.max_error_rate),
        # shortcut: the fixed template's hash stands in for a Git commit SHA until generated scripts exist.
        script_commit_sha=template_hash(),
    )
    return {"test_plan": spec.model_dump(mode="json")}


test_designer_agent.__test__ = False
