import json

import pytest

from app import auth
from app.auth import Principal, hash_key, load_keys
from app.config import settings
from tests.integration.test_api import SPEC, c, make  # noqa: F401  (c is the shared fixture)
from tests.integration.test_jira_flow import GOOD, FakeLLM, hook


def person(name, *roles):
    return Principal(name, frozenset(roles), True)


PEOPLE = {"k-vera": person("vera", "viewer"), "k-omar": person("omar", "operator"), "k-anna": person("anna", "approver"),
          "k-pat": person("pat", "approver", "operator"), "k-root": person("root", "admin")}


@pytest.fixture
def team(monkeypatch):
    monkeypatch.setattr(auth, "KEYS", {hash_key(k): p for k, p in PEOPLE.items()})


def h(key):
    return {"X-API-Key": key}


def post(c, key, path, **body):
    return c.post(f"/api/v1/test-runs{path}", json=body, headers=h(key))


def code_of(c, key, method, path, **body):
    return c.request(method, f"/api/v1/test-runs{path}", json=body or None, headers=h(key)).status_code


@pytest.fixture
def quick_runner():
    from app.api.routes.test_runs import get_runner
    from app.main import app
    from tests.integration.test_api import fake_runner

    app.dependency_overrides[get_runner] = lambda: fake_runner
    yield
    app.dependency_overrides.clear()


def test_role_matrix(c, team, quick_runner):
    assert c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k-vera")).status_code == 403   # viewer cannot create
    assert c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k-anna")).status_code == 403   # approver cannot create
    assert c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k-omar")).status_code == 201   # operator can
    assert code_of(c, "k-omar", "POST", "/r1/approve-plan") == 403   # operator cannot approve
    assert code_of(c, "k-vera", "POST", "/r1/approve-plan") == 403
    assert code_of(c, "k-anna", "POST", "/r1/approve-plan") == 200   # approver can
    assert code_of(c, "k-omar", "POST", "/r1/approve-execution") == 403
    assert code_of(c, "k-anna", "POST", "/r1/approve-execution") == 200
    assert code_of(c, "k-anna", "POST", "/r1/start") == 403          # approver cannot start
    assert code_of(c, "k-vera", "POST", "/r1/cancel") == 403
    assert code_of(c, "k-omar", "POST", "/r1/start") == 202          # operator can
    assert code_of(c, "k-vera", "POST", "/stop-all") == 403 and code_of(c, "k-omar", "POST", "/stop-all") == 200


def test_every_role_can_read_and_an_admin_can_do_everything(c, team):
    c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k-root"))
    for key in PEOPLE:
        assert code_of(c, key, "GET", "") == 200 and code_of(c, key, "GET", "/r1") == 200
        assert c.get("/api/v1/jobs", headers=h(key)).status_code == 200 and c.get("/api/v1/targets", headers=h(key)).status_code == 200
    assert code_of(c, "k-root", "POST", "/r1/approve-plan") == 200 and code_of(c, "k-root", "POST", "/r1/cancel") == 200


def test_the_shared_key_and_unknown_keys_are_refused_once_personal_keys_are_on(c, team):
    assert code_of(c, "k", "GET", "") == 401  # "k" is the shared API_KEY in tests
    assert code_of(c, "nope", "GET", "") == 401 and c.get("/api/v1/test-runs").status_code == 401


def test_identity_comes_from_the_key_not_from_the_request(c, team):
    c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k-omar"))
    post(c, "k-anna", "/r1/approve-plan", approved_by="the-ceo")           # a spoofed name is ignored
    post(c, "k-anna", "/r1/approve-execution", approved_by="the-ceo")
    run = c.get("/api/v1/test-runs/r1", headers=h("k-vera")).json()
    assert run["approved_by"] == "anna"
    audit = c.get("/api/v1/test-runs/r1/audit", headers=h("k-vera")).json()
    assert [(a["actor"], a["action"]) for a in audit] == [("omar", "create"), ("anna", "approve-plan"), ("anna", "approve-execution")]
    assert "the-ceo" not in json.dumps(audit)


def test_the_shared_key_still_needs_a_name_and_keeps_working_without_personal_keys(c):
    c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k"))
    r = c.post("/api/v1/test-runs/r1/approve-plan", json={}, headers=h("k"))
    assert r.status_code == 422 and "approved_by is required" in r.json()["detail"]
    assert c.post("/api/v1/test-runs/r1/approve-plan", json={"approved_by": " mike "}, headers=h("k")).status_code == 200
    assert c.get("/api/v1/test-runs/r1/audit", headers=h("k")).json()[1]["actor"] == "mike"


def test_two_person_rule(c, team, monkeypatch):
    monkeypatch.setattr(settings, "REQUIRE_TWO_PERSON_APPROVAL", True)
    c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k-omar"))
    assert code_of(c, "k-pat", "POST", "/r1/approve-plan") == 200
    r = c.post("/api/v1/test-runs/r1/approve-execution", json={}, headers=h("k-pat"))
    assert r.status_code == 403 and "two-person" in r.json()["detail"]   # the same person
    assert code_of(c, "k-anna", "POST", "/r1/approve-execution") == 200    # someone else


def test_without_the_rule_one_person_may_approve_both(c, team):
    c.post("/api/v1/test-runs", json={"spec": SPEC}, headers=h("k-pat"))
    assert code_of(c, "k-pat", "POST", "/r1/approve-plan") == 200 and code_of(c, "k-pat", "POST", "/r1/approve-execution") == 200


def test_the_jira_webhook_does_not_use_these_keys(c, team):
    assert hook(c, FakeLLM(GOOD)).json()["status"] == "accepted"


def good_entry(**over):
    return {"anna": {"key_sha256": hash_key("x"), "roles": ["approver"], **over}}


@pytest.mark.parametrize("data, message", [
    ("not json", "cannot read"), ("{}", "expected a JSON object"), ("[]", "expected a JSON object"),
    ({"bad name!": good_entry()["anna"]}, "bad name"),
    (good_entry(key_sha256="the-actual-key"), "64 hex characters"),
    (good_entry(roles=[]), "roles must be a non-empty list"),
    (good_entry(roles=["superuser"]), "roles must be a non-empty list"),
    ({"anna": {"key_sha256": hash_key("x")}}, "exactly key_sha256 and roles"),
    ({**good_entry(), "bo": good_entry()["anna"]}, "same key"),
])
def test_a_bad_keys_file_stops_startup(tmp_path, data, message):
    f = tmp_path / "keys.json"
    f.write_text(data if isinstance(data, str) else json.dumps(data))
    with pytest.raises(ValueError, match=message):
        load_keys(str(f))


def test_a_generated_key_and_its_entry_work_together(tmp_path, capsys):
    auth._new_key("sam", "approver,operator")
    out = capsys.readouterr().out
    key = out.split("(shown once, give it to them): ")[1].split("\n")[0]
    entry = json.loads(out[out.index("{"):])
    assert key not in json.dumps(entry) and "key_sha256" in entry["sam"]  # the file never holds the key
    f = tmp_path / "k.json"
    f.write_text(json.dumps(entry))
    p = load_keys(str(f))[hash_key(key)]
    assert p.name == "sam" and p.has("approver") and p.has("operator") and p.has("viewer") and not p.has("admin")
    with pytest.raises(SystemExit):
        auth._new_key("sam", "wizard")
