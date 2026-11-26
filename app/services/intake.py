"""Turn a Jira issue into a run and a planning job. Used by the webhook and by the poller."""
import re

from sqlalchemy.orm import Session

from app.db.models import AuditLog, TestRun
from app.services.jobs import enqueue

TRIGGER_LABEL = "performance-test"
_JIRA_KEY = re.compile(r"^[A-Z][A-Z0-9_]{1,19}-\d{1,9}$")  # becomes part of the run id, which becomes a directory name


def issue_text(fields: dict) -> str:
    return f"{fields.get('summary', '')}\n\n{fields.get('description') or ''}"


def register_issue(db: Session, issue: dict, source: str) -> dict:
    """{"status": "ignored" | "duplicate" | "accepted", "run_id"?}. One run per issue, so repeats are no-ops."""
    key, fields = issue.get("key"), issue.get("fields") or {}
    if not key or not _JIRA_KEY.match(str(key)) or TRIGGER_LABEL not in (fields.get("labels") or []):
        return {"status": "ignored"}
    run_id = f"perf-{key}"
    if db.get(TestRun, run_id):
        return {"status": "duplicate", "run_id": run_id}
    db.add(TestRun(id=run_id, jira_issue=key, status="created"))
    db.add(AuditLog(run_id=run_id, actor="jira", action=source))
    enqueue(db, "plan", run_id, {"issue_key": key, "text": issue_text(fields)})
    db.commit()  # run, audit entry and job together: a crash cannot leave a run nobody will plan
    return {"status": "accepted", "run_id": run_id}
