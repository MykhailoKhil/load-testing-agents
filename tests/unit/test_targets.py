import json
from pathlib import Path

import pytest

from app.execution.policy import load_targets
from app.schemas.execution_spec import Environment

EXAMPLE = Path(__file__).parents[2] / "config" / "targets.example.json"


def write(tmp_path, data):
    f = tmp_path / "t.json"
    f.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return str(f)


OK = {"base_url": "https://a.example.com/", "max_tps": 10, "max_duration_seconds": 60, "max_workers": 2}


def test_the_example_file_loads_and_means_what_it_says():
    t = load_targets(str(EXAMPLE))
    o, c = t["orders-api"], t["catalog-api"]
    assert o.allowed_environments == frozenset({Environment.STAGING}) and o.sandbox and o.auth_type == "bearer"
    assert o.auth_env == "ORDERS_API_TOKEN" and o.users_file.endswith("orders-test-users.csv")
    assert c.auth_header == "X-Api-Key" and c.allowed_environments == frozenset({Environment.DEV, Environment.STAGING})


def test_without_a_file_the_builtin_orders_api_target_comes_from_env(monkeypatch):
    monkeypatch.setenv("TARGET_ORDERS_API_MAX_TPS", "77")
    t = load_targets(None)
    assert list(t) == ["orders-api"] and t["orders-api"].max_tps == 77


def test_defaults_and_trailing_slash(tmp_path):
    t = load_targets(write(tmp_path, {"svc": OK}))["svc"]
    assert t.base_url == "https://a.example.com" and t.auth_type == "none" and not t.sandbox  # safe defaults


@pytest.mark.parametrize("change, message", [
    ({"max_tpz": 5}, "max_tpz"),                                   # a typo must not silently drop a limit
    ({"max_tps": 0}, "max_tps"),
    ({"allowed_environments": ["staging", "prod"]}, "prod targets are not supported"),
    ({"allowed_environments": ["moon"]}, "allowed_environments"),
    ({"base_url": "ftp://x"}, "base_url"),
    ({"base_url": "https://user:pw@x.example.com"}, "base_url"),
    ({"base_url": "not a url"}, "base_url"),
    ({"auth_type": "bearer", "auth_env": "hunter2-the-actual-token"}, "NAME of an environment variable"),
    ({"auth_type": "bearer"}, "NAME of an environment variable"),
    ({"auth_type": "oauth"}, "auth_type"),
    ({"namespace": 'x"} or vector(1) #'}, "unsafe value"),
    ({"pod_regex": "a{b"}, "unsafe value"),
])
def test_a_bad_target_stops_startup_with_a_message_naming_it(tmp_path, change, message):
    with pytest.raises(ValueError, match=r"target 'svc'.*" + message.replace("(", r"\(")):
        load_targets(write(tmp_path, {"svc": {**OK, **change}}))


@pytest.mark.parametrize("content, message", [
    ("not json", "cannot read"), ("[]", "expected a JSON object"), ("{}", "expected a JSON object"),
    (json.dumps({"Bad_Name": OK}), "bad target name"),
])
def test_a_bad_file_stops_startup(tmp_path, content, message):
    with pytest.raises(ValueError, match=message):
        load_targets(write(tmp_path, content))
    with pytest.raises(ValueError, match="cannot read"):
        load_targets(str(tmp_path / "missing.json"))
