"""Send a signed fake Jira webhook. Usage: JIRA_WEBHOOK_SECRET=s [AIPTS_URL=http://host:8000] python scripts/fake_jira.py [KEY]"""
import hashlib
import hmac
import json
import os
import sys
import urllib.request

key = sys.argv[1] if len(sys.argv) > 1 else "PERF-1"
body = json.dumps({"issue": {"key": key, "fields": {
    "labels": ["performance-test"],
    "summary": "Test POST /api/orders",
    "description": "Expected load 1000 TPS. P95 below 300 ms. Service: orders-api.",
}}}).encode()
sig = "sha256=" + hmac.new(os.environ["JIRA_WEBHOOK_SECRET"].encode(), body, hashlib.sha256).hexdigest()
req = urllib.request.Request(os.getenv("AIPTS_URL", "http://localhost:8000").rstrip("/") + "/api/v1/webhooks/jira", body,
                             {"X-Hub-Signature": sig, "Content-Type": "application/json"})
print(urllib.request.urlopen(req).read().decode())
