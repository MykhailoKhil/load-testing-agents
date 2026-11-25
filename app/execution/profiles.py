"""Load shapes. The LLM may pick a profile and its numbers; code turns it into stages, so a plan
cannot contain an arbitrary function of time."""
import math

MAX_STAGES = 300
RESOLUTION_SECONDS = 5  # one stage per this many seconds of a sine


def tps_at(stages: list[dict], t: float) -> float | None:
    """The planned TPS `t` seconds into the run, or None when the run is over.

    A `ramp` stage moves linearly from the previous stage's TPS (0 for the first) to its own.
    """
    prev = 0.0
    for st in stages:
        d = st["duration_seconds"]
        if t < d:
            return prev + (st["target_tps"] - prev) * (t / d) if st.get("ramp") else float(st["target_tps"])
        t -= d
        prev = st["target_tps"]
    return None


def users_at(stages: list[dict], t: float, user_rps: float = 1) -> int | None:
    """Virtual users wanted `t` seconds into the run (closed model), or None when the run is over."""
    tps = tps_at(stages, t)
    return None if tps is None else max(1, math.ceil(tps / user_rps))


def expand(kind: str, base_tps: int, peak_tps: int, duration_seconds: int,
           period_seconds: int | None = None, spike_seconds: int | None = None) -> list[dict]:
    """Stages for a sine (smooth cycles from base to peak) or a spike (base, a burst at peak, base)."""
    if kind == "sine":
        step = max(RESOLUTION_SECONDS, math.ceil(duration_seconds / MAX_STAGES))  # keep within MAX_STAGES
        n = max(1, duration_seconds // step)
        stages = []
        for i in range(n):
            phase = 2 * math.pi * (i * step) / period_seconds - math.pi / 2  # starts at base
            tps = base_tps + (peak_tps - base_tps) * (1 + math.sin(phase)) / 2
            stages.append({"duration_seconds": step, "target_tps": max(1, round(tps))})
        return stages
    if kind == "spike":
        side = (duration_seconds - spike_seconds) // 2
        parts = [(side, base_tps), (spike_seconds, peak_tps), (duration_seconds - spike_seconds - side, base_tps)]
        return [{"duration_seconds": d, "target_tps": t} for d, t in parts if d > 0]
    raise ValueError(f"unknown profile {kind!r}")
