import json

import httpx
import pytest

from app.integrations.jira.client import MAX_COMMENT_CHARS, JiraClient
from app.services import notify


def test_add_comment_request_shape():
    seen = {}

    def handler(req):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers["authorization"], json.loads(req.content)
        return httpx.Response(201, json={})

    JiraClient("https://j.example.com/", "me@x.io", "tok", transport=httpx.MockTransport(handler)).add_comment("PERF-1", "hi")
    assert seen["url"] == "https://j.example.com/rest/api/2/issue/PERF-1/comment"
    assert seen["auth"].startswith("Basic ") and seen["body"] == {"body": "hi"}


def test_long_comment_is_truncated_and_http_errors_raise():
    sent = []

    def handler(req):
        sent.append(json.loads(req.content)["body"])
        return httpx.Response(201)

    JiraClient("https://j", "e", "t", transport=httpx.MockTransport(handler)).add_comment("K-1", "x" * 99999)
    assert len(sent[0]) == MAX_COMMENT_CHARS
    with pytest.raises(httpx.HTTPStatusError):
        JiraClient("https://j", "e", "t", transport=httpx.MockTransport(lambda r: httpx.Response(403))).add_comment("K-1", "x")


def test_notify_skipped_when_unconfigured(monkeypatch):
    for k in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.setattr(notify.settings, k, "")
    assert notify.notify_jira("PERF-1", "x") is False
    monkeypatch.setattr(notify.settings, "JIRA_BASE_URL", "https://j")
    monkeypatch.setattr(notify.settings, "JIRA_EMAIL", "e")
    monkeypatch.setattr(notify.settings, "JIRA_API_TOKEN", "t")
    assert notify.notify_jira(None, "x") is False  # no issue key, nothing to comment on


def test_get_issue_request_shape():
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json={"key": "K-1", "fields": {"summary": "s"}})

    out = JiraClient("https://j.example.com", "e", "t", transport=httpx.MockTransport(handler)).get_issue("K-1")
    assert out["fields"]["summary"] == "s"
    assert seen["url"].startswith("https://j.example.com/rest/api/2/issue/K-1?")
