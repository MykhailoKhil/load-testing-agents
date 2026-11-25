import logging
import threading

from app.config import settings
from app.db.session import SessionLocal
from app.integrations.jira.client import JiraClient
from app.redact import safe_error
from app.services.intake import register_issue

logger = logging.getLogger(__name__)


def configured() -> bool:
    return bool(settings.JIRA_POLL_SECONDS > 0 and settings.JIRA_BASE_URL and settings.JIRA_EMAIL and settings.JIRA_API_TOKEN)


def poll_once(client: JiraClient | None = None) -> dict:
    """Register every matching issue that has no run yet. Returns counts by outcome."""
    client = client or JiraClient(settings.JIRA_BASE_URL, settings.JIRA_EMAIL, settings.JIRA_API_TOKEN)
    counts: dict[str, int] = {}
    issues = client.search(settings.JIRA_POLL_JQL)
    with SessionLocal() as db:
        for issue in issues:
            status = register_issue(db, issue, "jira-poll")["status"]
            counts[status] = counts.get(status, 0) + 1
    return counts


class Poller:
    last_error: str | None = None

    def __init__(self):
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="jira-poller", daemon=True)

    def _loop(self):
        while not self._stop.is_set():
            try:
                counts = poll_once()
                if counts.get("accepted"):
                    logger.info("jira poll: %s", counts)
                self.last_error = None
            except Exception as e:  # Jira being down or the token expiring must not stop the loop
                self.last_error = safe_error(e, 300)
                logger.warning("jira poll failed: %s", self.last_error)
            self._stop.wait(max(5, settings.JIRA_POLL_SECONDS))

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)
