import csv
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import ValidationError

from app.execution import locust as lm
from app.execution.policy import PolicyError, TargetPolicy, resolve_users, validate_execution_policy
from app.execution.templating import get_path, render, used_user_fields, used_vars
from app.schemas.execution_spec import Environment, Step, TestRunSpec


def test_var_and_user_placeholders():
    ctx = {"vars": {"token": "t1", "n": 7}, "user": {"email": "a@b"}}
    assert render({"h": "Bearer {{var:token}}", "n": "{{var:n}}", "e": "{{user.email}}"}, ctx) == {
        "h": "Bearer t1", "n": 7, "e": "a@b"}
    with pytest.raises(KeyError, match="token"):
        render("{{var:token}}", {"vars": {}})
    with pytest.raises(KeyError, match="column"):
        render("{{user.phone}}", {"user": {"email": "x"}})
    assert used_vars({"a": "{{var:x}}/{{var:y}}"}) == {"x", "y"} and used_user_fields(["{{user.email}}"]) == {"email"}


def test_get_path():
    data = {"cart": {"id": "c1"}, "items": [{"sku": "s"}]}
    assert get_path(data, "cart.id") == "c1" and get_path(data, "items.0.sku") == "s"
    with pytest.raises(KeyError):
        get_path(data, "cart.nope")


def S(**kw):
    base = dict(name="s", method="GET", path="/x")
    return Step(**{**base, **kw})


def spec(steps=None, **kw):
    base = dict(run_id="r", service="s", environment="staging", test_type="smoke", target_id="orders-api",
                workers=1, sla={"p95_ms": 500}, script_commit_sha="x", stages=[{"duration_seconds": 4, "target_tps": 2}])
    if steps is None:
        base.update(method="GET", path="/x")
    else:
        base["steps"] = steps
    return TestRunSpec(**{**base, **kw})


def test_variable_must_be_set_by_an_earlier_step():
    with pytest.raises(ValidationError, match="before any earlier step"):
        spec([S(name="a", path="/a/{{var:id}}")])
    spec([S(name="login", extract={"id": "id"}), S(name="a", path="/a/{{var:id}}")])  # fine in this order


def test_credential_headers_only_from_a_login_variable():
    spec([S(name="l", extract={"token": "t"}), S(name="a", request={"headers": {"Authorization": "Bearer {{var:token}}"}})])
    with pytest.raises(ValidationError, match="credentials"):
        S(request={"headers": {"Authorization": "Bearer abc123"}})
    with pytest.raises(ValidationError):
        S(request={"headers": {"Cookie": "session={{uuid}}"}})  # not purely a login variable


def test_single_endpoint_xor_steps():
    with pytest.raises(ValidationError):
        spec([S()], method="GET", path="/x")
    with pytest.raises(ValidationError):
        TestRunSpec(run_id="r", service="s", environment="staging", test_type="smoke", target_id="t", workers=1,
                    sla={"p95_ms": 1}, script_commit_sha="x", stages=[{"duration_seconds": 1, "target_tps": 1}])
    assert len(spec().effective_steps()) == 1


def test_iteration_requests_ignore_once_steps_and_users_are_found():
    sp = spec([S(name="login", once=True, request={"body": {"e": "{{user.email}}"}}), S(name="a"), S(name="b")])
    assert sp.iteration_requests() == 2 and sp.user_fields() == {"email"}


def target(**kw):
    base = dict(base_url="http://x", allowed_environments=frozenset({Environment.STAGING}), max_tps=10,
                max_duration_seconds=100, max_workers=5)
    return TargetPolicy(**{**base, **kw})


def check(sp, t):
    from app.execution.policy import Approval

    validate_execution_policy(sp, Approval("m", sp.fingerprint()), {"orders-api": t})


def test_request_rate_counts_every_step():
    sp = spec([S(name="a"), S(name="b"), S(name="c")], stages=[{"duration_seconds": 4, "target_tps": 4}])  # 4 x 3 = 12
    with pytest.raises(PolicyError, match="max_tps"):
        check(sp, target(max_tps=10))
    check(sp, target(max_tps=12))


def test_payment_steps_only_on_sandbox_targets():
    sp = spec([S(name="pay", method="POST", path="/payments")])
    with pytest.raises(PolicyError, match="sandbox"):
        check(sp, target())
    check(sp, target(sandbox=True))
    with pytest.raises(PolicyError, match="sandbox"):  # a harmless-looking name does not hide it
        check(spec([S(name="x", method="POST", path="/api/v1/checkout/confirm")]), target())
    check(spec([S(name="x", method="POST", path="/orders")]), target())


def test_resolve_users(tmp_path):
    f = tmp_path / "u.csv"
    f.write_text("email,password\na@x,p1\nb@x,p2\n")
    needs = spec([S(request={"body": {"e": "{{user.email}}", "p": "{{user.password}}"}})])
    assert resolve_users(target(users_file=str(f)), needs) == (str(f), 2)
    assert resolve_users(target(), spec()) is None  # no user fields, no file needed
    with pytest.raises(PolicyError, match="no users file"):
        resolve_users(target(), needs)
    with pytest.raises(PolicyError, match="not readable"):
        resolve_users(target(users_file=str(tmp_path / "missing.csv")), needs)
    f.write_text("email\na@x\n")
    with pytest.raises(PolicyError, match="lacks columns"):
        resolve_users(target(users_file=str(f)), needs)
    f.write_text("email,password\n")
    with pytest.raises(PolicyError, match="no rows"):
        resolve_users(target(users_file=str(f)), needs)


class Shop(BaseHTTPRequestHandler):
    tokens, carts = {}, {}
    logins = []

    def _send(self, code, body=None):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body or {}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/login":
            Shop.logins.append(body.get("email"))
            if body.get("password") != "ok":
                return self._send(401)
            tok = uuid.uuid4().hex
            Shop.tokens[tok] = body["email"]
            return self._send(200, {"access_token": tok})
        if Shop.tokens.get(self.headers.get("Authorization", "")[7:]) is None:
            return self._send(401)
        cid = uuid.uuid4().hex
        Shop.carts[cid] = True
        self._send(201, {"cart": {"id": cid}})

    def do_GET(self):
        ok = Shop.tokens.get(self.headers.get("Authorization", "")[7:]) and Shop.carts.get(self.path[6:])
        self._send(200 if ok else 404)

    def log_message(self, *a):
        pass


@pytest.fixture
def shop():
    Shop.tokens, Shop.carts, Shop.logins = {}, {}, []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


FLOW = [
    S(name="login", method="POST", path="/login", once=True, extract={"token": "access_token"},
      request={"body": {"email": "{{user.email}}", "password": "{{user.password}}"}}),
    S(name="add", method="POST", path="/cart", expect_status=[201], extract={"cid": "cart.id"},
      request={"headers": {"Authorization": "Bearer {{var:token}}"}, "body": {}}),
    S(name="view", path="/cart/{{var:cid}}", request={"headers": {"Authorization": "Bearer {{var:token}}"}}),
]


def users_target(monkeypatch, tmp_path, rows):
    f = tmp_path / "users.csv"
    with f.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["email", "password"])
        w.writerows(rows)
    monkeypatch.setitem(lm.TARGETS, "orders-api", target(users_file=str(f)))


def test_real_scenario_login_once_then_cart_and_view(shop, tmp_path, monkeypatch):
    users_target(monkeypatch, tmp_path, [("a@x", "ok"), ("b@x", "ok")])
    r = lm.run_locust(spec(FLOW, stages=[{"duration_seconds": 5, "target_tps": 2}]), shop, tmp_path)
    assert r["failures"] == 0 and r["steps"]["add"]["requests"] > 2
    assert r["steps"]["login"]["requests"] == 2  # once per virtual user, not once per iteration
    # the run can stop between add and view of the last iteration of each user, so allow a gap of one per user
    assert 0 < r["steps"]["view"]["requests"] <= r["steps"]["add"]["requests"] <= r["steps"]["view"]["requests"] + 2
    assert set(Shop.logins) == {"a@x", "b@x"} and r["user_pool"] == {"rows": 2, "peak_virtual_users": 2}


def test_failed_login_stops_the_iteration_and_is_visible(shop, tmp_path, monkeypatch):
    users_target(monkeypatch, tmp_path, [("a@x", "WRONG")])
    r = lm.run_locust(spec(FLOW, stages=[{"duration_seconds": 4, "target_tps": 1}]), shop, tmp_path)
    assert r["steps"]["login"]["failures"] == r["steps"]["login"]["requests"] > 0
    assert "add" not in r["steps"]  # dependent steps never ran
    assert r["sla"]["passed"] is False


def test_distributed_run_splits_users_between_workers_without_sharing_accounts(shop, tmp_path, monkeypatch):
    users_target(monkeypatch, tmp_path, [(f"u{i}@x", "ok") for i in range(4)])
    monkeypatch.setattr(lm, "USERS_PER_PROCESS", 2)  # 4 virtual users -> 2 worker processes
    monkeypatch.setattr(lm.os, "cpu_count", lambda: 8)
    sp = spec(FLOW, stages=[{"duration_seconds": 6, "target_tps": 4}], workers=4)
    r = lm.run_locust(sp, shop, tmp_path)
    assert r["generator"]["processes"] == 2 and r["generator"]["processes_wanted"] == 2
    assert r["failures"] == 0 and r["steps"]["add"]["requests"] > 4
    assert set(Shop.logins) == {f"u{i}@x" for i in range(4)}  # four different accounts, none used by two workers
    assert len(Shop.logins) == 4  # and each logged in exactly once


def test_stop_ends_master_and_every_worker(shop, tmp_path, monkeypatch):
    import time

    users_target(monkeypatch, tmp_path, [(f"u{i}@x", "ok") for i in range(4)])
    monkeypatch.setattr(lm, "USERS_PER_PROCESS", 2)
    monkeypatch.setattr(lm.os, "cpu_count", lambda: 8)
    sp = spec(FLOW, run_id="dist-stop", stages=[{"duration_seconds": 60, "target_tps": 4}], workers=4)
    done = {}

    def go():
        try:
            lm.run_locust(sp, shop, tmp_path)
        except Exception as e:
            done["e"] = e
        done["finished"] = True

    t = threading.Thread(target=go)
    t0 = time.time()
    t.start()
    for _ in range(100):
        if len(lm.PROCS.get("dist-stop", [])) == 3:  # master + 2 workers
            break
        time.sleep(0.1)
    procs = list(lm.PROCS["dist-stop"])
    time.sleep(4)
    assert lm.stop("dist-stop") is True
    t.join(timeout=40)
    assert done.get("finished") and time.time() - t0 < 55
    assert all(p.poll() is not None for p in procs)  # nothing left running
