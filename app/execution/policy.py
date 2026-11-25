import csv
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.monitoring.prometheus import _SAFE as _SAFE_LABEL

from app.schemas.execution_spec import Environment, TestRunSpec


@dataclass(frozen=True)
class TargetPolicy:
    base_url: str
    allowed_environments: frozenset[Environment]
    max_tps: int
    max_duration_seconds: int
    max_workers: int
    # Where Prometheus finds the target's pods (labels only, never PromQL).
    namespace: str = "default"
    pod_regex: str = ".*"
    # How the load test authenticates to this target. The secret itself lives in the env var
    # named by auth_env, never in the plan, the database, results or logs.
    auth_type: str = "none"  # none | bearer | header
    auth_env: str = ""
    auth_header: str = "Authorization"
    # Payment-like steps (pay, checkout, charge...) are refused unless the target is a sandbox/mock.
    sandbox: bool = False
    # CSV of TEST accounts (header row, e.g. email,password). Never real customers.
    users_file: str = ""
    # OpenAPI/Swagger JSON (URL or file path) used to check and complete plans for this target.
    openapi_url: str = ""


_TARGET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


class TargetConfig(BaseModel):
    """One entry of the targets file. Unknown keys are errors, so a typo cannot silently drop a safety setting."""

    model_config = ConfigDict(extra="forbid")

    base_url: str
    allowed_environments: list[Environment] = Field(default_factory=lambda: [Environment.DEV, Environment.STAGING])
    max_tps: int = Field(gt=0)
    max_duration_seconds: int = Field(gt=0)
    max_workers: int = Field(gt=0)
    namespace: str = "default"
    pod_regex: str = ".*"
    auth_type: Literal["none", "bearer", "header"] = "none"
    auth_env: str = ""
    auth_header: str = "Authorization"
    sandbox: bool = False
    users_file: str = ""
    openapi_url: str = ""

    @field_validator("base_url")
    @classmethod
    def _plain_http_url(cls, v):
        u = urlparse(v)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            raise ValueError("base_url must be http(s)://host[:port][/path] without credentials")
        return v.rstrip("/")

    @field_validator("allowed_environments")
    @classmethod
    def _no_prod(cls, v):
        if Environment.PROD in v:
            raise ValueError("prod targets are not supported yet (they need their own explicit approval policy)")
        return v

    @field_validator("namespace", "pod_regex")
    @classmethod
    def _safe_label(cls, v):
        if not _SAFE_LABEL.match(v):
            raise ValueError(f"unsafe value for a Prometheus label: {v!r}")
        return v

    @model_validator(mode="after")
    def _auth_needs_a_secret_name(self):
        if self.auth_type != "none" and not re.fullmatch(r"[A-Z_][A-Z0-9_]*", self.auth_env):
            raise ValueError("auth_env must be the NAME of an environment variable (UPPER_CASE), never the secret")
        return self


def _legacy_orders_api() -> dict[str, "TargetPolicy"]:
    """The original single built-in target, configured through TARGET_ORDERS_API_* variables."""
    return {"orders-api": TargetPolicy(
        os.getenv("TARGET_ORDERS_API_URL", "http://localhost:9000"),
        frozenset({Environment.DEV, Environment.STAGING}),
        int(os.getenv("TARGET_ORDERS_API_MAX_TPS", "5000")),
        int(os.getenv("TARGET_ORDERS_API_MAX_DURATION_SECONDS", "7200")),
        int(os.getenv("TARGET_ORDERS_API_MAX_WORKERS", "100")),
        namespace=os.getenv("TARGET_ORDERS_API_NAMESPACE", "staging"),
        pod_regex=os.getenv("TARGET_ORDERS_API_POD_REGEX", "orders-api-.*"),
        auth_type=os.getenv("TARGET_ORDERS_API_AUTH_TYPE", "none"),
        auth_env=os.getenv("TARGET_ORDERS_API_AUTH_ENV", ""),
        auth_header=os.getenv("TARGET_ORDERS_API_AUTH_HEADER", "Authorization"),
        sandbox=os.getenv("TARGET_ORDERS_API_SANDBOX") == "1",
        users_file=os.getenv("TARGET_ORDERS_API_USERS_FILE", ""),
        openapi_url=os.getenv("TARGET_ORDERS_API_OPENAPI_URL", ""),
    )}


def load_targets(path: str | None = None) -> dict[str, "TargetPolicy"]:
    """The allowlist of services a test may hit. From the JSON file named by TARGETS_FILE (restart to
    reload), else the built-in `orders-api` from TARGET_ORDERS_API_* variables. A bad file stops startup
    with a message naming the target and the problem: a half-loaded allowlist is worse than none."""
    if not path:
        return _legacy_orders_api()
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"TARGETS_FILE {path}: cannot read: {e}") from e
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"TARGETS_FILE {path}: expected a JSON object of target name -> settings")
    out = {}
    for name, cfg in raw.items():
        if not _TARGET_NAME.match(name):
            raise ValueError(f"TARGETS_FILE {path}: bad target name {name!r} (lower case letters, digits, '-')")
        try:
            c = TargetConfig.model_validate(cfg)
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'target'}: {err['msg']}" for err in e.errors())
            raise ValueError(f"TARGETS_FILE {path}: target '{name}': {problems}") from e
        out[name] = TargetPolicy(**{**c.model_dump(), "allowed_environments": frozenset(c.allowed_environments)})
    return out


TARGETS: dict[str, TargetPolicy] = load_targets(os.getenv("TARGETS_FILE"))


class PolicyError(Exception):
    pass


def resolve_auth(target: TargetPolicy) -> tuple[str, str] | None:
    """(header name, header value) for this target, or None. Raises PolicyError if the secret is not set."""
    if target.auth_type == "none":
        return None
    if target.auth_type not in ("bearer", "header") or not target.auth_env:
        raise PolicyError(f"bad auth config for target (type={target.auth_type!r})")
    secret = os.getenv(target.auth_env)
    if not secret:
        raise PolicyError(f"auth secret not set: environment variable {target.auth_env} is empty")
    return (target.auth_header, f"Bearer {secret}" if target.auth_type == "bearer" else secret)


def resolve_users(target: TargetPolicy, spec: TestRunSpec) -> tuple[str, int] | None:
    """(users file, row count) when the plan uses {{user.*}}; None when it does not. Raises PolicyError if unusable."""
    fields = spec.user_fields()
    if not fields:
        return None
    if not target.users_file:
        raise PolicyError(f"the plan uses test-user fields {sorted(fields)} but the target has no users file")
    try:
        with open(target.users_file, newline="") as f:
            reader = csv.DictReader(f)
            columns, rows = set(reader.fieldnames or []), sum(1 for _ in reader)
    except OSError as e:
        raise PolicyError(f"users file not readable: {e.strerror}")
    if fields - columns:
        raise PolicyError(f"users file lacks columns {sorted(fields - columns)}")
    if rows == 0:
        raise PolicyError("users file has no rows")
    return target.users_file, rows


@dataclass(frozen=True)
class Approval:
    approved_by: str
    spec_fingerprint: str


def validate_execution_policy(
    spec: TestRunSpec, approval: Approval | None, targets: dict[str, TargetPolicy] = TARGETS,
    current_script_sha: str | None = None,
) -> None:
    """Raise PolicyError unless the spec is allowed and the approval matches it exactly."""
    policy = targets.get(spec.target_id)
    if policy is None:
        raise PolicyError(f"target not allowlisted: {spec.target_id}")
    if spec.environment not in policy.allowed_environments:
        raise PolicyError(f"environment not allowed: {spec.environment.value}")
    # max_tps limits REQUESTS per second, so a scenario iteration counts once per request it sends.
    if max(s.target_tps for s in spec.stages) * spec.iteration_requests() > policy.max_tps:
        raise PolicyError("max_tps exceeded")
    if not policy.sandbox and any(st.is_payment for st in spec.effective_steps()):
        raise PolicyError("payment steps are only allowed on sandbox targets")
    if sum(s.duration_seconds for s in spec.stages) > policy.max_duration_seconds:
        raise PolicyError("max duration exceeded")
    if spec.workers > policy.max_workers:
        raise PolicyError("max workers exceeded")
    if current_script_sha is not None and spec.script_commit_sha != current_script_sha:
        raise PolicyError("script changed since the plan was made")
    if approval is None:
        raise PolicyError("execution approval required")
    if approval.spec_fingerprint != spec.fingerprint():
        raise PolicyError("spec changed after approval")
