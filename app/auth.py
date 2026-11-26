"""Who is calling, and what may they do.

Two modes:
- Per-person keys (API_KEYS_FILE): each key belongs to a named person with roles. Their identity comes from the key,
  so the audit log cannot be spoofed with a made-up `approved_by`. Keys are stored as SHA-256 hashes.
- One shared key (API_KEY): everyone who has it may do everything and says who they are in `approved_by`
  (an unverified label). Fine for a laptop, not for a team.

Roles: viewer (read), operator (create, start, cancel, baseline), approver (approve or reject plans),
admin (everything). Any role includes viewer.

Make a key:  python -m app.auth new-key anna approver,operator
"""
import hashlib
import hmac
import json
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, Header, HTTPException, Request

from app.config import settings
from app.throttle import THROTTLE, client_ip

ROLES = {"viewer", "operator", "approver", "admin"}
_NAME = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")


@dataclass(frozen=True)
class Principal:
    name: str
    roles: frozenset[str]
    trusted_identity: bool  # True when the name comes from a personal key, False for the shared key

    def has(self, role: str) -> bool:
        return "admin" in self.roles or role in self.roles or (role == "viewer" and bool(self.roles))


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def load_keys(path: str | None) -> dict[str, Principal]:
    """sha256(key) -> person. A bad file stops startup: a half-loaded user list could lock people out or in."""
    if not path:
        return {}
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"API_KEYS_FILE {path}: cannot read: {e}") from e
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"API_KEYS_FILE {path}: expected a JSON object of person -> {{key_sha256, roles}}")
    out: dict[str, Principal] = {}
    for name, entry in raw.items():
        if not _NAME.match(name):
            raise ValueError(f"API_KEYS_FILE {path}: bad name {name!r}")
        if not isinstance(entry, dict) or set(entry) != {"key_sha256", "roles"}:
            raise ValueError(f"API_KEYS_FILE {path}: '{name}' needs exactly key_sha256 and roles")
        h, roles = entry["key_sha256"], entry["roles"]
        if not (isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h)):
            raise ValueError(f"API_KEYS_FILE {path}: '{name}': key_sha256 must be 64 hex characters (the hash, never the key)")
        if not (isinstance(roles, list) and roles and set(roles) <= ROLES):
            raise ValueError(f"API_KEYS_FILE {path}: '{name}': roles must be a non-empty list from {sorted(ROLES)}")
        if h in out:
            raise ValueError(f"API_KEYS_FILE {path}: '{name}' has the same key as '{out[h].name}'")
        out[h] = Principal(name, frozenset(roles), True)
    return out


KEYS: dict[str, Principal] = load_keys(settings.API_KEYS_FILE)
_SHARED = Principal("api-key", frozenset({"admin"}), False)


def authenticate(request: Request, x_api_key: str = Header(default="")) -> Principal:
    ip = client_ip(request)
    THROTTLE.check(ip)  # a locked-out address is refused before its key is even looked at
    if KEYS:  # personal keys are on: the shared key no longer works
        principal = KEYS.get(hash_key(x_api_key))
        if principal is None:
            THROTTLE.failure(ip)
            raise HTTPException(401, "invalid api key")
        return principal
    if not settings.API_KEY or not hmac.compare_digest(x_api_key.encode(), settings.API_KEY.encode()):  # bytes: str would raise on non-ASCII
        THROTTLE.failure(ip)
        raise HTTPException(401, "invalid api key")
    return _SHARED


def require(role: str):
    def dependency(who: Principal = Depends(authenticate)) -> Principal:
        if not who.has(role):
            raise HTTPException(403, f"your key may not do this: it needs the '{role}' role")
        return who

    return dependency


def actor_name(who: Principal, claimed: str | None) -> str:
    """The name to record. A personal key decides it; with the shared key the caller's own label is used."""
    if who.trusted_identity:
        return who.name  # whatever the body says is ignored
    if not claimed or not claimed.strip():
        raise HTTPException(422, "approved_by is required when the shared API key is used")
    return claimed.strip()[:255]


def _new_key(name: str, roles: str) -> None:
    role_list = [r for r in roles.split(",") if r]
    if not _NAME.match(name) or not role_list or not set(role_list) <= ROLES:
        sys.exit(f"usage: python -m app.auth new-key NAME ROLE[,ROLE]   roles: {sorted(ROLES)}")
    key = secrets.token_urlsafe(32)
    print(f"Key for {name} (shown once, give it to them): {key}\n")
    print("Add this entry to the API_KEYS_FILE:")
    print(json.dumps({name: {"key_sha256": hash_key(key), "roles": role_list}}, indent=2))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "new-key":
        _new_key(sys.argv[2], sys.argv[3])
    else:
        sys.exit("usage: python -m app.auth new-key NAME ROLE[,ROLE]")
