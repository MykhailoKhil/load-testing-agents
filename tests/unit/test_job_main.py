import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.execution import job_main, k8s
from tests.unit.test_k8s_runner import spec


class OK(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(201 if self.headers.get("Authorization") == "Bearer pod-secret" else 401)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


@pytest.fixture
def target():
    srv = HTTPServer(("127.0.0.1", 0), OK)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_what_the_pod_prints_is_what_the_api_reads_back(target, tmp_path, monkeypatch, capsys):
    """The pod entry point and the API's log parser, end to end, with a real Locust run and no Kubernetes."""
    s = spec("pod-run", stages=[{"duration_seconds": 4, "target_tps": 4}])
    for k, v in {"SPEC_JSON": s.model_dump_json(), "TARGET_BASE_URL": target, "OUT_DIR_POD": str(tmp_path / "pod-out"),
                 "AUTH_HEADER_NAME": "Authorization", "AUTH_HEADER_VALUE": "Bearer pod-secret", "AIPTS_MAX_PROCESSES": "1"}.items():
        monkeypatch.setenv(k, v)
    assert job_main.main() == 0
    result, artifacts, error, plain = k8s.parse_log(capsys.readouterr().out)
    assert error is None and result["requests"] > 0 and result["failures"] == 0  # the credential from the environment was used
    assert result["sla"]["passed"] is True and "generator" in result
    written = k8s.extract_artifacts(artifacts, tmp_path / "api-side")
    assert {"locust_stats.csv", "report.html", "locust.log"} <= set(written)


def test_a_failing_run_prints_one_error_line_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SPEC_JSON", "{not json")
    monkeypatch.setenv("TARGET_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("OUT_DIR_POD", str(tmp_path))
    assert job_main.main() == 1
    result, artifacts, error, _ = k8s.parse_log(capsys.readouterr().out)
    assert result is None and artifacts is None and error and "ValidationError" in error


def test_the_pod_cpu_limit_caps_the_locust_processes(monkeypatch):
    from app.execution.locust import processes_needed

    big = spec("big", workers=8, stages=[{"duration_seconds": 10, "target_tps": 2000}])
    monkeypatch.setenv("AIPTS_MAX_PROCESSES", "2")  # a pod limited to 2 cores on a 64-core host
    assert processes_needed(big) == (4, 2)
    monkeypatch.delenv("AIPTS_MAX_PROCESSES")
    assert processes_needed(big)[1] >= 1
