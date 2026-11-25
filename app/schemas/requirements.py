from pydantic import BaseModel, Field

from app.schemas.execution_spec import Step


class Endpoint(BaseModel):
    method: str
    path: str


class RequirementsSchema(BaseModel):
    service: str | None = None
    endpoints: list[Endpoint] = Field(default_factory=list)
    expected_tps: int | None = Field(default=None, gt=0)
    p95_ms: int | None = Field(default=None, gt=0)
    p99_ms: int | None = Field(default=None, gt=0)
    max_error_rate: float | None = Field(default=None, ge=0, le=1)
    # Multi-request flow (login -> add to cart -> pay). Empty means a single endpoint test.
    steps: list[Step] = Field(default_factory=list)
    request_body: dict | None = None  # JSON example from the issue; may use {{uuid}}, {{seq}}, {{int:1-9}}, {{choice:a|b}}
    query_params: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)  # never credentials: auth is configured per target
    # The load shape and duration exactly as the issue words them (ramp, sine, burst, "for 3 minutes").
    workload_notes: str | None = None
    authentication: str | None = None
    test_data: str | None = None
    # Anything the Jira text did not say. Never guessed.
    missing_info: list[str] = Field(default_factory=list)
