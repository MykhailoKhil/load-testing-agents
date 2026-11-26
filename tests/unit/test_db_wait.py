import pytest

from app.db import session


class FlakyEngine:
    def __init__(self, failures):
        self.failures, self.attempts = failures, 0

    def connect(self):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise ConnectionError("the database system is starting up")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_it_waits_for_a_database_that_is_still_starting(monkeypatch):
    eng = FlakyEngine(3)
    monkeypatch.setattr(session, "engine", eng)
    slept = []
    session.wait_for_db(60, sleep=slept.append)
    assert eng.attempts == 4 and slept == [2, 2, 2]


def test_it_gives_up_after_the_wait_with_the_real_error(monkeypatch):
    monkeypatch.setattr(session, "engine", FlakyEngine(10**6))
    t = {"now": 0.0}

    def clock():
        t["now"] += 10
        return t["now"]

    with pytest.raises(ConnectionError, match="starting up"):
        session.wait_for_db(25, sleep=lambda s: None, clock=clock)
