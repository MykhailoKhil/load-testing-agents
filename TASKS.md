# Implementation Tasks

First success criterion (met locally and on a real Jira Cloud site): one Jira task goes through the full cycle to an automatically created performance report, with no hand-written test scenario.


## What is left (prioritized) - updated 2026-11-25

Everything below runs locally and is covered by tests (299) and CI. What follows is what stands between this and use by other people on a real system.

### Must do first
- [x] **Detailed HOWTO with step-by-step deployment and usage** (`docs/HOWTO.md`, linked from the README): demo, configuration of a real service, keys and roles, Jira, Docker Compose deployment (backup, restore, upgrade, rollback), a worked Jira issue, reading a report, operations, troubleshooting table, security checklist. Commands were run on a clean clone; the demo, Compose start, backup/restore and the placeholder-secret guard are verified. **Still to verify and then update the HOWTO:** a Linux server (only Docker Desktop on macOS was used), a real Jira webhook, the Caddy/nginx proxy examples, the Prometheus alert and scrape-header examples, Confluence, the Anthropic provider. Later: a Ukrainian version.
- [x] Dependencies pinned with hashes (`requirements*.lock`, `scripts/lock.sh`), image and CI install only from them, weekly `pip-audit` workflow, Dependabot for Actions and Docker, a CI job that builds and starts the image. Open: pin Actions by commit and the base image by digest, auto-update Python packages.
- [x] HTTPS proxy (nginx, TLS, redirect, 10 req/s per address, 2 MB bodies, real client address) and failed-key lockout in the app (10 failures, 10 minutes); both verified on a running stack. Open: Let's Encrypt automation, per-key limits, lockout alerts, Caddy example untested.
- [ ] First run on a **real staging service** (real auth, real data shape, real limits) and write down what was wrong, then calibrate the thresholds that are guesses today (throttling, saturation, regression, plan review, breakpoint windows).

### Should do next
- [~] Kubernetes runner: **done and verified on a local kind cluster** (a Job per run, a Secret owned by the Job, non-root/read-only/no-token pod, quota, limits, NetworkPolicy and RBAC manifests, cancel deletes the Job, artifacts and metadata back, cleanup). Also done and verified on kind: the API itself inside the cluster (`deploy/kubernetes/api.yaml`, `postgres-dev.yaml`, cross-namespace RBAC checked verb by verb). Open: a real managed cluster and registry, Ingress with TLS, a PersistentVolumeClaim for artifacts, several pods per test (Locust master/workers across pods), NetworkPolicy enforcement check, image digest in `metadata.json`, artifacts to S3/Spaces. Terraform stays deferred.
- [x] Replan: `POST /test-runs/{id}/replan` and `python -m app.cli replan` re-read the issue and plan again, dropping approvals (before the test starts)
- [ ] Jira: a real webhook (needs a public URL), issue status transitions, update one comment in place instead of adding new ones, Confluence check on a site that has it, publishing the report to Confluence.
- [ ] Real evaluation set: 30-50 cases from real Jira issues, RCA accuracy, run it in CI against a model with a pass-rate gate.
- [ ] RCA that queries metrics itself (whitelisted tools), database and connection-pool metrics, a separate findings table and the remaining tables (`services`, `agent_runs`, `test_artifacts`...).
- [~] CI: lint done (ruff: pyflakes + bugbear, CI job `lint`), container build done. Open: type check, image scan, publish the image.
- [ ] Reliability: retry of failed runs, auto-abort on live error-rate or resource thresholds, leases for several workers, alert rules and a dashboard for the platform's own metrics.
- [ ] Auth: SSO, key expiry and rotation, per-service permissions, an audit entry for every agent step, rate limiting in the app.
- [ ] Load shapes and scenarios: OAuth refresh, 2FA, request signing, branching and weighted scenarios, YAML OpenAPI, data files for more than accounts, multi-machine workers.
- [ ] Production-test policy with its own explicit approval (today `prod` is refused).

### Housekeeping
- [ ] Delete the test issue KAN-4 and the older, badly formatted AIPTS comments on it (they are only test output).
- [ ] The Atlassian API token `aipts-local` expires on 2027-02-23: rotate it; decide where long-lived secrets will live (a vault) instead of `.env`.
- [ ] Retention: how long to keep artifacts and runs, and a clean-up command.
- [ ] Backups and restore test for the database.
- [~] Repo hygiene: Makefile (`make test`, `make lint`, `make demo`) and lock files done. Open: `CONTRIBUTING`, pre-commit.
- [ ] Later: Performance Knowledge Base (past findings feed the analyst), separate execution cluster.

## Phase 1 - Foundation (week 1)
- [x] Monorepo skeleton, `pyproject.toml`, Dockerfile, `docker-compose.yaml` (lock file + Makefile still open)
- [x] FastAPI app, settings, API-key authentication
- [x] PostgreSQL schema via Alembic migrations (`app/db/migrations`, run at startup on non-SQLite; an old create_all database is adopted by stamping; a test fails if models and migrations drift). Verified on Postgres 16, fresh and adopted. Still open: `services`, `test_plans`, `test_executions`, `test_metrics`, `agent_runs`, `test_artifacts`, `performance_findings` tables
- [x] Job queue in the database (no Redis/Celery): planning and test runs are jobs, claimed with SKIP LOCKED, run by a worker thread or `python -m app.worker`, recovered after a restart (planning is re-queued, a load test is never silently repeated). Verified on Postgres by killing the API mid-test. Open: leases for several workers, retry/backoff for runs
- [x] Test Run API: create, get, plan
- [x] `TestRunSpec` + Pydantic schemas, execution policy (`validate_execution_policy`) with per-environment/per-target limits (`app/schemas/execution_spec.py`, `app/execution/policy.py`, 8 unit tests)
- [x] Approval API (approve-plan, approve-execution, reject, cancel), bound to spec fingerprint (approval expiry via `APPROVAL_TTL_SECONDS`, default 24h; approvals also bound to the Locust template hash)
- **Done when:** Control Plane runs locally and policy rejects out-of-limit specs (unit tests).

## Phase 2 - AI agents (week 2)
- [x] OpenAI client with structured output + Pydantic validation (`app/ai/client.py`; verified through OmniRoute, Anthropic provider untested)
- [x] Jira webhook endpoint (HMAC signature, one run per issue, label filter), Jira REST client, poller (see the Jira section)
- [x] Requirements Agent (reports missing info)
- [x] Test Designer Agent (Test Plan)
- [x] LangGraph graph + `PerformanceState` (Requirements -> Designer); PostgreSQL checkpointer + `interrupt()` still open
- [x] Post the plan and what to approve to Jira (comment with the CLI commands)
- **Done when:** Jira task -> AI Test Plan -> approval, workflow survives a service restart.

## Phase 3 - Execution (week 3)
- [ ] Script Generator (Locust from controlled templates, committed to Git)
- [x] Plan reviewer: static, advisory checks stored on the run and posted to Jira (warm-up, peak hold, duplicate data, idempotency, which data changes...). Code, not an LLM; there are no generated scripts to review
- [x] Workload adapter: spec stages -> Locust `LoadShape` (step stages only; users == TPS at 1 rps/user); ramp, sine and spike profiles done (`app/execution/profiles.py`); open arrival model done (`model: "open"`); Locust master + local worker processes (up to one per core) done, multi-machine workers on Kubernetes still open
- [~] Execution API: `/start` + `/results` with a local Locust subprocess runner (`app/execution/locust.py`); Kubernetes Job + master/workers still open
- [ ] Execution namespace isolation (ResourceQuota, LimitRange, NetworkPolicy, node pool)
- [~] Artifacts: stats/failures CSV, report.html, report.md and metadata.json (spec fingerprint, script hash, platform git sha, versions, approvers) written locally; upload to Spaces/S3 and container image digest still open
- [x] Execution approval gate + `/start` re-validation, max parallel runs, global TPS budget, cancel of a running test, `/stop-all` (auto-abort on live thresholds and cross-process stop still open)
- **Done when:** approved plan runs on staging and artifacts are stored.

## Phase 4 - Observability (week 4)
- [x] Prometheus client + whitelisted queries (`app/monitoring/prometheus.py`; tested with a mocked Prometheus only, verify metric names/labels in your cluster; DB/pool metrics still open)
- [~] Metrics aggregation: one summary per run stored in `result.infrastructure`; problem-interval time series still open
- [x] Baseline storage, `/set-baseline` and `/baselines/{service}`
- [x] Regression detection in plain Python (only runs with the same workload are compared; app version/config/data checks still open)
- [x] SLA validation in plain Python
- [~] Load-generator saturation: CPU sampling, slow-iteration check, report warning (network and dropped-iteration counts still open)
- **Done when:** a run produces a metrics summary and regression verdict vs baseline.

## Phase 5 - AI analysis (week 5)
- [x] Deterministic hypothesis rules (`app/analysis/rules.py`)
- [x] Breaking-point detection from the per-second history (first sustained p95 or error breach, best sustained rps)
- [x] Infrastructure time series + correlation with the latency breach (what moved, by how much, r vs p95)
- [~] Analyst Agent: LLM explains code-computed findings (no tool calling, no invented findings); RCA with metric tools still open
- [x] Report: Markdown report built by code + `/report` endpoint + artifacts file + Jira comments (Atlassian Document Format) for plan-ready, report and failures, checked on a real Jira Cloud site; Confluence page and Slack still open
- [~] Findings stored inside `result.findings` (separate table still open)
- **Done when:** the full Jira -> report cycle works on staging.

## Phase 6 - Production readiness (week 6)
- [~] RBAC: per-person hashed keys, roles, identity from the key, optional two-person approval (audit log existed). Open: SSO, key expiry/rotation, per-service permissions, an audit entry for every agent step
- [~] Recovery after restarts (queue) and platform metrics (`/api/v1/metrics`); retry of failed runs, alert rules, dashboards still open
- [~] Agent evaluation suite: 12 cases, `python -m app.evals` (requirements accuracy, no invented SLA, refusal on missing data, injection, credential leakage, limits, sine/spike, made-up endpoint); 12/12 on the last run through OmniRoute. Open: 30-50 cases from real Jira issues, RCA accuracy, running it in CI against a model
- [x] GitHub Actions CI: tests on push/PR (`.github/workflows/ci.yml`); lint, type check, container build/scan and deploy stay open (no deploy planned yet)
- [ ] (deferred, no cloud spend for now) Terraform / Kubernetes manifests (control-plane, execution-plane, monitoring)
- [ ] Runbooks in `docs/`
- **Done when:** MVP is ready for controlled use.

## Local realism (done / open)
- [x] Request template: query, JSON body, headers with `{{uuid}}`, `{{seq}}`, `{{int:a-b}}`, `{{choice:..}}`
- [x] Per-target auth (bearer / custom header) from an env var; plans cannot carry credentials
- [x] Strict demo target (auth, body, query, duplicate-id checks)
- [x] Login step with token extraction (`once`), per-step results, scenario policy (request rate, sandbox payments, users file)
- [ ] OAuth refresh, 2FA, request signing
- [x] Multi-step scenarios (sequential steps only; no branching, loops or weighted scenarios)
- [x] Per-user test accounts from a CSV (`{{user.column}}`)
- [x] OpenAPI (Swagger): validate endpoints, draft bodies/query/expected statuses (JSON only)
- [x] API catalog in the Requirements prompt; Confluence pages linked from the issue as untrusted context (read-only, host allowlist)
- [ ] YAML OpenAPI specs; Confluence page publishing (reports)

## Jira (done against a real Cloud site)
- [x] Comments on the issue (plan ready, report, failures), API token, poller instead of a webhook, issue to plan to run to report verified
- [ ] A real Jira webhook (needs a public URL), transitions of the issue status, Confluence (401 on the test site)

## Operating it (done)
- [x] Targets from a validated JSON file (`TARGETS_FILE`), no code change to add a service
- [x] List runs, audit trail, queue and targets overview endpoints
- [x] Configuration reference with a test that fails on undocumented variables

## Later
- [ ] Performance Knowledge Base (past findings, root causes, fixes feed the analyst)
- [ ] Production-test policy with explicit separate approval
- [ ] Separate execution cluster

## Avoid
- Separate microservice per agent
- AI-run arbitrary Python/shell
- Raw Prometheus time series into the LLM
- AI doing numeric calculations
- Agents changing infrastructure (analyse and recommend only)
