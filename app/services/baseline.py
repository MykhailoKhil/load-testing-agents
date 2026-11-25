from sqlalchemy.orm import Session

from app.db.models import TestBaseline, TestRun

# Plain-Python thresholds. shortcut: fixed values, make per-service when noise data exists.
MAX_P95_INCREASE = 0.20
MAX_RPS_DROP = 0.10
MAX_ERROR_RATE_INCREASE = 0.01


def detect_regression(baseline: dict, current: dict) -> dict:
    """Compare two load-result summaries. Callers must compare like with like (same workload)."""
    p95 = current["p95_ms"] / baseline["p95_ms"] - 1 if baseline["p95_ms"] else 0.0
    rps = current["rps"] / baseline["rps"] - 1 if baseline["rps"] else 0.0
    err = current["error_rate"] - baseline["error_rate"]
    flags = []
    if p95 > MAX_P95_INCREASE:
        flags.append("p95 latency increased")
    if rps < -MAX_RPS_DROP:
        flags.append("throughput dropped")
    if err > MAX_ERROR_RATE_INCREASE:
        flags.append("error rate increased")
    return {"p95_change": p95, "rps_change": rps, "error_rate_delta": err,
            "regression": bool(flags), "flags": flags}


def get_baseline(db: Session, service: str, environment: str) -> TestBaseline | None:
    return db.get(TestBaseline, (service, environment))


def set_baseline(db: Session, run: TestRun) -> TestBaseline:
    keep = ("requests", "failures", "error_rate", "rps", "p95_ms", "p99_ms")
    metrics = {k: run.result[k] for k in keep}
    metrics["stages"] = run.spec["stages"]  # only runs with the same workload are comparable
    b = get_baseline(db, run.service, run.environment)
    if b is None:
        b = TestBaseline(service=run.service, environment=run.environment)
        db.add(b)
    b.metrics, b.run_id = metrics, run.id
    db.commit()
    return b
