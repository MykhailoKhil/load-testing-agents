import csv
import hashlib
import json
import math
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import psutil

from app.analysis.timeline import parse_history
from app.analysis.timeline import summarize as summarize_timeline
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
PROCS: dict[str, list[subprocess.Popen]] = {}
USERS_PER_PROCESS = 500  # rough size of what one Locust process (one core) drives comfortably


def stop(run_id: str) -> bool:
    """Terminate a running test (master and workers). True if a live process was signalled."""
    live = [p for p in PROCS.get(run_id, []) if p.poll() is None]
    for p in live:
        p.terminate()
    return bool(live)


def processes_needed(spec: TestRunSpec) -> tuple[int, int]:
    """(wanted, used): Locust processes the peak load needs, and what this machine/plan allows."""
    peak = max(s.target_tps for s in spec.stages)  # one virtual user is about one TPS
    wanted = max(1, math.ceil(peak / USERS_PER_PROCESS))
    # AIPTS_MAX_PROCESSES: in a container os.cpu_count() is the HOST's core count, not the pod's CPU limit
    cores = int(os.getenv("AIPTS_MAX_PROCESSES") or os.cpu_count() or 1)
    return wanted, max(1, min(wanted, spec.workers, cores))


# What the Locust child gets from our environment. Not the API keys, database URL or tokens of this server:
# the child only needs to run Python; the target's own secret is added below, on purpose and alone.
_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ", "PYTHONHASHSEED", "SSL_CERT_FILE", "SSL_CERT_DIR",
                  "REQUESTS_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")


def _child_env() -> dict:
    return {k: v for k, v in os.environ.items() if k in _ENV_ALLOWLIST}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_FROM_TARGET = object()  # "look it up in the target registry" (the default); None means "none"


def run_locust(spec: TestRunSpec, base_url: str, out_dir: Path, *, auth=_FROM_TARGET, users=_FROM_TARGET) -> dict:
    """Run the approved spec against base_url (from the server-side target registry, never the spec).

    One process for small loads; for bigger ones a Locust master plus worker processes on this machine
    (one per core at most), so a laptop can drive more than a single core allows.

    `auth` ((header, value) or None) and `users` ((csv path, rows) or None) are looked up in the target registry unless given:
    the Kubernetes Job passes them in, because the pod has no registry.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    duration = sum(s.duration_seconds for s in spec.stages)
    prefix = out_dir / "locust"
    wanted, n = processes_needed(spec)
    base = [sys.executable, "-m", "locust", "-f", str(TEMPLATE)]
    common = ["--host", base_url, "--csv", str(prefix), "--html", str(out_dir / "report.html"), "--only-summary"]
    port = _free_port() if n > 1 else 0
    # Fixed argv, no shell, only the spec JSON passes through env.
    master_cmd = base + ["--headless", *common] if n == 1 else base + [
        "--master", "--headless", "--expect-workers", str(n), "--master-bind-host", "127.0.0.1",
        "--master-bind-port", str(port), *common]
    worker_cmd = base + ["--worker", "--master-host", "127.0.0.1", "--master-port", str(port)]
    # shortcut: local subprocesses; Kubernetes Job + Locust master/workers replaces this.
    # The template always sees a list of steps, even for a single endpoint.
    payload = {**spec.model_dump(mode="json"), "steps": [s.model_dump(mode="json") for s in spec.effective_steps()]}
    env = {**_child_env(), "SPEC_JSON": json.dumps(payload), "PYTHONPATH": str(ROOT), "WORKER_COUNT": str(n),
           "OUT_DIR": str(out_dir)}
    for old in out_dir.glob("open_model-*.json"):  # counters of an earlier run in the same directory
        old.unlink()
    target = TARGETS.get(spec.target_id)
    if users is _FROM_TARGET:
        users = resolve_users(target, spec) if target else None
    if users:
        env["USERS_FILE"] = users[0]
    if auth is _FROM_TARGET:
        auth = resolve_auth(target) if target else None
    if auth:  # only the subprocess environment ever sees the secret
        env["AUTH_HEADER_NAME"], env["AUTH_HEADER_VALUE"] = auth
    master = subprocess.Popen(master_cmd, env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    procs = [master]
    log_files = []
    if n > 1:  # --expect-workers n means n worker processes, the master only coordinates
        for i in range(n):
            f = open(out_dir / f"worker-{i}.log", "wb")
            log_files.append(f)
            procs.append(subprocess.Popen(worker_cmd, env=env, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT))
    PROCS[spec.run_id] = procs
    cpus: list[list[float]] = [[] for _ in procs]
    samplers = [threading.Thread(target=_sample_cpu, args=(p.pid, c), daemon=True) for p, c in zip(procs, cpus)]
    for t in samplers:
        t.start()
    try:
        stdout, stderr = master.communicate(timeout=duration + 60 + (30 if n > 1 else 0))
    except subprocess.TimeoutExpired:
        master.kill()
        master.communicate()
        raise
    finally:
        for p in procs[1:]:  # workers quit by themselves when the master finishes; make sure
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        PROCS.pop(spec.run_id, None)
        for t in samplers:
            t.join(timeout=3)
        for f in log_files:
            f.close()
    (out_dir / "locust.log").write_text(stdout + stderr)
    stats = Path(f"{prefix}_stats.csv")
    if not stats.exists():
        raise RuntimeError(f"locust produced no stats (exit {master.returncode}): {stderr[-300:]}")
    result = parse_stats(stats)
    result["steps"] = parse_step_stats(stats)
    history = Path(f"{prefix}_stats_history.csv")
    if history.exists():
        cap = spec.sla.error_rate if spec.sla.error_rate is not None else DEFAULT_MAX_ERROR_RATE
        result["timeline"] = summarize_timeline(parse_history(history), spec.sla.p95_ms, cap)
    busy = [c for c in cpus if c]
    if busy:  # percent of ONE core, per process: the worst process decides whether the generator is the limit
        result["generator"] = {"cpu_avg": round(max(sum(c) / len(c) for c in busy), 1),
                               "cpu_max": round(max(max(c) for c in busy), 1),
                               "samples": max(len(c) for c in busy), "processes": n, "processes_wanted": wanted}
    counters = [json.loads(f.read_text()) for f in out_dir.glob("open_model-*.json")]
    if spec.model == "open" and counters:  # summed over the generator processes
        total = {k: sum(c[k] for c in counters) for k in ("scheduled", "dropped", "resynced", "max_in_flight")}
        result["open_model"] = {**total, "planned": round(sum(s.duration_seconds * s.target_tps / (2 if s.ramp else 1)
                                                               for s in spec.stages))}
    if users:
        result["user_pool"] = {"rows": users[1], "peak_virtual_users": max(s.target_tps for s in spec.stages)}
    result["sla"] = check_sla(spec, result)
    return result
