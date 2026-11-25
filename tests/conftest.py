"""Settings are read at import time, so set the test environment before any test module imports the app."""
import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["API_KEY"] = "k"
os.environ["JIRA_WEBHOOK_SECRET"] = "s"
os.environ["WORKER_MODE"] = "inline"  # jobs run right after the request; queue behaviour has its own tests
