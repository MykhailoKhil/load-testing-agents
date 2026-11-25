import csv
import os
from dataclasses import dataclass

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


# shortcut: in-code allowlist, move to config/policies/ when a second service is added.
# Prod is absent on purpose: it needs a separate explicit policy.
TARGETS: dict[str, TargetPolicy] = {
    "orders-api": TargetPolicy(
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
    ),
}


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
