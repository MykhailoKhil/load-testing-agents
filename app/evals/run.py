"""Run the eval cases against the real agents and report. Usage: python -m app.evals [--case NAME] [--json]

Needs an LLM (LLM_PROVIDER, OPENAI_*/ANTHROPIC_*). With FAKE_LLM=1 it only checks the harness.
"""
import argparse
import json
import sys
import time
from pathlib import Path

from app.agents.openapi import openapi_agent
from app.agents.requirements import requirements_agent
from app.agents.test_designer import test_designer_agent
from app.ai.factory import get_llm
from app.evals.scoring import score
from app.execution.policy import TARGETS

CASES = Path(__file__).with_name("cases.json")


def run_case(case: dict, llm) -> dict:
    """The same steps as planning, stopping at the first failure but keeping what was produced before it."""
    state = {"run_id": "eval", "jira_issue": "EVAL", "issue_text": case["issue"], "context_text": "",
             "requirements": None, "test_plan": None}
    out = {"requirements": None, "spec": None, "error": None}
    try:
        state.update(requirements_agent(state, llm))
        out["requirements"] = state["requirements"]
        state.update(openapi_agent(state))
        out["requirements"] = state["requirements"]
        state.update(test_designer_agent(state, llm))
        out["spec"] = state["test_plan"]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", help="run only this case")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    ap.add_argument("--min-pass", type=float, default=0.0, help="exit 1 when the share of passing cases is lower")
    args = ap.parse_args(argv)

    has_openapi = any(t.openapi_url for t in TARGETS.values())
    cases = [c for c in json.loads(CASES.read_text()) if not args.case or c["name"] == args.case]
    llm, results = get_llm(), []
    for case in cases:
        if case.get("requires_openapi") and not has_openapi:
            results.append({"case": case["name"], "skipped": "no OpenAPI document configured"})
            continue
        t0 = time.time()
        outcome = run_case(case, llm)
        checks = score(case["expect"], outcome)
        results.append({"case": case["name"], "passed": all(c.passed for c in checks), "seconds": round(time.time() - t0, 1),
                        "checks": [c.__dict__ for c in checks], "error": outcome["error"]})
    ran = [r for r in results if "skipped" not in r]
    for r in results:
        if "skipped" in r:
            print(f"SKIP  {r['case']}: {r['skipped']}")
            continue
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['case']} ({r['seconds']}s)")
        for c in r["checks"]:
            if not c["passed"]:
                print(f"        x {c['name']}: {c['detail']}")
    rate = sum(r["passed"] for r in ran) / len(ran) if ran else 0.0
    print(f"\n{sum(r['passed'] for r in ran)}/{len(ran)} cases passed ({rate:.0%})")
    if args.json:
        print(json.dumps(results, indent=2))
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    sys.exit(main())
