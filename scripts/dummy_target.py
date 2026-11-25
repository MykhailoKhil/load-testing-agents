"""Local demo target. API on :9000 (POST /api/orders?source=loadtest, Bearer demo-token, JSON body -> 201) and fake pod metrics on :9100/metrics.

The metrics use the same names Prometheus gets from cAdvisor/kube-state-metrics, labelled
namespace="staging" pod="orders-api-1", and grow with the requests served, so a load test
shows up in them. Usage: python scripts/dummy_target.py
"""
import csv
import os
import json
import threading
import uuid
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# 127.0.0.1 by default; DUMMY_HOST=0.0.0.0 lets a Docker container reach it (host.docker.internal)
HOST = os.getenv("DUMMY_HOST", "127.0.0.1")
lock = threading.Lock()
state = {"requests": 0}
START = time.time()
LABELS = 'namespace="staging",pod="orders-api-1",container="app"'


SEEN = set()
TOKEN = "demo-token"
# Shop flow state (POST /auth/login, POST /cart/items, GET /cart/{id}, POST /payments)
USERS = {r["email"]: r["password"] for r in csv.DictReader(open(Path(__file__).with_name("demo_users.csv")))}
TOKENS, CARTS, PAID_KEYS = {}, {}, set()


class Api(BaseHTTPRequestHandler):
    """Behaves like a real API: needs auth, a valid JSON body and query, and rejects duplicate customer ids."""

    def _reply(self, code, body=b"{}"):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def _user(self):
        auth = self.headers.get("Authorization", "")
        return TOKENS.get(auth[7:]) if auth.startswith("Bearer ") else None

    def _shop(self, path, raw):
        try:
            body = json.loads(raw)
        except ValueError:
            return self._reply(400, b'{"error": "bad json"}')
        if path == "/auth/login":
            if USERS.get(body.get("email")) != body.get("password"):
                return self._reply(401, b'{"error": "bad credentials"}')
            tok = f"tok-{uuid.uuid4().hex[:12]}"
            with lock:
                TOKENS[tok] = body["email"]
            return self._reply(200, json.dumps({"access_token": tok}).encode())
        user = self._user()
        if not user:
            return self._reply(401, b'{"error": "unauthorized"}')
        if path == "/cart/items":
            if not (isinstance(body.get("product_id"), str) and isinstance(body.get("qty"), int)):
                return self._reply(400, b'{"error": "need product_id (str), qty (int)"}')
            cid = f"cart-{uuid.uuid4().hex[:8]}"
            with lock:
                CARTS[cid] = user
            return self._reply(201, json.dumps({"cart": {"id": cid}}).encode())
        key = self.headers.get("Idempotency-Key")  # /payments
        if not key or CARTS.get(body.get("cart_id")) != user:
            return self._reply(403 if key else 400, b'{"error": "need Idempotency-Key and your own cart"}')
        with lock:
            dup = key in PAID_KEYS
            PAID_KEYS.add(key)
        self._reply(409 if dup else 201, b'{"status": "paid"}')

    def do_GET(self):
        with lock:
            state["requests"] += 1
        url = urlparse(self.path)
        if url.path.startswith("/cart/"):
            if not self._user():
                return self._reply(401)
            return self._reply(200 if CARTS.get(url.path[6:]) == self._user() else 404, b'{"items": []}')
        self._reply(404)

    def do_POST(self):
        with lock:
            state["requests"] += 1
        url = urlparse(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if url.path in ("/auth/login", "/cart/items", "/payments"):
            return self._shop(url.path, raw)
        if url.path != "/api/orders":
            return self._reply(404)
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._reply(401, b'{"error": "unauthorized"}')
        if parse_qs(url.query).get("source") != ["loadtest"]:
            return self._reply(400, b'{"error": "missing ?source=loadtest"}')
        try:
            body = json.loads(raw)
            ok = isinstance(body.get("customer_id"), str) and isinstance(body.get("quantity"), int)
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            return self._reply(400, b'{"error": "need customer_id (str) and quantity (int)"}')
        with lock:
            dup = body["customer_id"] in SEEN
            SEEN.add(body["customer_id"])
        if dup:
            return self._reply(409, b'{"error": "duplicate customer_id"}')
        self._reply(201, b'{"order_id": "1"}')

    def log_message(self, *a):
        pass


class Metrics(BaseHTTPRequestHandler):
    def do_GET(self):
        with lock:
            n = state["requests"]
        up = time.time() - START
        cpu = 0.05 * up + 0.01 * n          # idle burn + 10ms CPU per request
        periods = 10 * up                   # 10 CFS periods per second
        throttled = min(periods, 0.002 * n)  # more load -> more throttling
        body = (
            f"container_cpu_usage_seconds_total{{{LABELS}}} {cpu}\n"
            f"container_cpu_cfs_periods_total{{{LABELS}}} {periods}\n"
            f"container_cpu_cfs_throttled_periods_total{{{LABELS}}} {throttled}\n"
            f"container_memory_working_set_bytes{{{LABELS}}} {150e6 + 20e3 * n}\n"
            f"kube_pod_container_status_restarts_total{{{LABELS}}} 0\n"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


threading.Thread(target=ThreadingHTTPServer((HOST, 9100), Metrics).serve_forever, daemon=True).start()
ThreadingHTTPServer((HOST, 9000), Api).serve_forever()
