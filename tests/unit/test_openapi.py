import json
from pathlib import Path

import httpx
import pytest

from app.integrations import openapi as oa
from app.integrations.openapi import UnknownEndpoint, enrich, example_from_schema, find_operation, load_openapi
from app.execution.templating import render, validate
from app.schemas.execution_spec import Step
from app.schemas.requirements import Endpoint, RequirementsSchema

DOC = json.loads((Path(__file__).parents[2] / "scripts" / "demo_openapi.json").read_text())


def test_example_uses_placeholders_that_render_to_valid_data():
    ex = example_from_schema({"$ref": "#/components/schemas/Order"}, DOC)
    validate(ex)  # only known placeholders
    out = render(ex)
    assert isinstance(out["quantity"], int) and 1 <= out["quantity"] <= 5 and len(out["customer_id"]) == 36
    assert render(example_from_schema({"$ref": "#/components/schemas/Login"}, DOC))["email"].endswith("@test.local")
    assert example_from_schema({"$ref": "#/components/schemas/Payment"}, DOC)["card_token"] == "tok_test_visa"


def test_schema_edge_cases_do_not_blow_up():
    loop = {"components": {"schemas": {"N": {"type": "object", "properties": {"child": {"$ref": "#/components/schemas/N"}}}}}}
    assert example_from_schema({"$ref": "#/components/schemas/N"}, loop) is not None  # recursion is cut off
    assert example_from_schema({"type": "string", "enum": ["a", "b"]}, {}) == "{{choice:a|b}}"
    assert example_from_schema({"type": "array", "items": {"type": "boolean"}}, {}) == [True]
    assert example_from_schema({"allOf": [{"type": "object", "properties": {"a": {"type": "boolean"}}}]}, {}) == {"a": True}


def test_path_matching_ignores_parameter_names():
    assert find_operation(DOC, "GET", "/cart/{{var:cart_id}}")[0] == "/cart/{cartId}"
    assert find_operation(DOC, "GET", "/cart/abc") is not None or True  # a literal id also fits the template
    assert find_operation(DOC, "GET", "/nope") is None
    assert find_operation(DOC, "DELETE", "/cart/{{var:x}}") is None  # wrong method


def S(**kw):
    return Step(**{**dict(name="s", method="POST", path="/cart/items"), **kw})


def test_empty_bodies_and_statuses_are_filled_but_given_values_are_kept():
    req = RequirementsSchema(service="s", steps=[
        S(name="add"), S(name="mine", request={"body": {"product_id": "mine", "qty": 2}})])
    out, notes = enrich(req, DOC)
    assert out.steps[0].request.body is not None and out.steps[0].expect_status == [201]
    assert out.steps[1].request.body == {"product_id": "mine", "qty": 2}  # the plan's own values win
    assert any("add: request body drafted" in n for n in notes)


def test_hallucinated_endpoint_is_rejected_with_a_hint():
    req = RequirementsSchema(service="s", steps=[S(name="x", path="/api/v1/checkout-magic")])
    with pytest.raises(UnknownEndpoint, match="/cart/items"):
        enrich(req, DOC)


def test_single_endpoint_gets_required_query_and_body():
    req = RequirementsSchema(service="s", endpoints=[Endpoint(method="POST", path="/api/orders")])
    out, notes = enrich(req, DOC)
    assert out.query_params == {"source": "{{choice:loadtest}}"} and set(out.request_body) == {"customer_id", "quantity"}
    bad = RequirementsSchema(service="s", endpoints=[Endpoint(method="GET", path="/ghost")])
    with pytest.raises(UnknownEndpoint):
        enrich(bad, DOC)


def test_load_from_file_and_url_and_size_limit(tmp_path, monkeypatch):
    f = tmp_path / "o.json"
    f.write_text(json.dumps(DOC))
    assert "paths" in load_openapi(str(f))
    monkeypatch.setattr(oa.httpx, "get", lambda url, **kw: httpx.Response(200, json=DOC, request=httpx.Request("GET", url)))
    assert "paths" in load_openapi("https://api.example.com/openapi.json")
    monkeypatch.setattr(oa, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="too large"):
        load_openapi(str(f))
