import hashlib
from enum import Enum
from typing import Literal

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.execution.profiles import MAX_STAGES
from app.execution.templating import used_user_fields, used_vars
from app.execution.templating import validate as validate_placeholders


class TestType(str, Enum):
    SMOKE = "smoke"
    LOAD = "load"
    STRESS = "stress"
    SPIKE = "spike"


class Environment(str, Enum):
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"


class WorkloadStage(BaseModel):
    duration_seconds: int = Field(gt=0)
    target_tps: int = Field(gt=0)
    ramp: bool = False  # move linearly from the previous stage's TPS to this one over the duration


class SLA(BaseModel):
    """Taken from the requirements only. Unstated limits stay None, never invented."""

    p95_ms: int = Field(gt=0)
    p99_ms: int | None = Field(default=None, gt=0)
    error_rate: float | None = Field(default=None, ge=0, le=1)


FORBIDDEN_HEADERS = {"authorization", "cookie", "host", "content-length", "proxy-authorization", "x-api-key"}
MAX_REQUEST_BYTES = 10_000
# A credential header is allowed only when its whole value comes from a login step: "Bearer {{var:token}}".
_FROM_VAR = re.compile(r"^(Bearer )?\{\{var:[a-z_][a-z0-9_]{0,30}\}\}$")
_RUN_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"  # becomes a directory name: no slashes, no leading dot


def _safe_path(v: str) -> str:
    """A plan reaches only the target's own tree: no '..' or '.' segments, no encoded dots, no '//'."""
    if any(seg in ("..", ".") for seg in v.split("/")) or re.search(r"%2e|%2f|%5c", v, re.IGNORECASE) or "//" in v:
        raise ValueError("path must not contain '..', '.', encoded dots or slashes, or '//'")
    return v


_PAYMENT_PATH = re.compile(r"pay|checkout|charge|billing|refund", re.IGNORECASE)
_NAME = r"^[a-z_][a-z0-9_]{0,30}$"


class RequestTemplate(BaseModel):
    """Query/body/headers sent with every request. Static credentials are NOT allowed here: they come from the target registry."""

    query: dict[str, str] = Field(default_factory=dict, max_length=20)
    body: dict[str, Any] | None = None
    headers: dict[str, str] = Field(default_factory=dict, max_length=10)

    @field_validator("headers")
    @classmethod
    def _no_literal_credentials(cls, v):
        bad = [k for k, val in v.items() if k.lower() in FORBIDDEN_HEADERS and not _FROM_VAR.match(val)]
        if bad:
            raise ValueError(f"headers not allowed in a plan (credentials must come from a login step): {bad}")
        return v

    @field_validator("body", "query", "headers")
    @classmethod
    def _placeholders_and_size(cls, v):
        if v is not None:
            validate_placeholders(v)
            if len(str(v)) > MAX_REQUEST_BYTES:
                raise ValueError("request data too large")
        return v


class Step(BaseModel):
    """One request of a scenario."""

    name: str = Field(min_length=1, max_length=80)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(pattern=r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/{}|-]*$")
    request: RequestTemplate = Field(default_factory=RequestTemplate)
    # variable name -> dotted path in the JSON response, e.g. {"token": "access_token"}
    extract: dict[str, str] = Field(default_factory=dict, max_length=10)
    expect_status: list[int] = Field(default_factory=list, max_length=10)  # empty = any status below 400
    once: bool = False  # run once per virtual user (login), not on every iteration
    payment: bool = False  # also inferred from the path; only allowed on sandbox targets

    @field_validator("path")
    @classmethod
    def _path_placeholders(cls, v):
        validate_placeholders(v)  # e.g. /cart/{{var:cart_id}}
        return _safe_path(v)

    @field_validator("extract")
    @classmethod
    def _extract_names(cls, v):
        for name in v:
            if not re.match(_NAME, name):
                raise ValueError(f"bad variable name: {name!r}")
        return v

    @property
    def is_payment(self) -> bool:
        return self.payment or bool(_PAYMENT_PATH.search(self.path))


class TestRunSpec(BaseModel):
    """What the AI proposes. The Execution Plane validates it; it never trusts it.

    Either one endpoint (method + path + request) or a scenario (`steps`), not both.
    """

    run_id: str = Field(pattern=_RUN_ID)
    service: str
    environment: Environment
    test_type: TestType
    target_id: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] | None = None
    path: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/{}|-]*$")  # no scheme/host: URL comes from the target registry
    request: RequestTemplate = Field(default_factory=RequestTemplate)
    steps: list[Step] = Field(default_factory=list, max_length=20)
    # closed: a fixed number of virtual users, each waiting for its own responses (load follows response time).
    # open: new iterations start on a schedule at the planned rate, whatever the target is doing.
    model: Literal["closed", "open"] = "closed"
    stages: list[WorkloadStage] = Field(min_length=1, max_length=MAX_STAGES)
    workers: int = Field(gt=0)
    sla: SLA
    script_commit_sha: str

    @field_validator("path")
    @classmethod
    def _single_path_is_safe(cls, v):
        return None if v is None else _safe_path(v)

    @model_validator(mode="after")
    def _one_endpoint_or_steps(self):
        single = self.method is not None or self.path is not None
        if single and self.steps:
            raise ValueError("give either method/path or steps, not both")
        if not single and not self.steps:
            raise ValueError("a test needs method/path or at least one step")
        if single and (self.method is None or self.path is None):
            raise ValueError("method and path go together")
        seen: set[str] = set()
        for step in self.steps:
            missing = used_vars([step.path, step.request.model_dump()]) - seen
            if missing:
                raise ValueError(f"step '{step.name}' uses {sorted(missing)} before any earlier step sets it")
            seen |= set(step.extract)
        return self

    def effective_steps(self) -> list[Step]:
        if self.steps:
            return self.steps
        return [Step(name=f"{self.method} {self.path}", method=self.method, path=self.path, request=self.request)]

    def iteration_requests(self) -> int:
        """Requests one scenario iteration sends (once-per-user steps like login excluded)."""
        return max(1, sum(1 for s in self.effective_steps() if not s.once))

    def user_fields(self) -> set[str]:
        return used_user_fields([[s.path, s.request.model_dump()] for s in self.effective_steps()])

    def fingerprint(self) -> str:
        """Hash of everything an approval must be bound to."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()
