"""Settings are read at import time, so set the test environment before any test module imports the app."""
import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["API_KEY"] = "k"
os.environ["JIRA_WEBHOOK_SECRET"] = "s"
os.environ["ARTIFACTS_DIR"] = tempfile.mkdtemp(prefix="aipts-test-artifacts-")  # not the repo's artifacts/
os.environ["WORKER_MODE"] = "inline"  # jobs run right after the request; queue behaviour has its own tests


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_failure_throttle():
    """Failed-login counts are global state: one test's bad keys must not lock out the next test."""
    from app.throttle import THROTTLE

    THROTTLE.reset()
    yield
    THROTTLE.reset()
