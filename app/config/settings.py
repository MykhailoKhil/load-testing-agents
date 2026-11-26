import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://aipts:aipts@localhost:5432/aipts")
# Shared API key for the control plane. Empty means every request is rejected (fail closed).
API_KEY = os.getenv("API_KEY", "")
# HMAC secret configured on the Jira webhook. Empty means every webhook is rejected (fail closed).
JIRA_WEBHOOK_SECRET = os.getenv("JIRA_WEBHOOK_SECRET", "")
# Set FAKE_LLM=1 to use canned LLM answers (local demo only, never in a shared environment).
FAKE_LLM = os.getenv("FAKE_LLM") == "1"
# openai (also OmniRoute / any OpenAI-compatible gateway via OPENAI_BASE_URL) or anthropic
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "openai")
# Where run artifacts (locust CSV/HTML/log) are written.
ARTIFACTS_DIR = os.getenv("ARTIFACTS_DIR", "artifacts")
# Prometheus base URL. Empty means infrastructure metrics are skipped.
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "")
# Global safety budget across concurrently running tests.
MAX_PARALLEL_RUNS = int(os.getenv("MAX_PARALLEL_RUNS", "1"))
MAX_TOTAL_TPS = int(os.getenv("MAX_TOTAL_TPS", "5000"))
# Jira REST access for posting comments back. Any empty value disables notifications.
JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "")  # e.g. https://yourco.atlassian.net
JIRA_EMAIL = os.getenv("JIRA_EMAIL", "")
JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN", "")
# How long a plan/execution approval stays valid.
APPROVAL_TTL_SECONDS = int(os.getenv("APPROVAL_TTL_SECONDS", "86400"))
# Confluence (read-only) for pages linked from a Jira issue. Any empty value disables it.
CONFLUENCE_BASE_URL = os.getenv("CONFLUENCE_BASE_URL", "")  # e.g. https://yourco.atlassian.net
CONFLUENCE_EMAIL = os.getenv("CONFLUENCE_EMAIL", "")
CONFLUENCE_API_TOKEN = os.getenv("CONFLUENCE_API_TOKEN", "")
# Who runs queued jobs: "thread" = a worker thread inside the API process (default), "inline" = right after
# the request (tests), "external" = a separate `python -m app.worker` process.
WORKER_MODE = os.getenv("WORKER_MODE", "thread")
WORKER_POLL_SECONDS = float(os.getenv("WORKER_POLL_SECONDS", "1"))
JOB_MAX_ATTEMPTS = int(os.getenv("JOB_MAX_ATTEMPTS", "3"))
# JSON file of per-person API keys and roles (see app/auth.py). When set, the shared API_KEY stops working.
API_KEYS_FILE = os.getenv("API_KEYS_FILE", "")
# When "1", whoever approves the execution must be a different person than who approved the plan.
REQUIRE_TWO_PERSON_APPROVAL = os.getenv("REQUIRE_TWO_PERSON_APPROVAL") == "1"
# Jira Cloud cannot call a webhook on your laptop. With JIRA_POLL_SECONDS > 0 the API asks Jira for new issues
# instead (read-only, same JIRA_* credentials). 0 = off.
JIRA_POLL_SECONDS = int(os.getenv("JIRA_POLL_SECONDS", "0"))
JIRA_POLL_JQL = os.getenv("JIRA_POLL_JQL", 'labels = "performance-test" AND statusCategory != Done ORDER BY created DESC')
# Failed API key / webhook signature attempts: after AUTH_MAX_FAILURES within AUTH_WINDOW_SECONDS an address is
# refused (429) for AUTH_LOCKOUT_SECONDS. In memory, per process.
AUTH_MAX_FAILURES = int(os.getenv("AUTH_MAX_FAILURES", "10"))
AUTH_WINDOW_SECONDS = int(os.getenv("AUTH_WINDOW_SECONDS", "300"))
AUTH_LOCKOUT_SECONDS = int(os.getenv("AUTH_LOCKOUT_SECONDS", "600"))
# "1" only when the API sits behind YOUR reverse proxy that sets X-Forwarded-For to the real client address
# (deploy/nginx does). Never set it when the API is reachable directly: the caller could then pick its own address.
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS") == "1"
# Where load tests run: "local" (Locust processes on the API host) or "kubernetes" (one Job pod per run, see deploy/kubernetes).
EXECUTION_BACKEND = os.getenv("EXECUTION_BACKEND", "local")
K8S_NAMESPACE = os.getenv("K8S_NAMESPACE", "aipts-exec")
K8S_IMAGE = os.getenv("K8S_IMAGE", "aipts:latest")                  # the same image as the API
K8S_IMAGE_PULL_POLICY = os.getenv("K8S_IMAGE_PULL_POLICY", "IfNotPresent")
K8S_KUBECONFIG = os.getenv("K8S_KUBECONFIG", "")                     # empty: in-cluster, else the default kubeconfig
K8S_CONTEXT = os.getenv("K8S_CONTEXT", "")
K8S_CPU = os.getenv("K8S_CPU", "2")                                  # CPU limit of the pod: whole cores, it caps the Locust processes
K8S_MEMORY = os.getenv("K8S_MEMORY", "2Gi")
# On startup wait this long for the database to accept connections (it may still be starting).
DB_WAIT_SECONDS = int(os.getenv("DB_WAIT_SECONDS", "60"))
