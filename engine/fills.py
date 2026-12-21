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


def walk_exit_arrays(
    dates,
    opens,
    highs,
    lows,
    closes,
    session_last,
    entry_idx: int,
    side: int,
    day: str,
    mode: str,
    stop: float = STOP,
    target: float = TARGET,
    hold: int = HOLD_BARS,
):
    """Array-backed exit walk matching ``walk_exit`` bit-for-bit."""
    # Compute levels once in decimal, then compare in the bars' float domain.
    # E.g. 114 * 0.995 in binary falls just below an exact 113.43 touch.
    n_bars = len(opens)
    entry = Decimal(str(float(opens[entry_idx])))
    stop_px = float(entry * (1 - side * Decimal(str(stop))))
    target_px = float(entry * (1 + side * Decimal(str(target))))
    end_idx = entry_idx + hold
    # Count the entry bar. A truncated file cannot cause an early time exit.
    for j in range(entry_idx, end_idx):
        if j >= n_bars:
            return None
        if str(dates[j]) != day:
            return None
        hit = _level_hit(
            side,
            float(opens[j]),
            float(highs[j]),
            float(lows[j]),
            float(closes[j]),
            stop_px,
            target_px,
            mode,
        )
        if hit is not None:
            price, reason = hit
            return j, float(price), reason
        if j == end_idx - 1 or (session_last is not None and bool(session_last[j])):
            return j, float(closes[j]), "time"
    return None


def walk_exit(frame, entry_idx: int, side: int, day: str, mode: str, stop: float = STOP, target: float = TARGET, hold: int = HOLD_BARS):
    """Return (exit_idx, exit_price, reason) or None if the trade cannot complete."""
    dates = frame["date"].astype(str).to_numpy()
    opens = frame["exec_open"].to_numpy(dtype=float)
    highs = frame["exec_high"].to_numpy(dtype=float)
    lows = frame["exec_low"].to_numpy(dtype=float)
    closes = frame["exec_close"].to_numpy(dtype=float)
    session_last = (
        frame["session_last"].fillna(False).to_numpy(dtype=bool)
        if "session_last" in frame.columns
        else None
    )
    return walk_exit_arrays(
        dates,
        opens,
        highs,
        lows,
        closes,
        session_last,
        entry_idx,
        side,
        day,
        mode,
        stop=stop,
        target=target,
        hold=hold,
    )
