import json
from pathlib import Path

import pytest

from app.api.routes.webhooks import MAX_WEBHOOK_BYTES
from app.config import settings
from app.redact import redact, safe_error
from app.services.jira_format import flatten
from tests.integration.test_api import H, SPEC, WHO, c, make  # noqa: F401  (c is the shared fixture)
from tests.integration.test_jira_flow import GOOD, FakeLLM, hook

NON_ASCII = "café".encode("latin-1")


def test_non_ascii_credentials_are_a_401_not_a_server_error(c):
    assert c.get("/api/v1/test-runs", headers={"X-API-Key": NON_ASCII}).status_code == 401
    r = c.post("/api/v1/webhooks/jira", content=b"{}", headers={"X-Hub-Signature": NON_ASCII})
    assert r.status_code == 401


def test_webhook_rejects_huge_or_malformed_bodies_before_doing_anything(c):
    big = b"x" * (MAX_WEBHOOK_BYTES + 1)
    assert c.post("/api/v1/webhooks/jira", content=big, headers={"X-Hub-Signature": "sha256=0"}).status_code == 413
    assert c.post("/api/v1/test-runs", content=b"y" * 2_100_000, headers=H).status_code == 413  # the global limit
    import hashlib
    import hmac

    body = b"not json"
    sig = "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert c.post("/api/v1/webhooks/jira", content=body, headers={"X-Hub-Signature": sig}).status_code == 400


@pytest.mark.parametrize("key", ["../../x", "PERF-1/../../y", "perf-1", "A-1;rm", "PERF-" + "9" * 12])
def test_a_jira_key_that_is_not_a_jira_key_is_ignored(c, key):
    assert hook(c, FakeLLM(GOOD), key=key).json()["status"] == "ignored"


@pytest.mark.parametrize("run_id", ["../../escaped", "a/b", "/abs", ".hidden", "", "x" * 65, "a b", "a\x00b"])
def test_a_run_id_must_be_a_plain_name(c, run_id):
    r = c.post("/api/v1/test-runs", json={"spec": {**SPEC, "run_id": run_id}}, headers=H)
    assert r.status_code == 422


@pytest.mark.parametrize("path", ["/api/../../admin", "/a/./b", "/a/%2e%2e/b", "/a//b", "/a/%2F/b", "/.."])
def test_a_plan_cannot_climb_out_of_the_targets_api(c, path):
    assert c.post("/api/v1/test-runs", json={"spec": {**SPEC, "path": path}}, headers=H).status_code == 422
    step = {"name": "s", "method": "GET", "path": path}
    bad = {**SPEC, "method": None, "path": None, "steps": [step]}
    assert c.post("/api/v1/test-runs", json={"spec": bad}, headers=H).status_code == 422


def test_ordinary_paths_still_work(c):
    for path in ("/api/orders", "/cart/{{var:cart_id}}", "/v1/items-2/x_y.json"):
        spec = {**SPEC, "run_id": "ok-" + str(abs(hash(path)))[:6]}
        if "{{" in path:
            spec = {**spec, "method": None, "path": None, "steps": [
                {"name": "a", "method": "GET", "path": "/login", "extract": {"cart_id": "id"}}, {"name": "b", "method": "GET", "path": path}]}
        else:
            spec["path"] = path
        assert c.post("/api/v1/test-runs", json={"spec": spec}, headers=H).status_code == 201, path


def test_artifacts_cannot_be_written_outside_their_folder(monkeypatch):
    from app.services.test_run_service import artifact_dir

    assert artifact_dir("run-1").parent == Path(settings.ARTIFACTS_DIR).resolve()
    for bad in ("../x", "a/../../x", "/etc"):
        with pytest.raises(ValueError, match="unsafe run id"):
            artifact_dir(bad)


def test_secrets_are_removed_from_error_text(monkeypatch):
    monkeypatch.setattr(settings, "JIRA_API_TOKEN", "ATATT-super-secret-token-123")
    monkeypatch.setenv("OPENAI_API_KEY", "gateway-key-abcdef123456")
    text = ("Error code: 401 - Incorrect API key provided: sk-c606***********************b197. "
            "token=ATATT-super-secret-token-123 and gateway-key-abcdef123456; Authorization: Bearer abc.def-123_xyz; "
            "password: hunter2hunter2")
    out = redact(text)
    for leaked in ("sk-c606", "ATATT-super", "gateway-key-abcdef", "abc.def-123", "hunter2"):
        assert leaked not in out, leaked
    assert "Incorrect API key provided" in out  # the useful part of the message stays
    assert "AuthenticationError" in safe_error(type("AuthenticationError", (Exception,), {})("bad key sk-123456789abc"))
    assert "sk-123456789abc" not in safe_error(RuntimeError("bad key sk-123456789abc"))


def test_a_failed_plan_with_a_key_in_the_error_does_not_store_or_post_it(c, monkeypatch):
    from app.services import test_run_service as svc

    comments = []
    monkeypatch.setattr(svc, "notify_jira", lambda key, text: comments.append(flatten(text)) or True)

    class Leaky(FakeLLM):
        def structured_output(self, prompt, schema):
            raise RuntimeError("401 Incorrect API key provided: sk-live-0123456789abcdef")

    hook(c, Leaky(GOOD))
    run = c.get("/api/v1/test-runs/perf-PERF-1", headers=H).json()
    assert run["status"] == "failed" and "sk-live" not in run["error"] and "Incorrect API key" in run["error"]
    assert comments and "sk-live" not in comments[0]


def test_the_load_generator_does_not_inherit_the_servers_secrets(monkeypatch):
    from app.execution.locust import _child_env

    for k, v in (("API_KEY", "a-secret"), ("OPENAI_API_KEY", "b-secret"), ("JIRA_API_TOKEN", "c-secret"),
                 ("DATABASE_URL", "postgresql://u:pw@h/db"), ("SOME_TARGET_TOKEN", "d-secret")):
        monkeypatch.setenv(k, v)
    env = _child_env()
    assert "PATH" in env and not any(k in env for k in ("API_KEY", "OPENAI_API_KEY", "JIRA_API_TOKEN", "DATABASE_URL", "SOME_TARGET_TOKEN"))


def test_guessing_the_api_key_gets_an_address_locked_out_even_for_the_right_key(c, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MAX_FAILURES", 4)
    for _ in range(4):
        assert c.get("/api/v1/test-runs", headers={"X-API-Key": "guess"}).status_code == 401
    r = c.get("/api/v1/test-runs", headers=H)  # the right key, but from the locked-out address
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert c.get("/healthz").status_code == 200  # the unauthenticated health check is not affected


def test_a_legitimate_user_with_a_typo_is_not_locked_out(c):
    for _ in range(3):
        c.get("/api/v1/test-runs", headers={"X-API-Key": "typo"})
    assert c.get("/api/v1/test-runs", headers=H).status_code == 200


def test_bad_webhook_signatures_count_too(c, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MAX_FAILURES", 3)
    for _ in range(3):
        assert c.post("/api/v1/webhooks/jira", content=b"{}", headers={"X-Hub-Signature": "sha256=0"}).status_code == 401
    assert c.post("/api/v1/webhooks/jira", content=b"{}", headers={"X-Hub-Signature": "sha256=0"}).status_code == 429


def test_with_trusted_proxy_headers_each_real_client_has_its_own_count(c, monkeypatch):
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    monkeypatch.setattr(settings, "AUTH_MAX_FAILURES", 3)
    bad = {"X-API-Key": "guess", "X-Forwarded-For": "203.0.113.7"}
    for _ in range(3):
        c.get("/api/v1/test-runs", headers=bad)
    assert c.get("/api/v1/test-runs", headers=bad).status_code == 429                       # that client is locked out
    assert c.get("/api/v1/test-runs", headers={**H, "X-Forwarded-For": "198.51.100.9"}).status_code == 200  # another is not
    forged = {"X-API-Key": "guess", "X-Forwarded-For": "1.2.3.4, 203.0.113.50"}  # a forged first entry does not choose the address
    for _ in range(3):
        c.get("/api/v1/test-runs", headers=forged)
    assert c.get("/api/v1/test-runs", headers={**H, "X-Forwarded-For": "203.0.113.50"}).status_code == 429
