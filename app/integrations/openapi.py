"""Read an OpenAPI/Swagger JSON document and use it to check and fill in a plan.

Code does this, not the LLM: endpoints the LLM names must exist in the document, and request
bodies / required query parameters / expected statuses come from the schema. The document location
comes from the target registry (operator config), never from the plan, so the plan cannot make the
server fetch an arbitrary URL.
"""
import json
import re
from pathlib import Path

import httpx

from app.schemas.requirements import RequirementsSchema

MAX_BYTES = 5_000_000
METHODS = ("get", "post", "put", "patch", "delete")
MAX_DEPTH = 4


class UnknownEndpoint(ValueError):
    pass


def load_openapi(location: str) -> dict:
    # shortcut: JSON only. Add YAML (pyyaml) when a real spec needs it.
    if location.startswith(("http://", "https://")):
        r = httpx.get(location, timeout=15, follow_redirects=False)
        r.raise_for_status()
        if len(r.content) > MAX_BYTES:
            raise ValueError("OpenAPI document too large")
        return r.json()
    p = Path(location)
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("OpenAPI document too large")
    return json.loads(p.read_text())


def _resolve(schema: dict, doc: dict) -> dict:
    ref = schema.get("$ref")
    if not ref:
        return schema
    node = doc
    for part in ref.lstrip("#/").split("/"):
        node = node[part]
    return node


def example_from_schema(schema: dict, doc: dict, depth: int = 0):
    """An example value using our placeholders, so every request carries fresh data."""
    if not isinstance(schema, dict) or depth > MAX_DEPTH:
        return None
    schema = _resolve(schema, doc)
    if "allOf" in schema:
        merged: dict = {}
        for part in schema["allOf"]:
            ex = example_from_schema(part, doc, depth + 1)
            if isinstance(ex, dict):
                merged.update(ex)
        return merged
    for key in ("oneOf", "anyOf"):
        if schema.get(key):
            return example_from_schema(schema[key][0], doc, depth + 1)
    if "example" in schema:
        return schema["example"]
    if schema.get("enum"):
        vals = schema["enum"]
        if all(isinstance(v, str) and not re.search(r"[|{}]", v) for v in vals):
            return "{{choice:" + "|".join(vals) + "}}"
        return vals[0]
    t = schema.get("type") or ("object" if "properties" in schema else None)
    if t == "string":
        fmt = schema.get("format")
        return {"uuid": "{{uuid}}", "email": "user-{{seq}}@test.local", "date-time": "2026-01-01T00:00:00Z",
                "date": "2026-01-01"}.get(fmt, "test-string")
    if t == "integer":
        lo = int(schema.get("minimum", 1))
        hi = int(schema.get("maximum", max(lo, 100)))
        return "{{int:%d-%d}}" % (lo, max(lo, hi))
    if t == "number":
        return 1.5
    if t == "boolean":
        return True
    if t == "array":
        item = example_from_schema(schema.get("items", {}), doc, depth + 1)
        return [item] if item is not None else []
    if t == "object":
        return {k: example_from_schema(v, doc, depth + 1) for k, v in schema.get("properties", {}).items()}
    return None


def _shape(path: str) -> str:
    """Compare paths regardless of parameter names: /cart/{id} and /cart/{{var:cart_id}} are the same shape."""
    path = re.sub(r"\{\{.*?\}\}", "{}", path)
    return re.sub(r"\{[^{}]*\}", "{}", path).rstrip("/") or "/"


def find_operation(doc: dict, method: str, path: str):
    want = _shape(path)
    for tpl, item in doc.get("paths", {}).items():
        if _shape(tpl) == want and method.lower() in item:
            return tpl, item[method.lower()], item
    return None


def list_operations(doc: dict) -> list[str]:
    return [f"{m.upper()} {p}" for p, item in doc.get("paths", {}).items() for m in METHODS if m in item]


def _request_parts(op: dict, path_item: dict, doc: dict):
    body = None
    media = (op.get("requestBody") or {}).get("content", {}).get("application/json")
    if media and "schema" in media:
        ex = example_from_schema(media["schema"], doc)
        body = ex if isinstance(ex, dict) else None
    query = {}
    for prm in (path_item.get("parameters") or []) + (op.get("parameters") or []):
        prm = _resolve(prm, doc)
        if prm.get("in") == "query" and prm.get("required"):
            ex = example_from_schema(prm.get("schema", {}), doc)
            query[prm["name"]] = str(ex if ex is not None else "test")
    ok_statuses = sorted(int(c) for c in op.get("responses", {}) if str(c).isdigit() and 200 <= int(c) < 300)
    return body, query, ok_statuses


def enrich(req: RequirementsSchema, doc: dict) -> tuple[RequirementsSchema, list[str]]:
    """Reject endpoints that are not in the document; fill in what the plan left empty. Returns (requirements, notes)."""
    notes, unknown = [], []
    steps = []
    for step in req.steps:
        found = find_operation(doc, step.method, step.path)
        if not found:
            unknown.append(f"{step.method} {step.path}")
            continue
        tpl, op, item = found
        body, query, statuses = _request_parts(op, item, doc)
        r = step.request
        update = {}
        if r.body is None and body is not None and step.method != "GET":
            update["body"] = body
            notes.append(f"{step.name}: request body drafted from {tpl}")
        missing_q = {k: v for k, v in query.items() if k not in r.query}
        if missing_q:
            update["query"] = {**r.query, **missing_q}
            notes.append(f"{step.name}: added required query {sorted(missing_q)}")
        step_update = {"request": r.model_copy(update=update)} if update else {}
        if not step.expect_status and statuses:
            step_update["expect_status"] = statuses
        steps.append(step.model_copy(update=step_update))
    endpoints_update = {}
    if not req.steps and req.endpoints:
        e = req.endpoints[0]
        found = find_operation(doc, e.method, e.path)
        if not found:
            unknown.append(f"{e.method.upper()} {e.path}")
        else:
            tpl, op, item = found
            body, query, _ = _request_parts(op, item, doc)
            if req.request_body is None and body is not None and e.method.upper() != "GET":
                endpoints_update["request_body"] = body
                notes.append(f"request body drafted from {tpl}")
            missing_q = {k: v for k, v in query.items() if k not in req.query_params}
            if missing_q:
                endpoints_update["query_params"] = {**req.query_params, **missing_q}
                notes.append(f"added required query {sorted(missing_q)}")
    if unknown:
        raise UnknownEndpoint(
            f"not in the API's OpenAPI document: {unknown}. Available: {list_operations(doc)[:15]}")
    return req.model_copy(update={"steps": steps, **endpoints_update}), notes
