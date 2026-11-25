import httpx
import pytest

from app.config import settings
from app.db import session as dbs
from app.db.models import Base, Job, TestRun
from app.integrations.jira.client import JiraClient
from app.services import jira_poll


def issue(key, labels=("performance-test",), summary="s", description="Test POST /x"):
    return {"key": key, "fields": {"labels": list(labels), "summary": summary, "description": description}}


def client(handler):
    return JiraClient("https://j.example.com", "e", "t", transport=httpx.MockTransport(handler))


@pytest.fixture
def db(tmp_path):
    from sqlalchemy import create_engine

    eng = create_engine(f"sqlite:///{tmp_path}/p.db")
    Base.metadata.create_all(eng)
    old = dbs.SessionLocal.kw["bind"]
    dbs.SessionLocal.configure(bind=eng)
    yield eng
    dbs.SessionLocal.configure(bind=old)


def test_search_asks_the_jql_endpoint_and_returns_issues():
    seen = {}

    def handler(req):
        seen["path"], seen["jql"], seen["fields"] = req.url.path, req.url.params["jql"], req.url.params["fields"]
        return httpx.Response(200, json={"issues": [issue("PERF-1")], "isLast": True})

    out = client(handler).search('labels = "x"')
    assert seen["path"] == "/rest/api/2/search/jql" and seen["jql"] == 'labels = "x"' and "description" in seen["fields"]
    assert out[0]["key"] == "PERF-1"


def test_poll_registers_new_issues_once_and_ignores_the_rest(db):
    issues = [issue("PERF-1"), issue("PERF-2"), issue("OTHER-3", labels=("bug",)), issue("../../x"), issue("perf-lower")]
    c = client(lambda r: httpx.Response(200, json={"issues": issues}))
    assert jira_poll.poll_once(c) == {"accepted": 2, "ignored": 3}
    assert jira_poll.poll_once(c) == {"duplicate": 2, "ignored": 3}  # nothing planned twice
    with dbs.SessionLocal() as s:
        assert sorted(r.id for r in s.query(TestRun).all()) == ["perf-PERF-1", "perf-PERF-2"]
        jobs = s.query(Job).all()
        assert len(jobs) == 2 and all(j.kind == "plan" and j.status == "queued" for j in jobs)
        assert "Test POST /x" in jobs[0].payload["text"]
        assert {r.jira_issue for r in s.query(TestRun).all()} == {"PERF-1", "PERF-2"}


def test_the_poller_survives_jira_errors_and_a_bad_token_is_not_stored(db, monkeypatch):
    monkeypatch.setattr(settings, "JIRA_POLL_SECONDS", 5)
    monkeypatch.setattr(settings, "JIRA_API_TOKEN", "ATATT-the-real-token-value")
    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise httpx.HTTPStatusError("401 for token ATATT-the-real-token-value", request=None, response=None)

    monkeypatch.setattr(jira_poll, "poll_once", boom)
    p = jira_poll.Poller()
    p._loop_once = None
    p.start()
    import time

    for _ in range(50):
        if p.last_error:
            break
        time.sleep(0.05)
    p.stop()
    assert calls["n"] >= 1 and p.last_error and "ATATT-the-real" not in p.last_error  # it kept running and hid the token


def test_polling_is_off_unless_configured(monkeypatch):
    for k, v in (("JIRA_POLL_SECONDS", 0), ("JIRA_BASE_URL", "https://j"), ("JIRA_EMAIL", "e"), ("JIRA_API_TOKEN", "t")):
        monkeypatch.setattr(settings, k, v)
    assert not jira_poll.configured()
    monkeypatch.setattr(settings, "JIRA_POLL_SECONDS", 30)
    assert jira_poll.configured()
    monkeypatch.setattr(settings, "JIRA_API_TOKEN", "")
    assert not jira_poll.configured()
