from app.execution.policy import TARGETS
from app.integrations.openapi import enrich, load_openapi
from app.schemas.requirements import RequirementsSchema


def openapi_agent(state: dict) -> dict:
    """Check the planned endpoints against the target's OpenAPI document and fill in what is missing.

    No document configured for the target: nothing to check. One configured but unreadable: fail,
    since silently skipping would drop the very check it exists for.
    """
    req = RequirementsSchema.model_validate(state["requirements"])
    target = TARGETS.get(req.service or "")
    if target is None or not target.openapi_url:
        return {"openapi_notes": []}
    updated, notes = enrich(req, load_openapi(target.openapi_url))
    return {"requirements": updated.model_dump(), "openapi_notes": notes}
