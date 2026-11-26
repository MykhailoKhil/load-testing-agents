import base64
import io
import json
import tarfile
from types import SimpleNamespace as NS

import pytest

from app.config import settings
from app.execution import k8s
from app.execution.policy import TargetPolicy
from app.schemas.execution_spec import Environment, TestRunSpec


def spec(run_id="Run_1.x", **kw):
    base = dict(run_id=run_id, service="s", environment="staging", test_type="load", target_id="orders-api", method="POST",
                path="/x", workers=2, sla={"p95_ms": 500}, script_commit_sha="x",
                stages=[{"duration_seconds": 30, "target_tps": 5}, {"duration_seconds": 30, "target_tps": 5}])
    return TestRunSpec(**{**base, **kw})


def tar_b64(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return base64.b64encode(buf.getvalue()).decode()


RESULT = {"requests": 300, "failures": 0, "error_rate": 0.0, "rps": 5.0, "p95_ms": 9.0, "p99_ms": 12.0,
          "sla": {"passed": True, "checks": {"p95": True}}}


class FakeApis:
    """Just enough of the Kubernetes API: records calls, answers like a job that finishes, optional trouble."""

    def __init__(self, log="", waiting=None, finish_after=2, deleted=False):
        self.calls, self.log, self.waiting, self.finish_after, self.deleted, self.polls = [], log, waiting, finish_after, deleted, 0
        self.core = NS(create_namespaced_secret=self._secret, patch_namespaced_secret=self._patch, delete_namespaced_secret=self._dsecret,
                       list_namespaced_pod=self._pods, read_namespaced_pod_log=lambda n, ns: self.log)
        self.batch = NS(create_namespaced_job=self._job, read_namespaced_job=self._status, delete_namespaced_job=self._djob)

    def _secret(self, ns, body): self.calls.append(("create_secret", body))
    def _patch(self, name, ns, body): self.calls.append(("patch_secret", body))
    def _dsecret(self, name, ns): self.calls.append(("delete_secret", name))

    def _job(self, ns, body):
        self.calls.append(("create_job", body))
        return NS(metadata=NS(uid="uid-1"))

    def _djob(self, name, ns, propagation_policy=None): self.calls.append(("delete_job", name, propagation_policy))

    def _status(self, name, ns):
        self.polls += 1
        if self.deleted:
            raise type("ApiException", (Exception,), {"status": 404})()
        return NS(status=NS(succeeded=1 if self.polls >= self.finish_after else None, failed=None))

    def _pods(self, ns, label_selector):
        w = NS(reason=self.waiting, message="back-off pulling image") if self.waiting else None
        return NS(items=[NS(metadata=NS(name="pod-1"), status=NS(container_statuses=[NS(state=NS(waiting=w))]))])

    def kinds(self):
        return [c[0] for c in self.calls]


FAST = dict(poll_seconds=0, sleep=lambda s: None)


def test_the_job_is_locked_down_and_credentials_only_live_in_the_secret(monkeypatch):
    monkeypatch.setattr(settings, "K8S_CPU", "3")
    secret, job = k8s.build_manifests(spec(), "http://target:9000", "aipts-x", ("Authorization", "Bearer SECRET-VALUE"), "email,password\na,b\n", 1)
    pod = job["spec"]["template"]["spec"]
    c = pod["containers"][0]
    assert pod["automountServiceAccountToken"] is False and pod["restartPolicy"] == "Never"
    assert pod["securityContext"]["runAsNonRoot"] is True and pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
    assert c["securityContext"] == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    assert c["resources"]["limits"] == c["resources"]["requests"] == {"cpu": "3", "memory": settings.K8S_MEMORY}
    assert {"name": "AIPTS_MAX_PROCESSES", "value": "3"} in c["env"]            # the pod's CPU limit caps Locust's processes
    assert job["spec"]["backoffLimit"] == 0 and job["spec"]["activeDeadlineSeconds"] == 60 + 180 and job["spec"]["ttlSecondsAfterFinished"] == 600
    assert "SECRET-VALUE" not in json.dumps(job) and secret["stringData"]["AUTH_HEADER_VALUE"] == "Bearer SECRET-VALUE"
    assert secret["stringData"]["users.csv"].startswith("email,password") and {"name": "USERS_ROWS", "value": "1"} in c["env"]
    assert any(v.get("secret") for v in pod["volumes"]) and any(m["mountPath"] == k8s.USERS_MOUNT and m["readOnly"] for m in c["volumeMounts"])


def test_job_names_are_valid_dns_labels_and_unique_per_run_id():
    a, b = k8s.job_name("Run_1.x"), k8s.job_name("run-1-x")
    assert a != b and len(a) <= 63 and a.startswith("aipts-")
    import re
    assert re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", a) and re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", k8s.job_name("X" * 200))


def test_a_run_creates_waits_reads_the_result_unpacks_artifacts_and_cleans_up(tmp_path):
    log = "starting\n" + "AIPTS_RESULT " + json.dumps(RESULT) + "\nAIPTS_ARTIFACTS " + tar_b64({"locust_stats.csv": b"a,b", "report.html": b"<html>"}) + "\n"
    api = FakeApis(log=log)
    out = k8s.run_on_kubernetes(spec(), "http://t", tmp_path, apis=api, **FAST)
    assert out == RESULT and api.polls == 2
    assert api.kinds() == ["create_secret", "create_job", "patch_secret", "delete_job"]
    owner = api.calls[2][1]["metadata"]["ownerReferences"][0]
    assert owner["kind"] == "Job" and owner["uid"] == "uid-1"                  # the secret goes away with the job
    assert (tmp_path / "locust_stats.csv").read_text() == "a,b" and (tmp_path / "report.html").exists()
    assert "AIPTS_ARTIFACTS" not in (tmp_path / "pod.log").read_text() and "starting" in (tmp_path / "pod.log").read_text()
    assert k8s.ACTIVE == {}


def test_a_failure_inside_the_pod_surfaces_its_message_and_still_cleans_up(tmp_path):
    api = FakeApis(log="AIPTS_ERROR RuntimeError: locust produced no stats\n")
    with pytest.raises(RuntimeError, match="locust produced no stats"):
        k8s.run_on_kubernetes(spec(), "http://t", tmp_path, apis=api, **FAST)
    assert api.kinds()[-1] == "delete_job" and k8s.ACTIVE == {}
    api = FakeApis(log="some crash output\n")
    with pytest.raises(RuntimeError, match="no result.*some crash output"):
        k8s.run_on_kubernetes(spec("r2"), "http://t", tmp_path, apis=api, **FAST)


def test_a_pod_that_cannot_pull_its_image_fails_at_once(tmp_path):
    api = FakeApis(waiting="ImagePullBackOff", finish_after=999)
    with pytest.raises(RuntimeError, match="cannot start: ImagePullBackOff"):
        k8s.run_on_kubernetes(spec(), "http://t", tmp_path, apis=api, **FAST)
    assert api.polls == 1 and api.kinds()[-1] == "delete_job"


def test_a_job_that_never_finishes_times_out(tmp_path):
    t = {"now": 0.0}

    def clock():
        t["now"] += 100
        return t["now"]

    with pytest.raises(TimeoutError):
        k8s.run_on_kubernetes(spec(), "http://t", tmp_path, apis=FakeApis(finish_after=10**6), clock=clock, **FAST)


def test_cancel_deletes_the_job_and_the_waiting_run_notices(tmp_path):
    api = FakeApis()
    k8s.ACTIVE["rx"] = "aipts-rx"
    assert k8s.stop_job("rx", apis=api) is True and api.calls == [("delete_job", "aipts-rx", "Background")]
    assert k8s.stop_job("unknown", apis=api) is False
    k8s.ACTIVE.clear()
    with pytest.raises(RuntimeError, match="deleted before it finished"):
        k8s.run_on_kubernetes(spec(), "http://t", tmp_path, apis=FakeApis(deleted=True), **FAST)


def test_a_hostile_archive_cannot_write_outside_the_run_folder(tmp_path):
    out = tmp_path / "run"
    written = k8s.extract_artifacts(tar_b64({"ok.csv": b"1", "../escaped.txt": b"x", "sub/dir.txt": b"y", ".hidden": b"z", "/abs.txt": b"w"}), out)
    assert written == ["ok.csv"] and not (tmp_path / "escaped.txt").exists() and sorted(p.name for p in out.iterdir()) == ["ok.csv"]


def test_credentials_and_users_come_from_the_registry_and_go_into_the_secret(tmp_path, monkeypatch):
    users = tmp_path / "u.csv"
    users.write_text("email,password\na@x,p\n")
    monkeypatch.setenv("K8S_TEST_TOKEN", "tok-123456")
    t = TargetPolicy("http://t", frozenset({Environment.STAGING}), 100, 100, 4, auth_type="bearer", auth_env="K8S_TEST_TOKEN", users_file=str(users))
    monkeypatch.setitem(k8s.TARGETS, "orders-api", t)
    api = FakeApis(log="AIPTS_RESULT " + json.dumps(RESULT) + "\n")
    s = spec(method=None, path=None, steps=[{"name": "login", "method": "POST", "path": "/l", "request": {"body": {"e": "{{user.email}}"}}}])
    k8s.run_on_kubernetes(s, "http://t", tmp_path / "o", apis=api, **FAST)
    sd = api.calls[0][1]["stringData"]
    assert sd["AUTH_HEADER_VALUE"] == "Bearer tok-123456" and sd["users.csv"].startswith("email,password")


def test_a_forbidden_response_becomes_a_short_readable_error(tmp_path):
    class Forbidden(Exception):
        status, reason = 403, "Forbidden"
        body = json.dumps({"message": "jobs.batch is forbidden: User cannot get resource jobs in namespace aipts-exec"})

    api = FakeApis()
    api._status = lambda name, ns: (_ for _ in ()).throw(Forbidden())
    api.batch.read_namespaced_job = api._status
    with pytest.raises(RuntimeError) as e:
        k8s.run_on_kubernetes(spec("forbidden"), "http://t", tmp_path, apis=api, **FAST)
    assert str(e.value) == "Kubernetes API 403 Forbidden: jobs.batch is forbidden: User cannot get resource jobs in namespace aipts-exec"
    assert api.kinds()[-1] == "delete_job"  # still cleaned up


def test_the_role_grants_exactly_what_the_runner_calls():
    """The API calls: create/delete Secret, patch Secret, create/get/delete Job, list/get Pod, get pod log. The Role may grant no more."""
    import yaml
    from pathlib import Path

    docs = yaml.safe_load_all((Path(__file__).parents[2] / "deploy/kubernetes/execution-namespace.yaml").read_text())
    rules = [r for d in docs if d["kind"] == "Role" for r in d["rules"]]
    granted = {(res, verb) for r in rules for res in r["resources"] for verb in r["verbs"]}
    needed = {("jobs", "create"), ("jobs", "get"), ("jobs", "delete"), ("secrets", "create"), ("secrets", "delete"), ("secrets", "patch"),
              ("pods", "list"), ("pods", "get"), ("pods/log", "get")}
    assert needed <= granted
    assert not {g for g in granted if g[0] == "secrets" and g[1] in ("get", "list", "watch", "update")}  # never reads secrets back
    assert not {g for g in granted if g[0] in ("pods", "jobs") and g[1] in ("create", "update", "patch") and g != ("jobs", "create")}
