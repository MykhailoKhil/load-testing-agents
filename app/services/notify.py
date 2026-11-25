from app.config import settings
from app.integrations.jira.client import JiraClient


def notify_jira(issue_key: str | None, content: str | dict) -> bool:
    """Post `text` as a Jira comment. False if skipped. Raises on HTTP errors; callers must not let that break a run."""
    if not (issue_key and settings.JIRA_BASE_URL and settings.JIRA_EMAIL and settings.JIRA_API_TOKEN):
        return False
    JiraClient(settings.JIRA_BASE_URL, settings.JIRA_EMAIL, settings.JIRA_API_TOKEN).add_comment(issue_key, content)
    return True
