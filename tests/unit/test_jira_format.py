import json

from app.services.jira_format import failure_comment, flatten, plan_comment, report_comment
from app.schemas.execution_spec import TestRunSpec

SPEC = TestRunSpec(run_id="perf-KAN-4", service="orders-api", environment="staging", test_type="load", target_id="orders-api",
                   method="POST", path="/api/orders", workers=1, script_commit_sha="x", model="open",
                   sla={"p95_ms": 300, "p99_ms": 500, "error_rate": 0.01},
                   stages=[{"duration_seconds": 15, "target_tps": 1}, {"duration_seconds": 25, "target_tps": 5, "ramp": True}])
REVIEW = [{"severity": "info", "check": "creates data", "message": "these requests change data in staging: POST /api/orders"},
          {"severity": "warn", "check": "identical requests", "message": "'x' sends the same data every time (use {{uuid}}, {{seq}} or {{int:1-100}})"}]
RESULT = {"requests": 450, "failures": 3, "error_rate": 0.0067, "rps": 3.8, "p95_ms": 9.0, "p99_ms": 12.0,
          "sla": {"passed": False, "checks": {"p95": True, "p99": True, "error_rate": False}},
          "steps": {"login": {"requests": 5, "failures": 0, "p95_ms": 9, "p99_ms": 9}, "pay": {"requests": 80, "failures": 3, "p95_ms": 6, "p99_ms": 10}},
          "timeline": {"seconds": 60, "max_sustained_rps": 4.2, "latency_breach": None, "error_breach": {"t": 12, "users": 4, "rps": 3.0}},
          "infrastructure": {"cpu_cores": 0.4, "cpu_throttling_ratio": 0.031, "memory_bytes": 157_900_000.0, "pod_restarts": 0.0},
          "baseline": {"run_id": "b", "regression": True, "p95_change": 0.5, "rps_change": -0.1, "error_rate_delta": 0.02, "flags": []},
          "open_model": {"scheduled": 440, "planned": 450, "dropped": 0, "resynced": 0, "max_in_flight": 9},
          "generator": {"cpu_avg": 30.0, "cpu_max": 55.0, "samples": 60, "processes": 1, "processes_wanted": 1},
          "findings": [{"severity": "high", "title": "SLA violated: error_rate", "evidence": ["measured 0.0067, limit 0.005"],
                        "hypothesis": "the target rejects duplicates", "next_steps": ["Use unique data"]},
                       {"severity": "info", "title": "No infrastructure data", "evidence": [], "hypothesis": None, "next_steps": []}],
          "analysis": {"summary": "Errors started at t=12s.", "next_experiments": ["Repeat with unique ids"]}}

ADF_NODES = {"doc", "paragraph", "heading", "text", "bulletList", "listItem", "table", "tableRow", "tableHeader", "tableCell",
             "panel", "codeBlock", "rule"}
MARKS = {"strong", "em", "code"}


def walk(node):
    yield node
    for c in node.get("content", []):
        yield from walk(c)


def check_valid_adf(d):
    assert d["type"] == "doc" and d["version"] == 1 and d["content"]
    for n in walk(d):
        assert n["type"] in ADF_NODES, n["type"]
        if n["type"] == "text":
            assert n["text"] != "", "Jira rejects empty text nodes"
            assert {m["type"] for m in n.get("marks", [])} <= MARKS
        if n["type"] == "paragraph":
            assert all(c["type"] == "text" for c in n.get("content", []))
        if n["type"] == "listItem":
            assert n["content"] and all(c["type"] in ("paragraph", "bulletList") for c in n["content"])
        if n["type"] == "table":
            rows = n["content"]
            assert rows[0]["content"][0]["type"] == "tableHeader"
            assert len({len(r["content"]) for r in rows}) == 1, "every row needs the same number of cells"
    json.dumps(d)  # serialisable


def test_plan_comment_is_a_valid_document_with_the_facts_the_approver_needs():
    d = plan_comment("perf-KAN-4", SPEC, REVIEW, ["request body drafted from /api/orders"])
    check_valid_adf(d)
    text = flatten(d)
    for needed in ("perf-KAN-4", "orders-api (staging)", "POST /api/orders", "1 TPS × 15s", "5 TPS (ramp) × 25s", "open model",
                   "p95 ≤ 300 ms", "errors ≤ 1.0%", "Review: 1 warning(s), 1 note(s)", "{{uuid}}", "request body drafted",
                   "python -m app.cli approve-plan perf-KAN-4", "approve-execution", "start perf-KAN-4"):
        assert needed in text, needed
    assert text.index("Warning:") < text.index("Note:")  # warnings first
    assert "#" not in text.replace("{{int:1-100}}", "") and "**" not in text and "|---" not in text  # no markdown left over


def test_a_plan_with_no_review_says_so_and_has_no_empty_nodes():
    d = plan_comment("r1", SPEC, [], [])
    check_valid_adf(d)
    assert "Review: no concerns" in flatten(d) and "Added from" not in flatten(d)


def test_report_comment_is_valid_and_complete():
    d = report_comment("perf-KAN-4", SPEC, RESULT)
    check_valid_adf(d)
    text = flatten(d)
    for needed in ("SLA FAILED", "p95 9 ms (limit 300 ms)", "450 requests, 3 failed", "Results", "Error rate", "0.67%", "Steps", "login", "pay",
                   "Best sustained throughput: 4.2 rps", "Error budget first exceeded: from t=12s", "Infrastructure", "CPU throttling: 3.1%",
                   "Memory: 158 MB", "REGRESSION", "Open arrival model", "Load generator CPU", "[HIGH]", "SLA violated: error_rate",
                   "Hypothesis (not a confirmed cause)", "Use unique data", "AI summary", "Errors started at t=12s.", "Repeat with unique ids",
                   "artifacts/perf-KAN-4/"):
        assert needed in text, needed
    panels = [n for n in walk(d) if n["type"] == "panel"]
    assert panels[0]["attrs"]["panelType"] == "error"  # a failed run is red at the top
    assert "No infrastructure data" in text  # info findings are listed as notes, not as problems


def test_a_passing_run_is_green_and_a_minimal_result_still_renders():
    ok = {**RESULT, "failures": 0, "sla": {"passed": True, "checks": {"p95": True}}, "findings": [], "analysis": None}
    for k in ("steps", "timeline", "infrastructure", "baseline", "open_model", "generator"):
        ok.pop(k)
    d = report_comment("r", SPEC, ok)
    check_valid_adf(d)
    assert [n for n in walk(d) if n["type"] == "panel"][0]["attrs"]["panelType"] == "success"
    assert "No problems found." in flatten(d) and "AI summary" not in flatten(d)


def test_a_saturated_generator_gets_a_warning_panel():
    sat = {**RESULT, "findings": [{"severity": "high", "title": "Load generator saturated", "evidence": ["99%"], "hypothesis": None, "next_steps": []}]}
    kinds = [n["attrs"]["panelType"] for n in walk(report_comment("r", SPEC, sat)) if n["type"] == "panel"]
    assert kinds == ["error", "warning"]


def test_long_lists_are_capped_and_failures_are_a_red_panel():
    many = {**RESULT, "findings": [{"severity": "high", "title": f"f{i}", "evidence": [], "hypothesis": None, "next_steps": []} for i in range(40)]}
    assert flatten(report_comment("r", SPEC, many)).count("[HIGH]") == 12
    f = failure_comment("The load test failed", "r1", "ConnectError: refused")
    check_valid_adf(f)
    assert [n for n in walk(f) if n["type"] == "panel"][0]["attrs"]["panelType"] == "error" and "ConnectError" in flatten(f)


def test_a_long_ai_summary_is_cut_at_a_sentence_and_key_facts_are_a_list_not_a_table():
    long = {**RESULT, "analysis": {"summary": "First point. " + "Another sentence that goes on. " * 60, "next_experiments": []}}
    d = report_comment("r", SPEC, long)
    check_valid_adf(d)
    text = flatten(d)
    assert "the full text is in report.md" in text and len(text) < 3200
    top = [n["type"] for n in d["content"][:3]]
    assert top == ["panel", "bulletList", "heading"]  # verdict, key facts, then the results table below
    assert [n["type"] for n in walk(d) if n["type"] == "table"].count("table") >= 1
