import json

from app.ai.client import LLM
from app.schemas.analysis import AnalysisSchema

PROMPT = """You are a senior performance engineer. Explain these performance test facts to a colleague.
Rules: use only the numbers below, never invent metrics; findings are hypotheses, not confirmed
root causes; do not add findings that are not listed. Reply with a short summary and up to 5
follow-up experiments.

Facts (JSON):
{facts}"""


def analyst_agent(result: dict, findings: list[dict], llm: LLM) -> AnalysisSchema:
    keep = ("requests", "failures", "error_rate", "rps", "p95_ms", "p99_ms", "sla", "infrastructure", "baseline")
    facts = {"result": {k: result[k] for k in keep if k in result}, "findings": findings}
    return llm.structured_output(PROMPT.format(facts=json.dumps(facts, default=str)), AnalysisSchema)
