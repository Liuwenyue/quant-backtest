"""Executable fills on completed bars.

A signal uses a finished bar. The position is opened at the next bar's open.
Stops are checked on that entry bar as well as later bars. A stop is touched
when low (long) or high (short) reaches it. An adverse gap fills at the open,
which can be worse than the stop. The same path is also accounted at the
bar's close, because a close-based stop can be traded through.
"""

from __future__ import annotations

from decimal import Decimal

from engine.constants import HOLD_BARS, STOP, TARGET


def _level_hit(side: int, open_: float, high: float, low: float, close: float,
               stop_px: float, target_px: float, mode: str):
    # The open precedes either intrabar extreme. A marketable target
    # receives its limit without assuming any price improvement.
    if side == 1:
        if open_ <= stop_px:
            return open_, "gap_stop"
        if open_ >= target_px:
            return target_px, "target"
        stop_hit = low <= stop_px
        target_hit = high >= target_px
    else:
        if open_ >= stop_px:
            return open_, "gap_stop"
        if open_ <= target_px:
            return target_px, "target"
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
    # Compute levels once in decimal, then compare in the bars' float domain.
    # E.g. 114 * 0.995 in binary falls just below an exact 113.43 touch.
    entry = Decimal(str(frame.iloc[entry_idx]["exec_open"]))
    stop_px = float(entry * (1 - side * Decimal(str(stop))))
    target_px = float(entry * (1 + side * Decimal(str(target))))
    # Count the entry bar. A truncated file cannot cause an early time exit.
    for j in range(entry_idx, entry_idx + hold):
        if j >= len(frame):
            return None
        bar = frame.iloc[j]
        if str(bar["date"]) != day:
            return None
        hit = _level_hit(
            side,
            float(bar["exec_open"]),
            float(bar["exec_high"]),
            float(bar["exec_low"]),
            float(bar["exec_close"]),
            stop_px,
            target_px,
            mode,
        )
        if hit is not None:
            price, reason = hit
            return j, float(price), reason
        if j == entry_idx + hold - 1 or bar.get("session_last", False):
            return j, float(bar["exec_close"]), "time"
    return None
