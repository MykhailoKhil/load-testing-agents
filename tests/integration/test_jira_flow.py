import hashlib
import hmac
import json

import pytest

from tests.integration.test_api import H, c  # noqa: F401  (shared fixtures)
from app.api.routes.webhooks import get_llm
from app.main import app
from app.schemas.requirements import Endpoint, RequirementsSchema
from app.services.jira_format import flatten
from app.schemas.test_plan import TestPlanSchema


class FakeLLM:
    def __init__(self, req):
        self.req = req

    def structured_output(self, prompt, schema):
        if schema is RequirementsSchema:
            return self.req
        return TestPlanSchema(
            test_type="load",
            stages=[{"duration_seconds": 300, "target_tps": 100},
                    {"duration_seconds": 900, "target_tps": 1000}],
            workers=10,
        )


GOOD = RequirementsSchema(service="orders-api", endpoints=[Endpoint(method="POST", path="/api/orders")],
                          expected_tps=1000, p95_ms=300)


def hook(c, llm, labels=("performance-test",), key="PERF-1", secret="s"):
    app.dependency_overrides[get_llm] = lambda: llm
    body = json.dumps({"issue": {"key": key, "fields": {"labels": list(labels), "summary": "s", "description": "d"}}}).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return c.post("/api/v1/webhooks/jira", content=body, headers={"X-Hub-Signature": sig})


@pytest.fixture(autouse=True)
def _clean():
    yield
    app.dependency_overrides.clear()


def test_webhook_rejects_bad_signature(c):
    assert hook(c, FakeLLM(GOOD), secret="wrong").status_code == 401


def test_other_issues_are_ignored(c):
    assert hook(c, FakeLLM(GOOD), labels=("bug",)).json()["status"] == "ignored"


def test_jira_to_plan_then_approval(c):
    assert hook(c, FakeLLM(GOOD)).json() == {"status": "accepted", "run_id": "perf-PERF-1"}
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert run["status"] == "pending_plan_approval" and run["environment"] == "staging"
    assert hook(c, FakeLLM(GOOD)).json()["status"] == "duplicate"
    who = {"approved_by": "mike"}
    assert c.post("/api/v1/test-runs/perf-PERF-1/approve-plan", json=who, headers=H).status_code == 200


def test_missing_requirements_fail_instead_of_guessing(c):
    vague = RequirementsSchema(service="orders-api", missing_info=["expected TPS"])
    hook(c, FakeLLM(vague))
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert run["status"] == "failed" and "missing" in run["error"]
    assert c.post("/api/v1/test-runs/perf-PERF-1/approve-plan", json={"approved_by": "m"}, headers=H).status_code == 409


def test_plan_over_expected_tps_fails(c):
    low = GOOD.model_copy(update={"expected_tps": 500})
    hook(c, FakeLLM(low))
    assert c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()["status"] == "failed"


class SeqLLM(FakeLLM):
    """Returns the given plans in order; requirements are fixed."""

    def __init__(self, stages_list):
        super().__init__(GOOD)
        self.plans, self.prompts = list(stages_list), []

    def structured_output(self, prompt, schema):
        if schema is RequirementsSchema:
            return self.req
        self.prompts.append(prompt)
        return TestPlanSchema(test_type="load", stages=self.plans.pop(0), workers=10)


BIG = [{"duration_seconds": 100000, "target_tps": 100}]       # over the duration limit
OK = [{"duration_seconds": 600, "target_tps": 100}]


def test_plan_over_limits_is_retried_with_feedback(c):
    llm = SeqLLM([BIG, OK])
    hook(c, llm)
    assert c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()["status"] == "pending_plan_approval"
    assert "HARD LIMITS" in llm.prompts[0] and "total duration exceeds" in llm.prompts[1]


def test_plan_over_limits_twice_fails(c):
    hook(c, SeqLLM([BIG, BIG]))
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert run["status"] == "failed" and "violates limits" in run["error"]


def test_jira_gets_comments_for_plan_and_report_and_failures_are_harmless(c, monkeypatch):
    from app.services import test_run_service as svc

    comments = []
    monkeypatch.setattr(svc, "notify_jira", lambda key, text: comments.append((key, text)) or True)
    hook(c, FakeLLM(GOOD))
    assert comments[0][0] == "PERF-1" and "Test plan ready" in flatten(comments[0][1]) and "approve-plan" in flatten(comments[0][1])

    def boom(key, text):
        raise RuntimeError("jira down")

    monkeypatch.setattr(svc, "notify_jira", boom)
    hook(c, FakeLLM(GOOD), key="PERF-2")  # must not raise or fail the run
    assert c.get("/api/v1/test-runs/perf-PERF-2", headers=H).json()["status"] == "pending_plan_approval"


def test_designer_plan_passes_both_approvals_with_the_real_template_hash(c):
    hook(c, FakeLLM(GOOD))
    who = {"approved_by": "mike"}
    assert c.post("/api/v1/test-runs/perf-PERF-1/approve-plan", json=who, headers=H).status_code == 200
    r = c.post("/api/v1/test-runs/perf-PERF-1/approve-execution", json=who, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "execution_approved"


def test_request_data_from_the_issue_reaches_the_spec_and_bad_headers_fail_the_plan(c):
    rich = GOOD.model_copy(update={"request_body": {"cid": "{{uuid}}", "q": "{{int:1-5}}"},
                                   "query_params": {"source": "lt"}})
    hook(c, FakeLLM(rich))
    req = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()["spec"]["request"]
    assert req["body"] == {"cid": "{{uuid}}", "q": "{{int:1-5}}"} and req["query"] == {"source": "lt"}

    sneaky = GOOD.model_copy(update={"headers": {"Authorization": "Bearer stolen"}})
    hook(c, FakeLLM(sneaky), key="PERF-2")
    run = c.get("/api/v1/test-runs/perf-PERF-2", headers=H).json()
    assert run["status"] == "failed" and "not allowed" in run["error"]


def _flow(pay_path="/payments"):
    from app.schemas.execution_spec import Step

    return [
        Step(name="login", method="POST", path="/auth/login", once=True, extract={"token": "access_token"},
             request={"body": {"email": "{{user.email}}", "password": "{{user.password}}"}}),
        Step(name="pay", method="POST", path=pay_path,
             request={"headers": {"Authorization": "Bearer {{var:token}}"}, "body": {"amount": 1}}),
    ]


def test_scenario_from_the_issue_becomes_steps_and_payments_need_a_sandbox_target(c):
    hook(c, FakeLLM(GOOD.model_copy(update={"steps": _flow()})))
    spec = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()["spec"]
    assert [s["name"] for s in spec["steps"]] == ["login", "pay"] and spec["method"] is None
    who = {"approved_by": "mike"}
    c.post("/api/v1/test-runs/perf-PERF-1/approve-plan", json=who, headers=H)
    r = c.post("/api/v1/test-runs/perf-PERF-1/approve-execution", json=who, headers=H)
    assert r.status_code == 422 and "sandbox" in r.json()["detail"]  # orders-api is not a sandbox target


def test_scenario_plan_with_a_variable_used_before_it_is_set_fails_the_run(c):
    from app.schemas.execution_spec import Step

    bad = [Step(name="pay", method="POST", path="/p", request={"headers": {"Authorization": "Bearer {{var:token}}"}})]
    hook(c, FakeLLM(GOOD.model_copy(update={"steps": bad})))
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert run["status"] == "failed" and "before any earlier step" in run["error"]


def test_openapi_checks_the_plan_and_reports_what_it_filled(c, monkeypatch):
    from pathlib import Path

    from app.execution.policy import TargetPolicy
    from app.schemas.execution_spec import Step
    from app.services import test_run_service as svc
    from app.agents import openapi as agent

    doc = str(Path(__file__).parents[2] / "scripts" / "demo_openapi.json")
    t = agent.TARGETS["orders-api"]
    monkeypatch.setitem(agent.TARGETS, "orders-api", TargetPolicy(
        t.base_url, t.allowed_environments, t.max_tps, t.max_duration_seconds, t.max_workers, openapi_url=doc))
    comments = []
    monkeypatch.setattr(svc, "notify_jira", lambda key, text: comments.append(flatten(text)) or True)

    ok = [Step(name="add", method="POST", path="/cart/items")]  # no body: the document supplies it
    hook(c, FakeLLM(GOOD.model_copy(update={"steps": ok})))
    spec = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()["spec"]
    assert spec["steps"][0]["request"]["body"] and spec["steps"][0]["expect_status"] == [201]
    assert "OpenAPI" in comments[0] or "request body drafted" in comments[0]

    ghost = [Step(name="x", method="GET", path="/does/not/exist")]
    hook(c, FakeLLM(GOOD.model_copy(update={"steps": ghost})), key="PERF-2")
    run = c.get("/api/v1/test-runs/perf-PERF-2", headers=H).json()
    assert run["status"] == "failed" and "not in the API's OpenAPI document" in run["error"]


def test_confluence_text_reaches_the_prompt_and_the_jira_note(c, monkeypatch):
    from app.services import test_run_service as svc

    seen, comments = [], []

    class Spy(FakeLLM):
        def structured_output(self, prompt, schema):
            seen.append(prompt)
            return super().structured_output(prompt, schema)

    monkeypatch.setattr(svc, "confluence_context", lambda text: ("## Perf plan\np95 below 300 ms", ["read Confluence page 'Perf plan'"]))
    monkeypatch.setattr(svc, "notify_jira", lambda key, text: comments.append(flatten(text)) or True)
    hook(c, Spy(GOOD))
    assert "p95 below 300 ms" in seen[0] and "Confluence page 'Perf plan'" in comments[0]


def test_a_sine_profile_becomes_stages_and_must_respect_the_limits(c):
    from app.schemas.test_plan import LoadProfile

    class Sine(FakeLLM):
        def __init__(self, peak):
            super().__init__(GOOD)
            self.peak = peak

        def structured_output(self, prompt, schema):
            if schema is RequirementsSchema:
                return self.req
            return TestPlanSchema(test_type="load", workers=2, profile=LoadProfile(
                kind="sine", base_tps=10, peak_tps=self.peak, duration_seconds=60, period_seconds=30))

    hook(c, Sine(500))
    spec = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()["spec"]
    assert len(spec["stages"]) == 12 and max(s["target_tps"] for s in spec["stages"]) == 500
    hook(c, Sine(900), key="PERF-2")  # above the expected 1000? no: 900 is allowed; use the TPS cap instead
    assert c.get("/api/v1/test-runs/perf-PERF-2", headers=H).json()["status"] == "pending_plan_approval"
    hook(c, Sine(5000), key="PERF-3")  # above the requirements' expected TPS (1000): rejected after one retry
    run = c.get("/api/v1/test-runs/perf-PERF-3", headers=H).json()
    assert run["status"] == "failed" and "violates limits" in run["error"]


def test_the_plan_review_is_stored_shown_on_the_run_and_posted_to_jira(c, monkeypatch):
    from app.services import test_run_service as svc

    comments = []
    monkeypatch.setattr(svc, "notify_jira", lambda key, text: comments.append(flatten(text)) or True)
    hook(c, FakeLLM(GOOD))  # the fake plan jumps to 100 tps with no warm-up
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert isinstance(run["review"], list) and all({"severity", "check", "message"} <= set(r) for r in run["review"])
    assert "Review:" in comments[0]


class FakeJira:
    text = {"summary": "new", "description": "edited text"}
    fail = False

    def __init__(self, *a, **kw):
        pass

    def get_issue(self, key):
        import httpx
        if FakeJira.fail:
            raise httpx.ConnectError("down")
        return {"key": key, "fields": FakeJira.text}


@pytest.fixture
def jira_on(monkeypatch):
    from app.api.routes import test_runs
    from app.config import settings
    FakeJira.fail = False
    monkeypatch.setattr(test_runs, "JiraClient", FakeJira)
    for k, v in (("JIRA_BASE_URL", "https://j"), ("JIRA_EMAIL", "e"), ("JIRA_API_TOKEN", "t")):
        monkeypatch.setattr(settings, k, v)


def test_replan_resets_approvals_and_plans_again(c, jira_on):
    hook(c, FakeLLM(GOOD))
    who = {"approved_by": "mike"}
    assert c.post("/api/v1/test-runs/perf-PERF-1/approve-plan", headers=H, json=who).status_code == 200
    r = c.post("/api/v1/test-runs/perf-PERF-1/replan", headers=H, json={"approved_by": "ann"})
    assert r.status_code == 202
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert run["status"] == "pending_plan_approval" and run["spec"]  # planned again, from the new text
    assert c.post("/api/v1/test-runs/perf-PERF-1/approve-execution", headers=H, json={"approved_by": "bob"}).status_code == 409
    actions = [a["action"] for a in c.get("/api/v1/test-runs/perf-PERF-1/audit", headers=H).json()]
    assert "replan" in actions


def test_replan_refused_for_finished_or_unreadable(c, jira_on):
    hook(c, FakeLLM(GOOD))
    FakeJira.fail = True
    assert c.post("/api/v1/test-runs/perf-PERF-1/replan", headers=H, json={"approved_by": "ann"}).status_code == 502
    assert c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()["status"] == "pending_plan_approval"  # untouched
    FakeJira.fail = False
    c.post("/api/v1/test-runs/perf-PERF-1/cancel", headers=H, json={"approved_by": "mike"})
    assert c.post("/api/v1/test-runs/perf-PERF-1/replan", headers=H, json={"approved_by": "ann"}).status_code == 409
    assert c.post("/api/v1/test-runs/nope/replan", headers=H, json={"approved_by": "ann"}).status_code == 404
