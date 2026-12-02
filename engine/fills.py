"""Executable fills on completed bars.

A signal uses a finished bar. The position is opened at the next bar's open.
Stops are checked on that entry bar as well as later bars. A stop is touched
when low (long) or high (short) reaches it. An adverse gap fills at the open,
which can be worse than the stop. The same path is also accounted at the
bar's close, because a close-based stop can be traded through.
"""

from __future__ import annotations

from engine.constants import HOLD_BARS, STOP, TARGET


def _level_hit(side: int, entry: float, open_: float, high: float, low: float, close: float, stop: float, target: float, mode: str):
    if side == 1:
        stop_px = entry * (1.0 - stop)
        target_px = entry * (1.0 + target)
        if open_ <= stop_px:
            return open_, "gap_stop"
        stop_hit = low <= stop_px
        target_hit = high >= target_px
    else:
        stop_px = entry * (1.0 + stop)
        target_px = entry * (1.0 - target)
        if open_ >= stop_px:
            return open_, "gap_stop"
        stop_hit = high >= stop_px
        target_hit = low <= target_px
    # Both prints in one bar: the stop is taken. The bar does not say which came first.
    if stop_hit:
        return (stop_px if mode == "stop" else close), "stop"
    if target_hit:
        return (target_px if mode == "stop" else close), "target"
    return None


def walk_exit(frame, entry_idx: int, side: int, day: str, mode: str, stop: float = STOP, target: float = TARGET, hold: int = HOLD_BARS):
    """Return (exit_idx, exit_price, reason) or None if the trade cannot complete."""
    entry = float(frame.iloc[entry_idx]["exec_open"])
    last_idx = None
    last_close = None
    for j in range(entry_idx, entry_idx + hold + 1):
        if j >= len(frame) or str(frame.iloc[j]["date"]) != day:
            break
        # Time stop is the close of the last held bar, not an extra stop check past the hold.
        bar = frame.iloc[j]
        hit = _level_hit(
            side,
            entry,
            float(bar["exec_open"]),
            float(bar["exec_high"]),
            float(bar["exec_low"]),
            float(bar["exec_close"]),
            stop,
            target,
            mode,
        )
        if hit is not None:
            price, reason = hit
            return j, float(price), reason
        last_idx = j
        last_close = float(bar["exec_close"])
        if j == entry_idx:
            continue
    if last_idx is None or last_idx == entry_idx:
        return None
    return last_idx, float(last_close), "time"
