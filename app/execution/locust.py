import csv
import hashlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import psutil

from app.execution.policy import TARGETS, resolve_auth, resolve_users
from app.schemas.execution_spec import TestRunSpec

TEMPLATE = Path(__file__).resolve().parent / "locust_template.py"  # inside the app package, so the Docker image has it
ROOT = Path(__file__).resolve().parents[2]


def _sample_cpu(pid: int, out: list[float]) -> None:
    """Once a second, the CPU use of the Locust process, until it exits. Never raises."""
    try:
        p = psutil.Process(pid)
        while p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
            out.append(p.cpu_percent(interval=1.0))
    except psutil.Error:
        pass  # the process ended between two samples


def template_hash() -> str:
    """Hash of the code that sends the load (template + placeholder rendering). Approvals bind to it."""
    h = hashlib.sha256()
    for f in (TEMPLATE, TEMPLATE.parent / "templating.py", TEMPLATE.parent / "profiles.py"):
        h.update(f.read_bytes())
    return h.hexdigest()


def parse_stats(stats_csv: Path) -> dict:
    with stats_csv.open() as f:
        row = next(r for r in csv.DictReader(f) if r["Name"] == "Aggregated")
    total, failed = int(row["Request Count"]), int(row["Failure Count"])
    return {
        "requests": total,
        "failures": failed,
        "error_rate": failed / total if total else 1.0,
        "rps": float(row["Requests/s"]),
        "p95_ms": float(row["95%"]),
        "p99_ms": float(row["99%"]),
    }


DEFAULT_MAX_ERROR_RATE = 0.01


def parse_step_stats(stats_csv: Path) -> dict:
    """Per-step numbers (login, add to cart, payment...) so the slow step is visible."""
    out = {}
    with stats_csv.open() as f:
        for r in csv.DictReader(f):
            if r["Name"] != "Aggregated":
                out[r["Name"]] = {"requests": int(r["Request Count"]), "failures": int(r["Failure Count"]),
                                  "avg_ms": float(r["Average Response Time"]),
                                  "p95_ms": float(r["95%"]), "p99_ms": float(r["99%"])}
    return out


def check_sla(spec: TestRunSpec, result: dict) -> dict:
    """Plain Python, not the LLM, decides pass/fail."""
    checks = {"p95": result["p95_ms"] <= spec.sla.p95_ms}
    if spec.sla.p99_ms is not None:
        checks["p99"] = result["p99_ms"] <= spec.sla.p99_ms
    # An unstated error budget never means "any failures are fine": fall back to a default cap.
    limit = spec.sla.error_rate if spec.sla.error_rate is not None else DEFAULT_MAX_ERROR_RATE
    checks["error_rate"] = result["error_rate"] <= limit
    return {"passed": all(checks.values()), "checks": checks}


# shortcut: in-process registry, so cancel only reaches runs started by this server process.
# Kubernetes Jobs make stop a delete-job call instead.
PROCS: dict[str, subprocess.Popen] = {}


def stop(run_id: str) -> bool:
    """Terminate a running test. True if a live process was signalled."""
    proc = PROCS.get(run_id)
    if proc is not None and proc.poll() is None:
        proc.terminate()
        return True
    return False


def run_locust(spec: TestRunSpec, base_url: str, out_dir: Path) -> dict:
    """Run the approved spec against base_url (from the server-side target registry, never the spec)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    duration = sum(s.duration_seconds for s in spec.stages)
    prefix = out_dir / "locust"
    # Fixed argv, no shell, only the spec JSON passes through env.
    cmd = [sys.executable, "-m", "locust", "-f", str(TEMPLATE), "--headless", "--host", base_url,
           "--csv", str(prefix), "--html", str(out_dir / "report.html"), "--only-summary"]
    # shortcut: local subprocess; Kubernetes Job + Locust master/workers replaces this.
    # The template always sees a list of steps, even for a single endpoint.
    payload = {**spec.model_dump(mode="json"), "steps": [s.model_dump(mode="json") for s in spec.effective_steps()]}
    env = {**os.environ, "SPEC_JSON": json.dumps(payload), "PYTHONPATH": str(ROOT)}
    target = TARGETS.get(spec.target_id)
    users = resolve_users(target, spec) if target else None
    if users:
        env["USERS_FILE"] = users[0]
    auth = resolve_auth(target) if target else None
    if auth:  # only the subprocess environment ever sees the secret
        env["AUTH_HEADER_NAME"], env["AUTH_HEADER_VALUE"] = auth
    proc = subprocess.Popen(cmd, env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    PROCS[spec.run_id] = proc
    cpu: list[float] = []
    sampler = threading.Thread(target=_sample_cpu, args=(proc.pid, cpu), daemon=True)
    sampler.start()
    try:
        stdout, stderr = proc.communicate(timeout=duration + 60)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    finally:
        PROCS.pop(spec.run_id, None)
        sampler.join(timeout=3)
    (out_dir / "locust.log").write_text(stdout + stderr)
    stats = Path(f"{prefix}_stats.csv")
    if not stats.exists():
        raise RuntimeError(f"locust produced no stats (exit {proc.returncode}): {stderr[-300:]}")
    result = parse_stats(stats)
    result["steps"] = parse_step_stats(stats)
    if cpu:  # percent of ONE core: Locust here is a single process, so ~100 means the generator itself is the limit
        result["generator"] = {"cpu_avg": round(sum(cpu) / len(cpu), 1), "cpu_max": round(max(cpu), 1), "samples": len(cpu)}
    if users:
        result["user_pool"] = {"rows": users[1], "peak_virtual_users": max(s.target_tps for s in spec.stages)}
    result["sla"] = check_sla(spec, result)
    return result
