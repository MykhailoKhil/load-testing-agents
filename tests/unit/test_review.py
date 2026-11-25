from app.analysis.review import review_plan, summarize
from app.schemas.execution_spec import Step, TestRunSpec


def spec(stages, steps=None, **kw):
    base = dict(run_id="r", service="s", environment="staging", test_type="load", target_id="orders-api", workers=4,
                sla={"p95_ms": 300, "p99_ms": 500, "error_rate": 0.01}, script_commit_sha="x", stages=stages)
    base.update(steps=steps) if steps else base.update(method="GET", path="/x")
    return TestRunSpec(**{**base, **kw})


def checks(s):
    return {r["check"] for r in review_plan(s)}


GOOD = [{"duration_seconds": 60, "target_tps": 10}, {"duration_seconds": 60, "target_tps": 50, "ramp": True},
        {"duration_seconds": 120, "target_tps": 50}]


def test_a_sound_plan_has_no_warnings():
    assert [r for r in review_plan(spec(GOOD)) if r["severity"] == "warn"] == []
    assert summarize(review_plan(spec(GOOD, sla={"p95_ms": 300, "p99_ms": 400, "error_rate": 0.01}))) == "Review: no concerns."


def test_no_warmup_and_short_peak_and_short_test():
    c = checks(spec([{"duration_seconds": 20, "target_tps": 100}]))
    assert {"no warm-up", "short peak", "very short test"} <= c
    ok = checks(spec([{"duration_seconds": 5, "target_tps": 5}]))  # tiny load: warm-up and hold time do not matter
    assert "no warm-up" not in ok and "short peak" not in ok and "very short test" in ok


def test_abrupt_jump_is_a_note_not_a_warning():
    r = review_plan(spec([{"duration_seconds": 60, "target_tps": 5}, {"duration_seconds": 120, "target_tps": 100}]))
    jump = [x for x in r if x["check"] == "abrupt jump"][0]
    assert jump["severity"] == "info"
    assert "abrupt jump" not in checks(spec([{"duration_seconds": 60, "target_tps": 5},
                                             {"duration_seconds": 120, "target_tps": 100, "ramp": True}]))


def S(**kw):
    return Step(**{**dict(name="s", method="POST", path="/orders"), **kw})


def test_identical_requests_payment_idempotency_and_status_notes():
    static = S(name="create", request={"body": {"sku": "a", "qty": 1}})
    c = checks(spec(GOOD, [static]))
    assert {"identical requests", "creates data", "any success status"} <= c
    varied = S(name="create", expect_status=[201], request={"body": {"sku": "a-{{uuid}}"}})
    assert "identical requests" not in checks(spec(GOOD, [varied]))
    pay = S(name="pay", path="/payments", expect_status=[201], request={"body": {"id": "{{seq}}"}})
    assert "payment without idempotency key" in checks(spec(GOOD, [pay]))
    paid = S(name="pay", path="/payments", expect_status=[201],
             request={"headers": {"Idempotency-Key": "{{uuid}}"}, "body": {"id": "{{seq}}"}})
    assert "payment without idempotency key" not in checks(spec(GOOD, [paid]))
    assert "creates data" not in checks(spec(GOOD))  # a plain GET changes nothing


def test_thin_sla_and_one_worker_for_a_big_peak():
    thin = spec(GOOD, sla={"p95_ms": 300})
    assert "thin SLA" in checks(thin)
    big = spec([{"duration_seconds": 60, "target_tps": 100}, {"duration_seconds": 60, "target_tps": 1200, "ramp": True},
                {"duration_seconds": 120, "target_tps": 1200}], workers=1)
    assert "one worker for a big peak" in checks(big)


def test_summary_lists_warnings_first():
    s = summarize(review_plan(spec([{"duration_seconds": 20, "target_tps": 100}], sla={"p95_ms": 300})))
    assert s.startswith("Review: ") and s.index("[warn]") < s.index("[info]")
