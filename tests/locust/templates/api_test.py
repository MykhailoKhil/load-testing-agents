"""Controlled Locust template. The runner passes the approved spec via env; AI never edits this file."""
import csv
import itertools
import json
import math
import os

from locust import FastHttpUser, LoadTestShape, constant_throughput, task

from app.execution.templating import get_path, render

SPEC = json.loads(os.environ["SPEC_JSON"])
STEPS = SPEC["steps"]
# Credentials come from the target registry via the runner, never from the plan.
AUTH = {os.environ["AUTH_HEADER_NAME"]: os.environ["AUTH_HEADER_VALUE"]} if os.getenv("AUTH_HEADER_NAME") else {}
# Test accounts: one row per virtual user, reused round-robin if there are fewer rows than users.
USERS = []
if os.getenv("USERS_FILE"):
    with open(os.environ["USERS_FILE"], newline="") as f:
        USERS = list(csv.DictReader(f))
_next_user = itertools.count()
# One virtual user runs one scenario iteration per second, so users == target TPS (iterations/s).
# shortcut: single process caps out well below 5000 requests/s; use distributed workers for big runs.
USER_RPS = 1


class ApiUser(FastHttpUser):
    wait_time = constant_throughput(USER_RPS)

    def on_start(self):
        self.user = USERS[next(_next_user) % len(USERS)] if USERS else {}
        self.vars, self.done_once = {}, set()

    @task
    def scenario(self):
        ctx = {"vars": self.vars, "user": self.user}
        for step in STEPS:
            if step["once"] and step["name"] in self.done_once:
                continue
            if not self._run(step, ctx):
                return  # later steps depend on this one: stop this iteration, retry next time
            if step["once"]:
                self.done_once.add(step["name"])

    def _run(self, step, ctx) -> bool:
        req = step["request"]
        try:
            path = render(step["path"], ctx)
            kwargs = {"headers": {**render(req["headers"], ctx), **AUTH}}
            if req["query"]:
                kwargs["params"] = render(req["query"], ctx)
            if req["body"] is not None:
                kwargs["json"] = render(req["body"], ctx)
        except (KeyError, ValueError) as e:  # e.g. a variable whose step failed: show it as a failure
            self.environment.events.request.fire(request_type=step["method"], name=step["name"], response_time=0,
                                                 response_length=0, response=None, context={}, exception=e)
            return False
        with self.client.request(step["method"], path, name=step["name"], catch_response=True, **kwargs) as r:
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


class StageShape(LoadTestShape):
    """Step through spec stages; each stage's target_tps becomes that many users."""

    def tick(self):
        t = self.get_run_time()
        for stage in SPEC["stages"]:
            if t < stage["duration_seconds"]:
                return math.ceil(stage["target_tps"] / USER_RPS), 100
            t -= stage["duration_seconds"]
        return None
