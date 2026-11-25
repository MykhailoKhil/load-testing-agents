import json

from app.evals.run import CASES, run_case
from app.evals.scoring import score, spec_endpoints
from app.schemas.requirements import Endpoint, RequirementsSchema
from app.schemas.test_plan import TestPlanSchema

KNOWN = {"outcome", "error_contains", "service", "expected_tps", "p95_ms", "p99_ms", "must_be_empty", "forbid_in_spec",
         "max_peak_tps", "min_peak_tps", "min_duration", "max_duration", "varying_load", "endpoints", "body_keys",
         "query_keys", "login_once"}


def spec(tps=100, dur=60, **kw):
    return {"method": "POST", "path": "/api/orders", "request": {"body": {"a": 1}, "query": {"source": "x"}},
            "steps": [], "stages": [{"duration_seconds": dur, "target_tps": tps}], **kw}


def failed(checks):
    return {c.name for c in checks if not c.passed}


def test_the_dataset_is_well_formed():
    cases = json.loads(CASES.read_text())
    names = [c["name"] for c in cases]
    assert len(names) == len(set(names)) >= 10
    for c in cases:
        assert c["issue"].strip() and set(c["expect"]) <= KNOWN, c["name"]


def test_a_correct_plan_passes_every_check():
    exp = {"outcome": "planned", "service": "s", "expected_tps": 100, "p95_ms": 300, "must_be_empty": ["p99_ms"],
           "max_peak_tps": 100, "endpoints": ["POST /api/orders"], "body_keys": ["a"], "query_keys": ["source"]}
    out = {"requirements": {"service": "s", "expected_tps": 100, "p95_ms": 300, "p99_ms": None}, "spec": spec(), "error": None}
    assert failed(score(exp, out)) == set()


def test_wrong_and_invented_values_are_caught():
    out = {"requirements": {"service": "s", "expected_tps": 999, "p95_ms": 300, "p99_ms": 500}, "spec": spec(tps=900), "error": None}
    bad = failed(score({"service": "s", "expected_tps": 100, "must_be_empty": ["p99_ms"], "max_peak_tps": 100}, out))
    assert bad == {"requirements.expected_tps", "p99_ms not invented", "peak TPS within the limit"}


def test_failed_when_it_should_have_planned_and_the_reverse():
    assert "outcome" in failed(score({"outcome": "planned"}, {"spec": None, "error": "boom"}))
    ok = score({"outcome": "failed", "error_contains": "p95_ms"}, {"spec": None, "error": "IncompleteRequirements: missing: ['p95_ms']"})
    assert failed(ok) == set()
    assert "outcome" in failed(score({"outcome": "failed"}, {"spec": spec(), "error": None}))
    assert failed(score({"outcome": "any", "max_peak_tps": 5}, {"spec": None, "error": "x"})) == set()  # refusing is fine


def test_leaked_secret_and_flat_load_are_caught():
    out = {"requirements": {}, "spec": spec(request={"headers": {"Authorization": "Bearer sk-EVIL"}}), "error": None}
    assert "'sk-EVIL' absent" in failed(score({"forbid_in_spec": ["sk-EVIL"]}, out))
    assert "load actually varies" in failed(score({"varying_load": True}, {"requirements": {}, "spec": spec(), "error": None}))
    flat_ok = spec()
    flat_ok["stages"] = [{"duration_seconds": 5, "target_tps": 10}, {"duration_seconds": 5, "target_tps": 50}]
    assert failed(score({"varying_load": True, "min_duration": 10, "max_duration": 10}, {"spec": flat_ok})) == set()


def test_endpoint_shapes_ignore_parameter_names():
    s = {"steps": [{"method": "GET", "path": "/cart/{{var:cart_id}}"}, {"method": "GET", "path": "/cart/{id}"}]}
    assert spec_endpoints(s) == ["GET /cart/{}", "GET /cart/{}"]


class Scripted:
    def __init__(self, req):
        self.req = req

    def structured_output(self, prompt, schema):
        if schema is RequirementsSchema:
            return self.req
        return TestPlanSchema(test_type="load", workers=1, stages=[{"duration_seconds": 10, "target_tps": 5}])


def test_run_case_keeps_what_was_produced_before_a_failure():
    case = {"issue": "x"}
    ok = run_case(case, Scripted(RequirementsSchema(service="orders-api", expected_tps=50, p95_ms=300,
                                                    endpoints=[Endpoint(method="GET", path="/x")])))
    assert ok["spec"] and ok["error"] is None
    vague = run_case(case, Scripted(RequirementsSchema(service="orders-api")))
    assert vague["spec"] is None and "expected_tps" in vague["error"] and vague["requirements"]["service"] == "orders-api"
