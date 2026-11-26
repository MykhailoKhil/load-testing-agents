"""Run an approved plan as a Kubernetes Job: one pod, the same image as the API, a Secret for the plan and credentials.

The pod runs app/execution/job_main.py (which uses the same run_locust as the local backend, so its multi-process runs,
metrics and result are identical), prints the result and the artifacts, and this module reads them from the pod log.
Needs: a namespace with the manifests in deploy/kubernetes/ applied, and permission for the API to manage Jobs, Secrets
and read pod logs in that namespace.

shortcut: one pod per run (up to K8S_CPU cores). Several pods driving one test (Locust master + workers across pods) are not built.
"""
import base64
import hashlib
import io
import json
import re
import tarfile
import time
from pathlib import Path

from app.config import settings
from app.execution.policy import TARGETS, resolve_auth, resolve_users
from app.schemas.execution_spec import TestRunSpec

USERS_MOUNT = "/etc/aipts/users.csv"
# a pod stuck on one of these will never start: fail at once instead of waiting out the whole deadline
FATAL_WAITING = {"ImagePullBackOff", "ErrImagePull", "InvalidImageName", "CreateContainerConfigError", "CreateContainerError"}
ACTIVE: dict[str, str] = {}  # run id -> job name, for cancel
MAX_FILE_BYTES = 20_000_000


def job_name(run_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", run_id.lower()).strip("-")[:30]
    return f"aipts-{slug}-{hashlib.sha1(run_id.encode()).hexdigest()[:8]}"  # a valid DNS label, unique per run id


def build_manifests(spec: TestRunSpec, base_url: str, name: str, auth, users_csv: str | None, users_rows: int) -> tuple[dict, dict]:
    """(Secret, Job). Credentials and the plan live only in the Secret; the Job refers to them."""
    duration = sum(s.duration_seconds for s in spec.stages)
    cpu = str(max(1, int(settings.K8S_CPU)))
    labels = {"app": "aipts-load", "aipts-job": name}
    string_data = {"SPEC_JSON": spec.model_dump_json()}
    if auth:
        string_data |= {"AUTH_HEADER_NAME": auth[0], "AUTH_HEADER_VALUE": auth[1]}
    if users_csv is not None:
        string_data["users.csv"] = users_csv
    secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "labels": labels}, "type": "Opaque", "stringData": string_data}

    def from_secret(key):
        return {"name": key, "valueFrom": {"secretKeyRef": {"name": name, "key": key}}}

    env = [from_secret("SPEC_JSON"), {"name": "TARGET_BASE_URL", "value": base_url}, {"name": "AIPTS_MAX_PROCESSES", "value": cpu},
           {"name": "PYTHONUNBUFFERED", "value": "1"}, {"name": "HOME", "value": "/tmp"}]
    if auth:
        env += [from_secret("AUTH_HEADER_NAME"), from_secret("AUTH_HEADER_VALUE")]
    mounts = [{"name": "tmp", "mountPath": "/tmp"}]
    volumes = [{"name": "tmp", "emptyDir": {}}]
    if users_csv is not None:
        env += [{"name": "USERS_FILE", "value": USERS_MOUNT}, {"name": "USERS_ROWS", "value": str(users_rows)}]
        mounts.append({"name": "users", "mountPath": USERS_MOUNT, "subPath": "users.csv", "readOnly": True})
        volumes.append({"name": "users", "secret": {"secretName": name, "items": [{"key": "users.csv", "path": "users.csv"}]}})
    job = {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "labels": labels},
        "spec": {
            "backoffLimit": 0,                                   # a load test is never retried on its own
            "activeDeadlineSeconds": duration + 180,             # the plan's length plus startup and shutdown
            "ttlSecondsAfterFinished": 600,                      # the cluster cleans up even if the API cannot
            "template": {"metadata": {"labels": labels}, "spec": {
                "restartPolicy": "Never",
                "automountServiceAccountToken": False,           # the pod needs no access to the Kubernetes API
                "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "seccompProfile": {"type": "RuntimeDefault"}},
                "containers": [{
                    "name": "locust", "image": settings.K8S_IMAGE, "imagePullPolicy": settings.K8S_IMAGE_PULL_POLICY,
                    "command": ["python", "-m", "app.execution.job_main"], "env": env, "volumeMounts": mounts,
                    "resources": {"requests": {"cpu": cpu, "memory": settings.K8S_MEMORY}, "limits": {"cpu": cpu, "memory": settings.K8S_MEMORY}},
                    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                }],
                "volumes": volumes}}}}
    return secret, job


def load_apis():
    from kubernetes import client, config

    if settings.K8S_KUBECONFIG:
        config.load_kube_config(config_file=settings.K8S_KUBECONFIG, context=settings.K8S_CONTEXT or None)
    else:
        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config(context=settings.K8S_CONTEXT or None)

    class Apis:
        core, batch = client.CoreV1Api(), client.BatchV1Api()

    return Apis()


def extract_artifacts(b64: str, out_dir: Path) -> list[str]:
    """Unpack the pod's tar.gz into out_dir. Only plain files with plain names: a hostile archive cannot write elsewhere."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(b64)), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or "/" in m.name or "\\" in m.name or m.name.startswith(".") or m.size > MAX_FILE_BYTES:
                continue
            (out_dir / m.name).write_bytes(tar.extractfile(m).read())
            written.append(m.name)
    return written


def parse_log(log: str) -> tuple[dict | None, str | None, str | None, str]:
    """(result, artifacts_b64, error, log without the artifact blob)."""
    result = artifacts = error = None
    kept = []
    for line in log.splitlines():
        if line.startswith("AIPTS_RESULT "):
            result = json.loads(line[len("AIPTS_RESULT "):])
        elif line.startswith("AIPTS_ARTIFACTS "):
            artifacts = line[len("AIPTS_ARTIFACTS "):]
        elif line.startswith("AIPTS_ERROR "):
            error = line[len("AIPTS_ERROR "):]
        else:
            kept.append(line)
    return result, artifacts, error, "\n".join(kept)


def _pods(apis, name):
    return apis.core.list_namespaced_pod(settings.K8S_NAMESPACE, label_selector=f"job-name={name}").items


def _waiting_problem(apis, name) -> str | None:
    for pod in _pods(apis, name):
        for cs in (pod.status.container_statuses or []):
            w = cs.state.waiting if cs.state else None
            if w and w.reason in FATAL_WAITING:
                return f"{w.reason}: {w.message or ''}"[:300]
    return None


def api_error(e: Exception) -> RuntimeError:
    """A short message from a Kubernetes ApiException (its default text carries every response header)."""
    status, reason, body = getattr(e, "status", None), getattr(e, "reason", None), getattr(e, "body", None)
    try:
        detail = json.loads(body).get("message", "") if body else ""
    except (ValueError, AttributeError):
        detail = str(body or "")[:300]
    return RuntimeError(f"Kubernetes API {status} {reason}: {detail}".strip())


def stop_job(run_id: str, apis=None) -> bool:
    """Cancel: delete the Job (its pod is stopped and removed). True if there was a job of this run."""
    name = ACTIVE.get(run_id)
    if not name:
        return False
    apis = apis or load_apis()
    apis.batch.delete_namespaced_job(name, settings.K8S_NAMESPACE, propagation_policy="Background")
    return True


def run_on_kubernetes(spec: TestRunSpec, base_url: str, out_dir: Path, *, apis=None, poll_seconds: float = 2.0,
                      clock=time.monotonic, sleep=time.sleep) -> dict:
    """The same contract as run_locust: returns the result dict, writes the artifacts into out_dir."""
    apis = apis or load_apis()
    target = TARGETS.get(spec.target_id)
    auth = resolve_auth(target) if target else None
    users = resolve_users(target, spec) if target else None
    users_csv = Path(users[0]).read_text() if users else None
    name = job_name(spec.run_id)
    secret, job = build_manifests(spec, base_url, name, auth, users_csv, users[1] if users else 0)
    ns = settings.K8S_NAMESPACE
    duration = sum(s.duration_seconds for s in spec.stages)
    try:
        apis.core.create_namespaced_secret(ns, secret)
    except Exception as e:
        raise (api_error(e) if hasattr(e, "status") else e) from e
    try:
        created = apis.batch.create_namespaced_job(ns, job)
        # the Secret belongs to the Job: deleting the Job (cancel, TTL) deletes it too
        apis.core.patch_namespaced_secret(name, ns, {"metadata": {"ownerReferences": [{
            "apiVersion": "batch/v1", "kind": "Job", "name": name, "uid": created.metadata.uid}]}})
    except Exception as e:
        apis.core.delete_namespaced_secret(name, ns)
        raise (api_error(e) if hasattr(e, "status") else e) from e
    ACTIVE[spec.run_id] = name
    try:
        deadline = clock() + duration + 240
        while True:
            try:
                st = apis.batch.read_namespaced_job(name, ns).status  # not jobs/status: keeps the Role to plain "jobs"
            except Exception as e:
                if getattr(e, "status", None) == 404:
                    raise RuntimeError("the Kubernetes job was deleted before it finished (cancelled)") from e
                raise (api_error(e) if hasattr(e, "status") else e) from e
            if st.succeeded or st.failed:
                break
            if (problem := _waiting_problem(apis, name)):
                raise RuntimeError(f"the pod cannot start: {problem}")
            if clock() > deadline:
                raise TimeoutError(f"the job did not finish within {duration + 240}s")
            sleep(poll_seconds)
        pods = _pods(apis, name)
        log = apis.core.read_namespaced_pod_log(pods[0].metadata.name, ns) if pods else ""
        result, artifacts, error, plain = parse_log(log)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "pod.log").write_text(plain)
        if artifacts:
            extract_artifacts(artifacts, out_dir)
        if error or result is None:
            raise RuntimeError(error or f"the pod produced no result (log tail: {plain[-300:]})")
        return result
    finally:
        ACTIVE.pop(spec.run_id, None)
        try:
            apis.batch.delete_namespaced_job(name, ns, propagation_policy="Background")
        except Exception:
            pass  # already gone (cancelled or TTL): fine
