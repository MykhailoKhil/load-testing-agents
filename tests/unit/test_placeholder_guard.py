import pytest

from app import main
from app.config import settings


class FakeEngine:
    def __init__(self, dialect):
        self.dialect = type("D", (), {"name": dialect})()


def run(monkeypatch, dialect, **values):
    import app.db.session as session

    monkeypatch.setattr(session, "engine", FakeEngine(dialect))
    for k, v in {"API_KEY": "x" * 40, "JIRA_WEBHOOK_SECRET": "y" * 40, "DATABASE_URL": "postgresql+psycopg://u:realpw@db/x", **values}.items():
        monkeypatch.setattr(settings, k, v)
    main.refuse_placeholder_secrets()


def test_real_secrets_start(monkeypatch):
    run(monkeypatch, "postgresql")


@pytest.mark.parametrize("name, value, word", [
    ("API_KEY", "change-me-long-random-string", "API_KEY"),
    ("JIRA_WEBHOOK_SECRET", "change-me-another-random-string", "JIRA_WEBHOOK_SECRET"),
    ("DATABASE_URL", "postgresql+psycopg://aipts:change-me-before-first-start@db/aipts", "POSTGRES_PASSWORD"),
])
def test_a_shared_server_refuses_the_example_secrets(monkeypatch, name, value, word):
    with pytest.raises(RuntimeError, match=word):
        run(monkeypatch, "postgresql", **{name: value})


def test_sqlite_demos_and_tests_are_exempt(monkeypatch):
    run(monkeypatch, "sqlite", API_KEY="change-me-long-random-string")
