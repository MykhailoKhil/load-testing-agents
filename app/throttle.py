"""Slow down guessing of API keys and webhook signatures: after too many failures an address is locked out for a while.

shortcut: in memory and per process. Restarting clears it and several API processes would each count on their own;
the reverse proxy's rate limit (deploy/nginx) is the first line, this is the second.
"""
import threading
import time
from collections import deque

from fastapi import HTTPException, Request

from app.config import settings

MAX_TRACKED = 10_000  # bounds memory against many different addresses


def client_ip(request: Request) -> str:
    """The caller's address. Behind our own proxy (TRUST_PROXY_HEADERS=1) the LAST X-Forwarded-For entry is the one the proxy
    wrote; earlier entries can be forged by the caller and are ignored."""
    if settings.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded.strip():
            return forwarded.split(",")[-1].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


class FailureThrottle:
    def __init__(self, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._fails: dict[str, deque] = {}
        self._blocked: dict[str, float] = {}

    def reset(self) -> None:
        with self._lock:
            self._fails.clear()
            self._blocked.clear()

    def check(self, ip: str) -> None:
        """Raise 429 if this address is locked out."""
        with self._lock:
            until = self._blocked.get(ip)
            if until is None:
                return
            left = until - self._clock()
            if left <= 0:
                del self._blocked[ip]
                return
        raise HTTPException(429, "too many failed attempts, try again later", headers={"Retry-After": str(int(left) + 1)})

    def failure(self, ip: str) -> None:
        now = self._clock()
        with self._lock:
            if len(self._fails) >= MAX_TRACKED and ip not in self._fails:
                self._fails.pop(next(iter(self._fails)))  # forget the oldest tracked address
            dq = self._fails.setdefault(ip, deque())
            dq.append(now)
            while dq and now - dq[0] > settings.AUTH_WINDOW_SECONDS:
                dq.popleft()
            if len(dq) >= settings.AUTH_MAX_FAILURES:
                self._blocked[ip] = now + settings.AUTH_LOCKOUT_SECONDS
                dq.clear()


THROTTLE = FailureThrottle()
