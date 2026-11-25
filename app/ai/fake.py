import os

from app.schemas.analysis import AnalysisSchema
from app.schemas.execution_spec import Step
from app.schemas.requirements import Endpoint, RequirementsSchema
from app.schemas.test_plan import TestPlanSchema

BEARER = {"Authorization": "Bearer {{var:token}}"}
# Login once per user (bodies of add_to_cart are filled from scripts/demo_openapi.json), then add to cart -> view cart -> pay (sandbox payments only).
SHOP_FLOW = [
    Step(name="login", method="POST", path="/auth/login", once=True, extract={"token": "access_token"},
         request={"body": {"email": "{{user.email}}", "password": "{{user.password}}"}}),
    Step(name="add_to_cart", method="POST", path="/cart/items", expect_status=[201], extract={"cart_id": "cart.id"},
         request={"headers": BEARER}),  # no body: the OpenAPI document supplies it
    Step(name="view_cart", method="GET", path="/cart/{{var:cart_id}}", request={"headers": BEARER}),
    Step(name="pay", method="POST", path="/payments", expect_status=[201],
         request={"headers": {**BEARER, "Idempotency-Key": "{{uuid}}"},
                  "body": {"cart_id": "{{var:cart_id}}", "card_token": "tok_test_visa"}}),
]


class FakeLLM:
    """Canned answers for local demos (tiny load so a laptop can run it). Ignores the prompt.

    FAKE_SCENARIO=1 returns the shop flow above instead of a single endpoint.
    """

    def structured_output(self, prompt, schema):
        scenario = os.getenv("FAKE_SCENARIO") == "1"
        if schema is RequirementsSchema:
            if scenario:
                return RequirementsSchema(service="orders-api", steps=SHOP_FLOW, expected_tps=1000,
                                          p95_ms=300, p99_ms=500, max_error_rate=0.01)
            return RequirementsSchema(
                service="orders-api", endpoints=[Endpoint(method="POST", path="/api/orders")],
                expected_tps=1000, p95_ms=300, p99_ms=500, max_error_rate=0.01,
                request_body={"customer_id": "cust-{{uuid}}", "quantity": "{{int:1-5}}"},
                query_params={"source": "loadtest"},
            )
        if schema is AnalysisSchema:
            return AnalysisSchema(summary="Canned demo summary.", next_experiments=["Repeat the run"])
        stages = [(10, 3), (20, 5)] if scenario else [(10, 5), (20, 10)]
        return TestPlanSchema(
            test_type="load",
            stages=[{"duration_seconds": d, "target_tps": t} for d, t in stages],
            workers=10,
            rationale="canned demo plan",
        )
