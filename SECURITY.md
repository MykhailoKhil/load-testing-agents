# Security notes

What protects a real system from this platform, and what does not. Checked by tests in `tests/integration/test_security.py`,
`tests/unit/test_policy.py`, `tests/unit/test_targets.py` and `tests/integration/test_auth.py`.

## Design rules
- **The AI proposes, code decides.** A plan is validated by code; limits, the allowlist of targets, sandbox-only payments, and
  two approvals (bound to a hash of the plan and of the Locust code) are enforced by the server, never by a prompt.
- **A plan never contains a host, a credential, a variable that is not its own, or code.** Hosts come from the targets file;
  secrets from environment variables named there; data placeholders are a closed list; paths cannot climb (`..`, encoded dots, `//`).
- **Untrusted text** (Jira, Confluence, LLM output) is delimited in prompts, cannot close the delimiters, and cannot add findings.
- **Per-person keys** with roles; the audit log records who the key belongs to. Optional two-person approval.

## Fixed after a review (`/security-review`)
| Finding | Fix |
|---|---|
| A non-ASCII `X-API-Key` or `X-Hub-Signature` crashed the request with a 500 (`hmac.compare_digest` on `str`) | compare as bytes; now 401 |
| The webhook read an unbounded body before checking the signature | 1 MB limit, counted while streaming; 2 MB global limit on declared bodies |
| `run_id` (and a Jira key) became a directory name unchecked: `../../x` | strict run id pattern, Jira key shape check, artifacts path must stay inside `ARTIFACTS_DIR` |
| A plan could climb out of the API with `/api/../../admin` on the allowed host | `..`, `.`, encoded dots/slashes and `//` rejected in every path |
| The Locust child inherited the server's whole environment (API keys, database URL, tokens) | child gets an allowlist (PATH, HOME, locale, proxy and CA settings) plus the target's own secret |
| Library errors quote credentials (an OpenAI 401 repeats part of the key) and were stored and posted to Jira | `app/redact.py`: known secret values and common credential shapes replaced in errors and Jira comments |

## Not done (be aware)
- **Dependencies are pinned and audited, with gaps.** `requirements.lock` / `requirements-dev.lock` hold exact versions with hashes
  (regenerate with `scripts/lock.sh`); the Docker image and CI install only from them (`--require-hashes`), and a weekly
  workflow runs `pip-audit` on them (no known vulnerabilities at the last run). Gaps: the locks are for Python 3.12 on Linux
  (a local `pip install -e ".[dev]"` is unpinned), GitHub Actions are pinned by tag not by commit, the base image is pinned by tag
  not by digest, and Python packages are not auto-updated (Dependabot cannot drive `pip-compile` from `pyproject.toml`).
- **No rate limiting or lockout** on failed API keys; put the API behind a reverse proxy with limits.
- **TLS is not terminated here.** Run behind HTTPS; keys travel in a header.
- **The webhook has no replay protection** beyond one run per Jira issue (a replay is a no-op).
- **No SSO, key expiry or rotation.** Keys are long-lived until you remove them from the file.
- **The target's base URL is trusted** (it is operator config): a base URL pointing at an internal service is yours to avoid.
- **Test accounts only.** The platform cannot tell a test account from a real customer in your users CSV.
- `prod` targets are refused; there is no separate production approval policy yet.
- Secrets live in environment variables and the git-ignored `.env`; there is no vault integration.
- The Locust process shares the host with the API (no container/namespace isolation yet).
