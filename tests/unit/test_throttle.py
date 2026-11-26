import pytest
from fastapi import HTTPException

from app.config import settings
from app.throttle import FailureThrottle, client_ip


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MAX_FAILURES", 3)
    monkeypatch.setattr(settings, "AUTH_WINDOW_SECONDS", 60)
    monkeypatch.setattr(settings, "AUTH_LOCKOUT_SECONDS", 120)


def test_locks_out_after_the_limit_and_says_for_how_long(small):
    clock = Clock()
    th = FailureThrottle(clock)
    th.failure("1.1.1.1"); th.failure("1.1.1.1")
    th.check("1.1.1.1")  # two failures: still allowed
    th.failure("1.1.1.1")
    with pytest.raises(HTTPException) as e:
        th.check("1.1.1.1")
    assert e.value.status_code == 429 and 100 <= int(e.value.headers["Retry-After"]) <= 121


def test_other_addresses_are_unaffected_and_the_lockout_ends(small):
    clock = Clock()
    th = FailureThrottle(clock)
    for _ in range(3):
        th.failure("1.1.1.1")
    th.check("2.2.2.2")
    clock.t += 121
    th.check("1.1.1.1")  # released
    th.failure("1.1.1.1")
    th.check("1.1.1.1")  # and the count started again from zero


def test_failures_spread_over_more_than_the_window_do_not_add_up(small):
    clock = Clock()
    th = FailureThrottle(clock)
    for _ in range(6):          # one failure every 40 s: at most two fall inside any 60 s window, the limit is 3
        th.failure("1.1.1.1")
        th.check("1.1.1.1")
        clock.t += 40


def test_memory_is_bounded(small, monkeypatch):
    import app.throttle as mod

    monkeypatch.setattr(mod, "MAX_TRACKED", 5)
    th = FailureThrottle(Clock())
    for i in range(50):
        th.failure(f"10.0.0.{i}")
    assert len(th._fails) <= 5


class Req:
    def __init__(self, host, xff=None):
        self.client = type("C", (), {"host": host})() if host else None
        self.headers = {"x-forwarded-for": xff} if xff else {}


def test_address_comes_from_the_connection_unless_the_proxy_header_is_trusted(monkeypatch):
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False)
    assert client_ip(Req("9.9.9.9", "6.6.6.6")) == "9.9.9.9"  # a forged header means nothing when not behind our proxy
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    assert client_ip(Req("172.18.0.2", "6.6.6.6, 203.0.113.7")) == "203.0.113.7"  # the last one is the one our proxy wrote
    assert client_ip(Req("172.18.0.2")) == "172.18.0.2" and client_ip(Req(None)) == "unknown"
