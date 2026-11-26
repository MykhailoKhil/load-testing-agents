"""Keep secrets out of anything that is stored or sent on: run errors, job errors, Jira comments.

Error text from libraries can quote credentials (an OpenAI 401 repeats part of the key). Known secret values are
replaced exactly; common credential shapes are replaced by pattern.
"""
import os
import re

from app.config import settings

_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_*.\-]{6,}"),                       # OpenAI-style keys, also the masked form in error messages
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{6,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|password|secret)(\"?\s*[=:]\s*\"?)[^\s\"',;]{4,}"),
    re.compile(r"\bATATT[A-Za-z0-9_\-=]{10,}"),                       # Atlassian API tokens
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),                      # GitHub tokens
]
_ENV_SECRETS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")


def _known_secrets() -> list[str]:
    from app.execution.policy import TARGETS  # imported late: policy does not depend on this module

    vals = [settings.API_KEY, settings.JIRA_API_TOKEN, settings.CONFLUENCE_API_TOKEN, settings.JIRA_WEBHOOK_SECRET]
    vals += [os.getenv(n, "") for n in _ENV_SECRETS]
    vals += [os.getenv(t.auth_env, "") for t in TARGETS.values() if t.auth_env]
    return sorted({v for v in vals if v and len(v) >= 6}, key=len, reverse=True)  # longest first


def redact(text: str) -> str:
    for secret in _known_secrets():
        text = text.replace(secret, "[redacted]")
    for p in _PATTERNS:
        text = p.sub(lambda m, p=p: (m.group(1) + m.group(2) + "[redacted]") if p.groups >= 2 else "[redacted]", text)
    return text


def safe_error(e: BaseException, limit: int = 1000) -> str:
    """'ExceptionType: message' with credentials removed, for storing and showing to people."""
    return redact(f"{type(e).__name__}: {e}")[:limit]


def redact_json(obj):
    """redact() over every string inside a nested dict/list (an ADF document, for example)."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_json(x) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_json(v) for k, v in obj.items()}
    return obj
