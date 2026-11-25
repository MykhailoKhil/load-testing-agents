import pytest

from app.execution.policy import Approval, PolicyError, validate_execution_policy
from app.schemas.execution_spec import TestRunSpec


def make(**over):
    base = dict(
        run_id="r1",
        service="orders-api",
        environment="staging",
        test_type="load",
        target_id="orders-api",
        method="POST",
        path="/api/orders",
        stages=[{"duration_seconds": 600, "target_tps": 1000}],
        workers=10,
        sla={"p95_ms": 300, "p99_ms": 500, "error_rate": 0.01},
        script_commit_sha="abc123",
    )
    return TestRunSpec(**{**base, **over})


def approved(spec):
    return Approval("mike", spec.fingerprint())


def test_valid_approved_spec_passes():
    s = make()
    validate_execution_policy(s, approved(s))


@pytest.mark.parametrize(
    "over, msg",
    [
        ({"target_id": "unknown"}, "allowlisted"),
        ({"environment": "prod"}, "environment"),
        ({"stages": [{"duration_seconds": 60, "target_tps": 5001}]}, "max_tps"),
        ({"stages": [{"duration_seconds": 7201, "target_tps": 10}]}, "duration"),
        ({"workers": 101}, "workers"),
    ],
)
def test_limits_rejected(over, msg):
    s = make(**over)
    with pytest.raises(PolicyError, match=msg):
        validate_execution_policy(s, approved(s))


def test_missing_approval_rejected():
    with pytest.raises(PolicyError, match="approval required"):
        validate_execution_policy(make(), None)


def test_change_after_approval_invalidates_it():
    s = make()
    ap = approved(s)
    changed = make(script_commit_sha="evil")
    with pytest.raises(PolicyError, match="changed after approval"):
        validate_execution_policy(changed, ap)
