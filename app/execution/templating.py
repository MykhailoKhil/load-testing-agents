"""Per-request test data. Only these placeholders exist, so a plan cannot smuggle in code.

  {{uuid}}          random UUID string
  {{seq}}           1, 2, 3 ... (unique per process)
  {{int:1-100}}     random integer; a value that is only this placeholder stays a JSON number
  {{choice:a|b|c}}  random pick
  {{var:token}}     value extracted from an earlier step's response
  {{user.email}}    a column of this virtual user's row in the target's test-users file
"""
import itertools
import random
import re
import uuid

_TOKEN = re.compile(r"\{\{(.*?)\}\}")
_SEQ = itertools.count(1)
_NAME = r"[a-z_][a-z0-9_]{0,30}"
_VAR = re.compile(rf"var:({_NAME})")
_USER = re.compile(rf"user\.({_NAME})")


def _value(token: str, ctx: dict | None = None):
    ctx = ctx or {}
    if token == "uuid":
        return str(uuid.uuid4())
    if token == "seq":
        return next(_SEQ)
    if m := re.fullmatch(r"int:(-?\d+)-(-?\d+)", token):
        lo, hi = int(m[1]), int(m[2])
        if lo > hi:
            raise ValueError(f"bad range in {{{{{token}}}}}")
        return random.randint(lo, hi)
    if token.startswith("choice:") and token[7:]:
        return random.choice(token[7:].split("|"))
    if m := _VAR.fullmatch(token):
        if m[1] not in ctx.get("vars", {}):
            raise KeyError(f"variable '{m[1]}' has no value (the step that sets it failed or has not run)")
        return ctx["vars"][m[1]]
    if m := _USER.fullmatch(token):
        if m[1] not in ctx.get("user", {}):
            raise KeyError(f"test user has no column '{m[1]}'")
        return ctx["user"][m[1]]
    raise ValueError(f"unknown placeholder {{{{{token}}}}}")


def _tokens(obj):
    if isinstance(obj, str):
        yield from _TOKEN.findall(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _tokens(k)
            yield from _tokens(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _tokens(v)


def validate(obj) -> None:
    """Raise ValueError on any unknown placeholder. var/user tokens are only checked for shape here."""
    for t in _tokens(obj):
        if _VAR.fullmatch(t) or _USER.fullmatch(t):
            continue
        _value(t)  # a validated {{seq}} consumes one number, harmless


def used_vars(obj) -> set[str]:
    return {m[1] for t in _tokens(obj) if (m := _VAR.fullmatch(t))}


def used_user_fields(obj) -> set[str]:
    return {m[1] for t in _tokens(obj) if (m := _USER.fullmatch(t))}


def render(obj, ctx: dict | None = None):
    if isinstance(obj, str):
        m = _TOKEN.fullmatch(obj)
        if m:
            return _value(m[1], ctx)
        return _TOKEN.sub(lambda mm: str(_value(mm[1], ctx)), obj)
    if isinstance(obj, dict):
        return {render(k, ctx): render(v, ctx) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render(v, ctx) for v in obj]
    return obj


def get_path(data, path: str):
    """Tiny dotted path: 'access_token', 'data.cart.id', 'items.0.sku'. Raises KeyError if absent."""
    cur = data
    for part in path.split("."):
        if isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        elif isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise KeyError(f"'{path}' not found in response")
    return cur
