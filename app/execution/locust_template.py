"""Controlled Locust template. The runner passes the approved spec via env; AI never edits this file."""
import csv
import itertools
import json
import os
import time
from pathlib import Path

import gevent
from locust import FastHttpUser, LoadTestShape, constant_throughput, events, task

from app.execution.profiles import tps_at, users_at
from app.execution.templating import get_path, render

SPEC = json.loads(os.environ["SPEC_JSON"])
STEPS, STAGES, MODEL = SPEC["steps"], SPEC["stages"], SPEC.get("model", "closed")
# Credentials come from the target registry via the runner, never from the plan.
AUTH = {os.environ["AUTH_HEADER_NAME"]: os.environ["AUTH_HEADER_VALUE"]} if os.getenv("AUTH_HEADER_NAME") else {}
# Test accounts: one row per virtual user / arrival, reused round-robin if there are fewer rows than needed.
USERS = []
if os.getenv("USERS_FILE"):
    with open(os.environ["USERS_FILE"], newline="") as f:
        USERS = list(csv.DictReader(f))
WORKER_COUNT = int(os.getenv("WORKER_COUNT", "1"))
_next_user = None  # set on first use: worker k of n takes rows k, k+n, k+2n ... so workers never share an account
# Closed model: one virtual user runs one scenario iteration per second, so users == target TPS (iterations/s).
# shortcut: single process caps out well below 5000 requests/s; use distributed workers for big runs.
USER_RPS = 1


def _rows(environment):
    global _next_user
    if _next_user is None:
        index = max(0, getattr(environment.runner, "worker_index", 0) or 0)
        _next_user = itertools.count(index, WORKER_COUNT)
    return lambda: USERS[next(_next_user) % len(USERS)] if USERS else {}


class Flow:
    """The state of one virtual user (closed model) or of one arrival (open model)."""

    def __init__(self, user_row):
        self.user, self.vars, self.done_once = user_row, {}, set()

    def run(self, http_user):
        ctx = {"vars": self.vars, "user": self.user}
        for step in STEPS:
            if step["once"] and step["name"] in self.done_once:
                continue
            if not self._step(http_user, step, ctx):
                return  # later steps depend on this one: stop this iteration
            if step["once"]:
                self.done_once.add(step["name"])

    def _step(self, http_user, step, ctx) -> bool:
        req = step["request"]
        try:
            path = render(step["path"], ctx)
            kwargs = {"headers": {**render(req["headers"], ctx), **AUTH}}
            if req["query"]:
                kwargs["params"] = render(req["query"], ctx)
            if req["body"] is not None:
                kwargs["json"] = render(req["body"], ctx)
        except (KeyError, ValueError) as e:  # e.g. a variable whose step failed: show it as a failure
            http_user.environment.events.request.fire(request_type=step["method"], name=step["name"], response_time=0,
                                                      response_length=0, response=None, context={}, exception=e)
            return False
        with http_user.client.request(step["method"], path, name=step["name"], catch_response=True, **kwargs) as r:
            ok = r.status_code in step["expect_status"] if step["expect_status"] else r.status_code < 400
            if not ok:
                r.failure(f"status {r.status_code}")
                return False
            if step["extract"]:
                try:
                    data = json.loads(r.text)
                    found = {name: get_path(data, path) for name, path in step["extract"].items()}
                except (ValueError, KeyError) as e:
                    r.failure(f"extract failed: {e}")
                    return False
                self.vars.update(found)
        return True


if MODEL == "closed":

    class ApiUser(FastHttpUser):
        wait_time = constant_throughput(USER_RPS)

        def on_start(self):
            self.flow = Flow(_rows(self.environment)())

        @task
        def scenario(self):
            self.flow.run(self)

else:
    # Open model: iterations START on a schedule at the planned rate, whatever the target does. If it slows
    # down, requests pile up (in flight) instead of the load easing off, as with real independent clients.
    STATS = {"scheduled": 0, "dropped": 0, "resynced": 0, "max_in_flight": 0}
    PEAK = max(s["target_tps"] for s in STAGES)
    MAX_IN_FLIGHT = max(100, 5 * PEAK) // WORKER_COUNT or 1  # a memory guard; arrivals over it are counted as dropped

    class OpenUser(FastHttpUser):
        concurrency = 1000  # connection pool: many requests may be in flight at once
        connection_timeout = 10.0
        network_timeout = 30.0

        def on_start(self):
            self.next_row = _rows(self.environment)

        def _iteration(self):
            Flow(self.next_row()).run(self)

        @task
        def arrivals(self):
            started = time.monotonic()
            next_at, in_flight = started, set()
            while True:
                rate = tps_at(STAGES, time.monotonic() - started)
                if rate is None:
                    break
                rate /= WORKER_COUNT  # each worker process generates its share
                now = time.monotonic()
                due = next_at + 1.0 / rate
                if due - now > 0.5:  # a very low rate (the start of a ramp): look again soon, the rate is changing
                    gevent.sleep(0.5)
                    continue
                if due > now:
                    gevent.sleep(due - now)
                elif now - due > 1.0:  # far behind (the process stalled): do not fire a burst to catch up
                    due, STATS["resynced"] = now, STATS["resynced"] + 1
                next_at = due
                STATS["scheduled"] += 1
                if len(in_flight) >= MAX_IN_FLIGHT:
                    STATS["dropped"] += 1
                    continue
                g = gevent.spawn(self._iteration)
                in_flight.add(g)
                g.link(in_flight.discard)
                STATS["max_in_flight"] = max(STATS["max_in_flight"], len(in_flight))
            gevent.joinall(list(in_flight), timeout=10)

    @events.quitting.add_listener
    def _write_counters(environment, **kw):
        if os.getenv("OUT_DIR") and STATS["scheduled"]:
            Path(os.environ["OUT_DIR"], f"open_model-{os.getpid()}.json").write_text(json.dumps(STATS))


class StageShape(LoadTestShape):
    """Follow the spec stages (steps or ramps). Closed model: the wanted TPS becomes that many users.
    Open model: one arrival generator per worker process, which holds the rate itself."""

    def tick(self):
        if MODEL == "open":
            return None if tps_at(STAGES, self.get_run_time()) is None else (WORKER_COUNT, 100)
        users = users_at(STAGES, self.get_run_time(), USER_RPS)
        return None if users is None else (users, 100)
