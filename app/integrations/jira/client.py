import httpx

MAX_COMMENT_CHARS = 30000  # Jira rejects comments over ~32k


class JiraClient:
    def __init__(self, base_url: str, email: str, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url.rstrip("/"), auth=(email, token), timeout=15, transport=transport)

    def add_comment(self, issue_key: str, body: str) -> None:
        # REST v2 takes plain text; v3 would need the Atlassian Document Format.
        r = self._http.post(f"/rest/api/2/issue/{issue_key}/comment", json={"body": body[:MAX_COMMENT_CHARS]})
        r.raise_for_status()
