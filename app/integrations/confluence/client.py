import html
import re
from urllib.parse import urlparse

import httpx

MAX_PAGE_CHARS = 8000
MAX_PAGES = 3
_URL = re.compile(r"https?://[^\s)\]>\"'<]+")
_PAGE_ID = re.compile(r"/pages/(\d+)")


def page_ids(text: str, base_url: str) -> list[str]:
    """Confluence page ids linked in `text`, only on the configured Confluence host (never a host from the text)."""
    host = urlparse(base_url).netloc.lower()
    ids: list[str] = []
    for url in _URL.findall(text):
        if urlparse(url).netloc.lower() == host and (m := _PAGE_ID.search(urlparse(url).path)):
            if m[1] not in ids:
                ids.append(m[1])
    return ids[:MAX_PAGES]


def to_text(storage_html: str) -> str:
    """Storage-format HTML to plain text. No tags survive, so a page cannot inject our prompt delimiters."""
    text = re.sub(r"<[^>]+>", " ", storage_html)
    text = html.unescape(text).replace("<", " ").replace(">", " ")
    return re.sub(r"\s+", " ", text).strip()[:MAX_PAGE_CHARS]


class ConfluenceClient:
    def __init__(self, base_url: str, email: str, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url.rstrip("/"), auth=(email, token), timeout=15, transport=transport)

    def get_page(self, page_id: str) -> tuple[str, str]:
        """(title, plain text). Read-only."""
        r = self._http.get(f"/wiki/rest/api/content/{page_id}", params={"expand": "body.storage"})
        r.raise_for_status()
        data = r.json()
        return data.get("title", ""), to_text(data["body"]["storage"]["value"])
