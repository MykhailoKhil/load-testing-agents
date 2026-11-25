import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import ValidationError

from app.execution import locust as lm
from app.execution.policy import PolicyError, TargetPolicy, resolve_auth
from app.execution.templating import render, validate
from app.schemas.execution_spec import Environment, RequestTemplate, TestRunSpec


def test_render_types_and_uniqueness():
    out = render({"id": "u-{{uuid}}", "n": "{{int:3-3}}", "mix": "q{{int:1-1}}x", "pick": "{{choice:a}}", "l": ["{{seq}}"]})
    assert out["id"].startswith("u-") and out["n"] == 3 and isinstance(out["n"], int)
    assert out["mix"] == "q1x" and out["pick"] == "a" and isinstance(out["l"][0], int)
    assert render("{{uuid}}") != render("{{uuid}}")
    assert render({"a": 1, "b": None}) == {"a": 1, "b": None}


@pytest.mark.parametrize("bad", ["{{os.system('x')}}", "{{int:9-1}}", "{{choice:}}", "{{nope}}"])
def test_unknown_placeholders_rejected(bad):
    with pytest.raises(ValueError):
        validate({"k": bad})


@pytest.mark.parametrize("headers", [{"Authorization": "Bearer x"}, {"cookie": "a=b"}, {"X-Api-Key": "k"}])
def test_plan_cannot_carry_credentials_in_headers(headers):
    with pytest.raises(ValidationError):
        RequestTemplate(headers=headers)


def test_oversized_request_data_rejected():
    with pytest.raises(ValidationError):
        RequestTemplate(body={"k": "x" * 20000})


def target(**kw):
    base = dict(base_url="http://x", allowed_environments=frozenset({Environment.DEV}), max_tps=1,
                max_duration_seconds=1, max_workers=1)
    return TargetPolicy(**{**base, **kw})


def test_resolve_auth(monkeypatch):
    assert resolve_auth(target()) is None
    monkeypatch.setenv("T_SECRET", "s3")
    assert resolve_auth(target(auth_type="bearer", auth_env="T_SECRET")) == ("Authorization", "Bearer s3")
    assert resolve_auth(target(auth_type="header", auth_env="T_SECRET", auth_header="X-Key")) == ("X-Key", "s3")
    monkeypatch.delenv("T_SECRET")
    with pytest.raises(PolicyError, match="T_SECRET"):
        resolve_auth(target(auth_type="bearer", auth_env="T_SECRET"))
    with pytest.raises(PolicyError):
        resolve_auth(target(auth_type="oauth-magic", auth_env="T_SECRET"))


class Strict(BaseHTTPRequestHandler):
    seen = set()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        q = parse_qs(urlparse(self.path).query)
        body = json.loads(raw or b"{}")
        ok = (self.headers.get("Authorization") == "Bearer good" and q.get("source") == ["lt"]
              and self.headers.get("X-Trace") == "t1" and isinstance(body.get("qty"), int)
              and body.get("cid") not in Strict.seen)
        Strict.seen.add(body.get("cid"))
        self.send_response(201 if ok else 400)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


@pytest.fixture
def strict():
    Strict.seen = set()
    srv = HTTPServer(("127.0.0.1", 0), Strict)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def spec():
    return TestRunSpec(
        run_id="rq", service="s", environment="staging", test_type="smoke", target_id="orders-api",
        method="POST", path="/o", workers=1, script_commit_sha="x", sla={"p95_ms": 500},
        stages=[{"duration_seconds": 4, "target_tps": 5}],
        request={"query": {"source": "lt"}, "headers": {"X-Trace": "t1"},
                 "body": {"cid": "c-{{uuid}}", "qty": "{{int:1-9}}"}},
    )


def use_auth(monkeypatch, secret):
    monkeypatch.setitem(lm.TARGETS, "orders-api", target(auth_type="bearer", auth_env="T_TOKEN"))
    monkeypatch.setenv("T_TOKEN", secret)


def test_load_test_sends_auth_query_headers_and_fresh_body(strict, tmp_path, monkeypatch):
    use_auth(monkeypatch, "good")
    r = lm.run_locust(spec(), strict, tmp_path)
    assert r["requests"] > 0 and r["failures"] == 0  # every request had auth, params and a unique cid


def test_wrong_credentials_show_up_as_failures_not_as_success(strict, tmp_path, monkeypatch):
    use_auth(monkeypatch, "wrong")
    r = lm.run_locust(spec(), strict, tmp_path)
    assert r["failures"] == r["requests"] > 0 and r["sla"]["passed"] is False


def test_secret_never_lands_in_artifacts(strict, tmp_path, monkeypatch):
    use_auth(monkeypatch, "good")
    lm.run_locust(spec(), strict, tmp_path)
    for f in tmp_path.iterdir():
        assert "good" not in f.read_text(errors="ignore").replace("good-", "")  # the word may appear elsewhere; token must not
