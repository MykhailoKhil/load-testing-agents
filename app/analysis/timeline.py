"""Where did it break? Reads Locust's per-second history and finds the load level at which the
latency limit or the error budget was first exceeded. Plain Python; the numbers are measurements."""
import csv
from pathlib import Path

MIN_RUN_SECONDS = 5  # a breach must last this long, so one slow second is not a breaking point
WINDOW = 5
MAX_SERIES_POINTS = 300


def parse_history(path: Path) -> list[dict]:
    rows, t0 = [], None
    with path.open() as f:
        for r in csv.DictReader(f):
            if r["Name"] != "Aggregated":
                continue
            ts = int(r["Timestamp"])
            t0 = ts if t0 is None else t0
            p95 = None if r["95%"] in ("N/A", "") else float(r["95%"])
            rows.append({"t": ts - t0, "abs": ts, "users": int(r["User Count"]), "rps": float(r["Requests/s"]),
                         "fail_rps": float(r["Failures/s"]), "p95": p95})
    return rows


def _first_run(rows: list[dict], bad) -> dict | None:
    run = 0
    for i, r in enumerate(rows):
        run = run + 1 if bad(r) else 0
        if run >= MIN_RUN_SECONDS:
            start = rows[i - MIN_RUN_SECONDS + 1]
            return {"t": start["t"], "users": start["users"], "rps": round(start["rps"], 1)}
    return None


def summarize(rows: list[dict], p95_limit_ms: float, error_cap: float) -> dict:
    live = [r for r in rows if r["users"] > 0]
    avg = [sum(r["rps"] for r in live[i:i + WINDOW]) / WINDOW for i in range(max(0, len(live) - WINDOW + 1))]
    stride = max(1, -(-len(rows) // MAX_SERIES_POINTS))
    return {
        "start_ts": rows[0].get("abs") if rows else None,
        "series": [[r["t"], r["users"], r["p95"]] for r in rows[::stride]],  # compact copy for later correlation
        "seconds": len(live),
        "max_sustained_rps": round(max(avg), 1) if avg else 0.0,
        "latency_breach": _first_run(live, lambda r: r["p95"] is not None and r["p95"] > p95_limit_ms),
        "error_breach": _first_run(live, lambda r: r["rps"] > 0 and r["fail_rps"] / r["rps"] > error_cap),
    }
