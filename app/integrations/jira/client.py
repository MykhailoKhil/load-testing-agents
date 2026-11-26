import httpx

MAX_COMMENT_CHARS = 30000  # Jira rejects comments over ~32k


class JiraClient:
    def __init__(self, base_url: str, email: str, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url.rstrip("/"), auth=(email, token), timeout=15, transport=transport)

    def add_comment(self, issue_key: str, body: str | dict) -> None:
        """A dict is an Atlassian Document Format document (API v3: headings, tables, panels). A string is plain text (v2)."""
        if isinstance(body, dict):
            r = self._http.post(f"/rest/api/3/issue/{issue_key}/comment", json={"body": body})
        else:
            r = self._http.post(f"/rest/api/2/issue/{issue_key}/comment", json={"body": body[:MAX_COMMENT_CHARS]})
        r.raise_for_status()

    def search(self, jql: str, limit: int = 50) -> list[dict]:
        """Issues matching `jql` with the fields planning needs. Read-only. (/search was removed from Jira Cloud.)"""
        r = self._http.get("/rest/api/2/search/jql", params={"jql": jql, "fields": "summary,description,labels", "maxResults": limit})
        r.raise_for_status()
        return r.json().get("issues", [])

    def get_issue(self, key: str) -> dict:
        """One issue with the fields planning needs. Read-only."""
        r = self._http.get(f"/rest/api/2/issue/{key}", params={"fields": "summary,description,labels"})
        r.raise_for_status()
        return r.json()
