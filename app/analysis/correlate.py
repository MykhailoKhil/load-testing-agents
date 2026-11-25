"""Did the infrastructure move when the latency broke? Plain Python over two time series."""
import math

MIN_POINTS = 8
LABELS = {"cpu_cores": "CPU usage", "cpu_throttling_ratio": "CPU throttling", "memory_bytes": "Memory"}


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < MIN_POINTS:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None  # a flat series correlates with nothing
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def _value_at(points: list[list[float]], t: float) -> float | None:
    """The last sample at or before t."""
    best = None
    for pt, v in points:
        if pt <= t:
            best = v
        else:
            break
    return best


def correlations(latency: list[list], infra: dict[str, list[list[float]]]) -> dict[str, float]:
    """Pearson r between p95 and each infrastructure series, over the seconds where both exist."""
    out = {}
    for name, pts in infra.items():
        xs, ys = [], []
        for t, _users, p95 in latency:
            v = _value_at(pts, t)
            if p95 is not None and v is not None:
                xs.append(p95)
                ys.append(v)
        r = pearson(xs, ys)
        if r is not None:
            out[name] = round(r, 2)
    return out


def at_breach(infra: dict[str, list[list[float]]], breach_t: float) -> dict[str, dict]:
    """Per metric: the average before the breach vs the average in the 20 s after it began."""
    out = {}
    for name, pts in infra.items():
        before = [v for t, v in pts if t < breach_t]
        after = [v for t, v in pts if breach_t <= t <= breach_t + 20]
        if len(before) >= 2 and after:
            out[name] = {"before": sum(before) / len(before), "at_breach": sum(after) / len(after)}
    return out


def explain(timeline: dict, infra: dict[str, list[list[float]]]) -> list[dict]:
    """Infrastructure findings tied to the latency breach: what moved, by how much, how well it tracks latency."""
    breach = (timeline or {}).get("latency_breach")
    if not breach or not infra:
        return []
    moved, corr = at_breach(infra, breach["t"]), correlations(timeline["series"], infra)
    found = []
    for name, m in moved.items():
        if name not in LABELS:  # e.g. pod_restarts: a counter, handled by its own rule
            continue
        b, a = m["before"], m["at_breach"]
        if name == "cpu_throttling_ratio":
            hit = a - b >= 0.10 and a >= 0.15
            desc = f"{LABELS[name]} went from {b:.0%} to {a:.0%}"
            hyp = "CPU limits may be constraining request processing"
        elif name == "cpu_cores":
            hit = b > 0 and a / b >= 1.5
            desc = f"{LABELS[name]} went from {b:.2f} to {a:.2f} cores"
            hyp = "CPU saturation"
        else:
            hit = b > 0 and a / b >= 1.3
            desc = f"{LABELS[name]} went from {b / 1e6:.0f} MB to {a / 1e6:.0f} MB"
            hyp = "memory pressure (garbage collection, swapping or growth)"
        if hit:
            r = corr.get(name)
            found.append({"metric": name, "description": desc, "correlation": r, "hypothesis": hyp})
    return found
