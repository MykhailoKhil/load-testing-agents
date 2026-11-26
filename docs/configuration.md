# Configuration reference

Everything is configured with environment variables, plus one JSON file for the services a test may hit.
Docker Compose loads an optional git-ignored `.env`; locally run `set -a; . ./.env; set +a` first.

## Core

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://aipts:aipts@localhost:5432/aipts` | SQLAlchemy URL. Postgres runs Alembic migrations at startup; SQLite (`sqlite:///x.db`) is for tests and quick runs |
| `API_KEY` | empty | Shared key for the `X-API-Key` header. Empty rejects every request |
| `API_KEYS_FILE` | empty | JSON of per-person keys and roles (see "Who may do what"). When set, the shared `API_KEY` stops working |
| `AUTH_MAX_FAILURES`, `AUTH_WINDOW_SECONDS`, `AUTH_LOCKOUT_SECONDS` | `10`, `300`, `600` | After 10 failed API keys or webhook signatures within 5 minutes an address is refused (429) for 10 minutes. In memory, per process |
| `TRUST_PROXY_HEADERS` | unset | `1` only behind your own reverse proxy that sets `X-Forwarded-For` to the real client (`deploy/nginx` does): the last entry is used as the address. Never set it when the API is reachable directly |
| `REQUIRE_TWO_PERSON_APPROVAL` | unset | `1`: the execution must be approved by someone other than who approved the plan |
| `JIRA_WEBHOOK_SECRET` | empty | HMAC secret of the Jira webhook (`X-Hub-Signature`). Empty rejects every webhook |
| `GIT_SHA` | asked of git | Version of the platform written into each run's `metadata.json` (the Docker image sets it at build time) |
| `DB_WAIT_SECONDS` | `60` | On startup, how long to wait for the database to accept connections before giving up |
| `ARTIFACTS_DIR` | `artifacts` | Where Locust CSV/HTML/logs and `report.md` are written |
| `APPROVAL_TTL_SECONDS` | `86400` | How long a plan or execution approval stays valid |
| `MAX_PARALLEL_RUNS` | `1` | Tests running at the same time |
| `MAX_TOTAL_TPS` | `5000` | Sum of peak TPS of all running tests |
| `WORKER_MODE` | `thread` | `thread` (in the API process), `external` (`python -m app.worker`), `inline` (tests) |
| `WORKER_POLL_SECONDS` | `1` | How often the worker looks for jobs |
| `JOB_MAX_ATTEMPTS` | `3` | Times a planning job is re-queued after restarts |

## Who may do what

With only `API_KEY`, everyone holding it can do everything and names themselves in `approved_by` (an unverified label).
With `API_KEYS_FILE` each person has their own key and roles, and **the audit log uses the person the key belongs to**
(a different `approved_by` in the request is ignored). Make a key and its file entry with
`python -m app.auth new-key anna approver,operator`: the key is shown once, the file stores only its SHA-256.

| Role | May |
|---|---|
| `viewer` | read runs, plans, reports, audit, jobs, targets (every role includes this) |
| `operator` | create runs, start, cancel, `stop-all`, set a baseline |
| `approver` | approve or reject plans and executions |
| `admin` | everything |

The Jira webhook uses its own HMAC secret, not these keys.

## Command line (`python -m app.cli`)

| Variable | Default | Meaning |
|---|---|---|
| `AIPTS_URL` | `http://localhost:8000` | Where the API runs |
| `AIPTS_API_KEY` | falls back to `API_KEY` | Sent as `X-API-Key` |

## LLM

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai` (also any OpenAI-compatible gateway such as OmniRoute) or `anthropic` |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | | Read by the OpenAI SDK. For a gateway set the base URL, e.g. `http://localhost:20128/v1` |
| `OPENAI_MODEL` | `gpt-4o` | Model name (a gateway may use names like `auto/best-chat`) |
| `ANTHROPIC_API_KEY` | | Read by the Anthropic SDK |
| `ANTHROPIC_MODEL` | `claude-sonnet-5-5` | |
| `FAKE_LLM` | unset | `1` returns canned answers, no key needed (demos) |
| `FAKE_SCENARIO` | unset | With `FAKE_LLM=1`, `1` returns the shop scenario instead of one endpoint |

## Integrations (each is off when any of its values is empty)

| Variable | Meaning |
|---|---|
| `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | Post comments on the Jira issue: plan ready, report, failures |
| `CONFLUENCE_BASE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN` | Read Confluence pages linked from the issue |
| `JIRA_POLL_SECONDS` | `0` (off) | Ask Jira for new issues every N seconds (min 5) instead of waiting for a webhook, which Jira Cloud cannot send to a laptop. Read-only, uses the `JIRA_*` credentials |
| `JIRA_POLL_JQL` | `labels = "performance-test" AND statusCategory != Done ORDER BY created DESC` | Which issues start a run |
| `PROMETHEUS_URL` | Infrastructure metrics and time series for each run |

## Where load tests run: local or Kubernetes

`EXECUTION_BACKEND=local` (default) runs Locust processes on the API host. `kubernetes` runs each test as a Job (one pod, the
same image as the API) in `K8S_NAMESPACE`, see [HOWTO.md](HOWTO.md) section 6.1 and `deploy/kubernetes/`.

| Variable | Default | Meaning |
|---|---|---|
| `EXECUTION_BACKEND` | `local` | `local` or `kubernetes` |
| `K8S_NAMESPACE` | `aipts-exec` | Where the Jobs, Secrets and pods live (apply `deploy/kubernetes/execution-namespace.yaml`) |
| `K8S_IMAGE` | `aipts:latest` | The image the pod runs: the API's own image, in a registry the cluster can pull |
| `K8S_IMAGE_PULL_POLICY` | `IfNotPresent` | `Never` for an image loaded into a local kind cluster |
| `K8S_KUBECONFIG`, `K8S_CONTEXT` | empty | How the API reaches the cluster; empty means in-cluster, else your default kubeconfig |
| `K8S_CPU`, `K8S_MEMORY` | `2`, `2Gi` | Limits and requests of the pod. Whole cores: they also cap the Locust processes (about 500 TPS each) |

## Targets: the services a test may hit

Set `TARGETS_FILE` to a JSON file (see `config/targets.example.json`); restart to reload. A bad file stops startup
with a message naming the target and the problem. Without the file one built-in target, `orders-api`, is configured
by `TARGET_ORDERS_API_*` variables (below).

Each target is a name (lower case letters, digits, `-`) with these settings; unknown keys are errors.

| Setting | Default | Meaning |
|---|---|---|
| `base_url` | required | `http(s)://host[:port][/path]`, no credentials. The plan never contains a host |
| `allowed_environments` | `["dev", "staging"]` | `prod` is rejected: not supported yet |
| `max_tps`, `max_duration_seconds`, `max_workers` | required | Hard limits; `max_tps` counts requests per second |
| `namespace`, `pod_regex` | `default`, `.*` | Where Prometheus finds the target's pods (labels only) |
| `auth_type` | `none` | `none`, `bearer` or `header` |
| `auth_env` | | The NAME of the environment variable that holds the secret, never the secret |
| `auth_header` | `Authorization` | Header name for `header` |
| `sandbox` | `false` | Payment-like steps are refused unless `true` |
| `users_file` | | CSV of TEST accounts (header row) for `{{user.column}}` |
| `openapi_url` | | OpenAPI JSON (URL or path): endpoints are checked and bodies drafted from it |

Built-in `orders-api` variables, used only without `TARGETS_FILE`: `TARGET_ORDERS_API_URL`,
`TARGET_ORDERS_API_MAX_TPS`, `TARGET_ORDERS_API_MAX_DURATION_SECONDS`, `TARGET_ORDERS_API_MAX_WORKERS`,
`TARGET_ORDERS_API_NAMESPACE`, `TARGET_ORDERS_API_POD_REGEX`, `TARGET_ORDERS_API_AUTH_TYPE`,
`TARGET_ORDERS_API_AUTH_ENV`, `TARGET_ORDERS_API_AUTH_HEADER`, `TARGET_ORDERS_API_SANDBOX` (`1`),
`TARGET_ORDERS_API_USERS_FILE`, `TARGET_ORDERS_API_OPENAPI_URL`. Environments are fixed to dev and staging.

## Set by the runner for the Locust processes (do not set yourself)

`SPEC_JSON` (the approved plan), `AUTH_HEADER_NAME` and `AUTH_HEADER_VALUE` (from the target's secret),
`USERS_FILE`, `WORKER_COUNT`, `OUT_DIR` (where the open-model counters are written).
For the Kubernetes pod (`app/execution/job_main.py`): `SPEC_JSON`, `TARGET_BASE_URL`, `AUTH_HEADER_NAME`, `AUTH_HEADER_VALUE`,
`USERS_FILE`, `USERS_ROWS`, `OUT_DIR_POD` (where the pod writes its files) and `AIPTS_MAX_PROCESSES` (the pod's CPU limit, which caps
Locust's processes because a container reports the host's core count).
