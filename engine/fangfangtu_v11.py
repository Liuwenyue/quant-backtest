"""V11. Evaluate closed bars in trade coordinates, gated by V10.4."""

from __future__ import annotations

from engine.fangfangtu_patterns import SCALE
from engine.fangfangtu_timing import good_signal
from engine.fangfangtu_v10 import session_ema

GATES = ("legs_ok", "edge_ok", "ema_ok", "pattern_ok", "trap_ok")
STEPS = tuple(f"V11.{n}" for n in range(1, 7))
SOLO = tuple(f"V11_only{n}" for n in range(1, 7))
RUNNERS = ("V11.6", "V11_only6", "V11_cross")
VERSIONS = ("V7", "V10.4", *STEPS, *SOLO, "V11_cross")
FIELDS = (
    "first_index",
    "failed_index",
    "ema_touch",
    "clear_bars",
    "ema_reclaim",
    "gap_open",
    "micro_double",
    "recovered",
    *GATES,
)


def allowed(row, version):
    if version in SOLO:
        n = SOLO.index(version)
        return n == 5 or row[GATES[n]]
    count = 5 if version == "V11_cross" else STEPS.index(version) + 1
    return all(row[k] for k in GATES[:count])


def ema_tests(bars, means=None, side=1):
    """Count distinct EMA tests since the last six-bar clear run, not minutes."""
    if means is None:
        means = session_ema(bars)
        side = 1
    clear = anchor = tests = 0
    for i, b in enumerate(bars):
        ema = side * means[i]
        if b.l > ema:
            clear += 1
            if clear >= 6:
                anchor, tests = clear, 0
        else:
            if clear and anchor:
                tests += 1
            clear = 0
    return tests, anchor, bars[-1].c > ema


def open_gap(bars):
    """Break of six-bar resistance and a strictly unfilled pullback above it."""
    for k in range(max(6, len(bars) - 12), len(bars) - 1):
        ceiling = max(b.h for b in bars[k - 6 : k])
        if (
            good_signal(bars[k], 1)
            and bars[k].c > ceiling
            and min(b.l for b in bars[k + 1 :]) > ceiling
        ):
            return True
    return False


def assess(closed, order, info, means=None):
    first, failed = order.first, order.failed
    if not (len(closed) >= 13 and 3 <= first < failed < len(closed)):
        raise ValueError("Missing pullback history")
    side = order.side
    bars = [b.oriented(side) for b in closed]
    window = bars[-13:-1]
    total = sum(b.h - b.l for b in window)
    low, high = min(b.l for b in window), max(b.h for b in window)
    entry = side * round(info["entry_stop"] * SCALE)
    pivot = bars[first - 1].l
    peak = max(b.h for b in bars[first - 3 : first - 1])
    bounce = max(b.h for b in bars[first:failed])
    retest = min(b.l for b in bars[failed:])
    legs = min(peak - pivot, bounce - pivot, bounce - retest)
    tests, clear, reclaim = ema_tests(bars, means, side)
    micro = 48 * abs(retest - pivot) <= total and 24 * (bounce - pivot) >= total
    gap = open_gap(bars)
    recovered = bars[-1].c > pivot
    sideways = info["regime"] == "range"
    aligned = info["always_in"] == side
    return {
        "first_index": first,
        "failed_index": failed,
        "ema_touch": tests,
        "clear_bars": clear,
        "ema_reclaim": reclaim,
        "gap_open": gap,
        "micro_double": micro,
        "recovered": recovered,
        "legs_ok": 24 * legs >= total,
        "edge_ok": not sideways or 3 * (entry - low) <= high - low,
        "ema_ok": sideways or tests == 0 or (tests <= 2 and reclaim),
        "pattern_ok": info["regime"] != "broad" or aligned or gap or micro,
        "trap_ok": aligned or gap or recovered,
    }
