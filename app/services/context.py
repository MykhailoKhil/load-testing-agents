import re

from app.config import settings
from app.integrations.confluence.client import ConfluenceClient, page_ids


def confluence_context(issue_text: str) -> tuple[str, list[str]]:
    """Text of Confluence pages linked from the issue, plus notes. Never raises: context is optional."""
    if not (settings.CONFLUENCE_BASE_URL and settings.CONFLUENCE_EMAIL and settings.CONFLUENCE_API_TOKEN):
        return "", []
    ids = page_ids(issue_text, settings.CONFLUENCE_BASE_URL)
    if not ids:
        return "", []
    client = ConfluenceClient(settings.CONFLUENCE_BASE_URL, settings.CONFLUENCE_EMAIL, settings.CONFLUENCE_API_TOKEN)
    parts, notes = [], []
    for pid in ids:
        try:
            title, text = client.get_page(pid)
            parts.append(f"## {title}\n{text}")
            notes.append(f"read Confluence page '{title}'")
        except Exception as e:
            notes.append(f"Confluence page {pid} not read ({type(e).__name__})")
    return "\n\n".join(parts), notes
