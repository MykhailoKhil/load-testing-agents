from app.analysis.rules import analyze
from app.analysis.timeline import MIN_RUN_SECONDS, parse_history, summarize
from app.schemas.execution_spec import TestRunSpec


def rows(p95s, rps=None, fail=None, users=None):
    n = len(p95s)
    return [{"t": i, "users": (users or [i + 1] * n)[i], "rps": (rps or [10.0] * n)[i],
             "fail_rps": (fail or [0.0] * n)[i], "p95": p95s[i]} for i in range(n)]


def test_latency_breach_needs_a_sustained_run_not_one_slow_second():
    ok = rows([50, 50, 400, 50, 50, 50, 400, 50, 50, 50])  # isolated spikes
    assert summarize(ok, 100, 0.01)["latency_breach"] is None
    bad = rows([50, 60, 70, 150, 160, 170, 180, 190, 200, 210], rps=[2, 4, 6, 8, 10, 12, 14, 16, 18, 20])
    b = summarize(bad, 100, 0.01)["latency_breach"]
    assert b == {"t": 3, "users": 4, "rps": 8.0}  # the first of the five seconds above the limit
    assert MIN_RUN_SECONDS == 5


def test_error_breach_and_max_sustained_throughput():
    r = rows([50] * 10, rps=[10, 10, 10, 10, 20, 20, 20, 20, 20, 20], fail=[0, 0, 0, 0, 5, 5, 5, 5, 5, 5])
    s = summarize(r, 100, 0.1)
    assert s["error_breach"] == {"t": 4, "users": 5, "rps": 20.0} and s["max_sustained_rps"] == 20.0
    assert s["latency_breach"] is None


def test_idle_rows_and_missing_percentiles_are_ignored():
    r = rows([None, None, 500, 500, 500, 500, 500], users=[0, 0, 1, 1, 1, 1, 1])
    assert summarize(r, 100, 0.01)["latency_breach"]["t"] == 2
    assert summarize([], 100, 0.01) == {"start_ts": None, "series": [], "seconds": 0, "max_sustained_rps": 0.0,
                                         "latency_breach": None, "error_breach": None}


def test_parse_history_reads_aggregated_rows_with_relative_time(tmp_path):
    f = tmp_path / "h.csv"
    f.write_text("Timestamp,User Count,Type,Name,Requests/s,Failures/s,50%,66%,75%,80%,90%,95%\n"
                 "1000,0,,Aggregated,0,0,N/A,N/A,N/A,N/A,N/A,N/A\n"
                 "1001,2,GET,/x,1,0,3,3,3,3,3,3\n"
                 "1002,2,,Aggregated,3.5,0.5,3,3,3,3,3,7\n")
    out = parse_history(f)
    assert out == [{"t": 0, "abs": 1000, "users": 0, "rps": 0.0, "fail_rps": 0.0, "p95": None},
                   {"t": 2, "abs": 1002, "users": 2, "rps": 3.5, "fail_rps": 0.5, "p95": 7.0}]


def test_the_finding_and_the_report_text_name_the_load_level():
    spec = TestRunSpec(run_id="r", service="s", environment="staging", test_type="load", target_id="t", method="GET",
                       path="/x", workers=1, sla={"p95_ms": 100}, script_commit_sha="x",
                       stages=[{"duration_seconds": 60, "target_tps": 50}])
    res = {"requests": 100, "failures": 0, "error_rate": 0.0, "rps": 50.0, "p95_ms": 90.0, "p99_ms": 95.0,
           "sla": {"passed": True, "checks": {"p95": True}}, "infrastructure": {"pod_restarts": 0},
           "timeline": {"seconds": 60, "max_sustained_rps": 48.0, "error_breach": None,
                        "latency_breach": {"t": 40, "users": 40, "rps": 39.5}}}
    f = [x for x in analyze(spec, res) if x["title"].startswith("Latency limit")][0]
    assert "t=40s" in f["evidence"][0] and "39.5 rps" in f["evidence"][0] and "48.0" in f["evidence"][1]
