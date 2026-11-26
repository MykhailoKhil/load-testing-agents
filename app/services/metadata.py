"""What is needed to repeat a run exactly. Written next to the artifacts as metadata.json. No secrets."""
import importlib.metadata
import os
import platform
import subprocess
from datetime import datetime, timezone

from app.config import settings
from app.execution.locust import ROOT, processes_needed, template_hash
from app.execution.policy import TARGETS
from app.schemas.execution_spec import TestRunSpec


def platform_version() -> str:
    """Git commit of this platform: GIT_SHA (set at image build), else asked of git, else 'unknown'."""
    if os.getenv("GIT_SHA"):
        return os.environ["GIT_SHA"]
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def build_metadata(run_id: str, spec: TestRunSpec, status: str, started_at: datetime | None, approved_by: str | None,
                   plan_approved_by: str | None, result: dict | None) -> dict:
    target = TARGETS.get(spec.target_id)
    wanted, used = processes_needed(spec)
    return {
        "run_id": run_id,
        "status": status,
        "spec": spec.model_dump(mode="json"),
        "spec_fingerprint": spec.fingerprint(),
        "script_hash": template_hash(),
        "platform_git_sha": platform_version(),
        "versions": {"python": platform.python_version(), "locust": importlib.metadata.version("locust")},
        "target": None if target is None else {  # what the run was allowed to do; the secret's value is never recorded
            "base_url": target.base_url, "max_tps": target.max_tps, "max_duration_seconds": target.max_duration_seconds,
            "auth_type": target.auth_type, "sandbox": target.sandbox, "openapi": bool(target.openapi_url)},
        "processes": {"wanted": wanted, "used": used},
        "execution": {"backend": settings.EXECUTION_BACKEND,
                      **({"namespace": settings.K8S_NAMESPACE, "image": settings.K8S_IMAGE} if settings.EXECUTION_BACKEND == "kubernetes" else {})},
        "plan_approved_by": plan_approved_by,
        "execution_approved_by": approved_by,
        "started_at": started_at.isoformat() if started_at else None,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "result_summary": None if not result else {k: result.get(k) for k in ("requests", "failures", "rps", "p95_ms", "p99_ms")},
    }
