"""Course extensions. Pattern functions see closed bars in trade coordinates."""

from __future__ import annotations

from dataclasses import dataclass

from engine import fangfangtu_v10 as v10
from engine.fangfangtu_context import bounds, context, regime
from engine.fangfangtu_dynamic import cost_screen
from engine.fangfangtu_management import Policy
from engine.fangfangtu_patterns import CENT, SCALE, outside
from engine.fangfangtu_timing import Setup, good_signal, oriented_trigger

TRADE_FIELDS = ("pattern", "regime", "confirmed_risk", "risk_confirmed_at")
SCREEN_FIELDS = ("pattern", "step", "structure_stop", "objective")


@dataclass(frozen=True)
class Pattern:
    name: str
    step: int
    floor: int
    target: int
    swing: bool


def breakout(bars):
    """Two strong closes through a ten-bar box, or its first retest in three bars."""
    for lag in range(4):
        end = len(bars) - lag
        if end < 12:
            break
        a, b = bars[end - 2 : end]
        if not (b.c > a.c and v10.direction(a) == v10.direction(b) == 1):
            continue
        low, high = bounds(bars[end - 12 : end - 2])
        if a.c <= high or high == low:
            continue
        if lag:
            test = bars[end:]
            if not (test[-1].l <= high < min(x.c for x in test)):
                continue
            if any(x.l <= high for x in test[:-1]):
                continue
        floor = min(x.l for x in bars[end - 2 :])
        return Pattern("retest" if lag else "follow", 1, floor, 2 * high - low, True)


def pullback(bars, side, kind, direction):
    """Count distinct attempts after the most recent local high in the window."""
    if direction != 1 or kind not in ("tight", "broad", "breakout"):
        return None
    window = bars[-13:]
    low, high = bounds(window[:-1])
    peak = max(i for i, b in enumerate(window[:-1]) if b.h == high)
    if window[-1].h >= high:
        return None
    # Each new attempt needs a fresh downswing on a separate completed bar.
    legs = []
    falling = False
    for prev, bar in zip(window[peak:-1], window[peak + 1 :], strict=True):
        if bar.h >= oriented_trigger(prev.h, side):
            falling = False
        elif bar.l < prev.l:
            if not falling:
                legs.append(bar.l)
            else:
                legs[-1] = min(legs[-1], bar.l)
            falling = True
    if not falling or not 1 <= len(legs) <= 3:
        return None
    floor = min(b.l for b in window[peak + 1 :])
    if len(legs) == 1 and (kind == "broad" or 2 * floor < low + high):
        return None
    if kind == "broad" and 2 * floor > low + high:
        return None
    if len(legs) == 3 and not (legs[0] > legs[1] > legs[2]):
        return None
    return Pattern(f"pullback_{len(legs)}", 2, floor, high, kind != "broad")


def range_failure(bars, kind):
    low, high = bounds(bars[-13:-1])
    signal = bars[-1]
    if kind == "range" and signal.l < low < signal.c and 2 * signal.h < low + high:
        return Pattern("range_failure", 3, signal.l, (low + high) // 2, False)


def reversal(bars):
    """Old trend, contrary break, separate test of the old extreme and rejection."""
    for lag in range(2, 7):
        index = len(bars) - 1 - lag
        if index < 12:
            break
        impulse = bars[index]
        if v10.direction(impulse) != 1 or impulse.c <= max(
            b.h for b in bars[index - 3 : index]
        ):
            continue
        prior = bars[index - 12 : index]
        if regime(prior)[1] != -1:
            continue
        low, high = bounds(prior)
        test = bars[index + 1 :]
        bottom = min(b.l for b in test)
        if (
            4 * abs(bottom - low) <= high - low
            and bottom < impulse.l
            and min(b.c for b in test) >= low
            and bars[-1].c > bars[-2].h
        ):
            return Pattern("mtr", 4, bottom, high, True)


def detect(closed, side):
    if len(closed) < 13 or v10.direction(closed[-1]) != side:
        return None
    bars = [b.oriented(side) for b in closed[-19:]]
    pattern = breakout(bars)
    if pattern:
        return pattern
    kind, direction = regime(bars[-13:-1])
    return (
        pullback(bars, side, kind, direction)
        or range_failure(bars, kind)
        or reversal(bars)
    )


def screen_course(bars, times, previous, channel, ema, legacy, decisions):
    """Retain eligible V12.3 plans first. Admit one pattern per activation."""
    orders = dict(legacy)
    rows = {}
    for i in range(13, len(bars)):
        key = times[5 * i]
        if i in legacy:
            rows[key] = dict(
                decisions[key],
                pattern="strict_second",
                step=0,
                structure_stop=legacy[i].stop / SCALE,
            )
            continue
        side = v10.direction(bars[i - 1])
        if not side:
            continue
        closed = bars[:i]
        pattern = detect(closed, side)
        if pattern is None:
            continue
        order = Setup(side, outside(side * pattern.floor, -side))
        info = context(closed, order, channel[i], previous)
        info.update(v10.assess(closed, side, ema[:i]))
        # Use prior session and opening levels only if still ahead. Local
        # resistance is the raw objective of the pullback itself.
        target = pattern.target
        for name in ("previous_level", "opening_level", "session_level"):
            if name in info:
                level = side * round(info[name] * SCALE)
                if level > side * closed[-1].c:
                    target = min(target, level)
        target = target // CENT * CENT
        info.update(
            pattern=pattern.name,
            step=pattern.step,
            structure_stop=order.stop / SCALE,
            good=True,
            signal_bar=times[5 * i - 5],
            valid_from=key,
            side="long" if side == 1 else "short",
            setup_context="trend" if pattern.swing else info["regime"],
            objective=side * target / SCALE,
        )
        info.update(cost_screen(info, Policy("objective", full=target), side))
        if not v10.allowed(info, "V10.4"):
            reason = "background"
        elif info["rejected_level"]:
            reason = "rejected_level"
        elif pattern.step == 2 and side * (closed[-1].c - ema[i - 1]) <= 0:
            reason = "ema"
        elif not info["cost_ok"]:
            reason = "room_after_cost"
        else:
            reason = "eligible"
            orders[i] = order
        rows[key] = dict(info, decision=reason)
    return orders, dict(sorted(rows.items()))


def objective(info, side):
    swing = info["setup_context"] == "trend"
    return Policy(
        "swing" if swing else "scalp",
        full=side * round(info["objective"] * SCALE),
        trail=swing,
    )


def risk_at_confirmation(bars, tape, times, side, entry, first, last, high_first):
    """Post-fill price excursion through two favorable closes. Diagnostic only."""
    worst = entry
    for m in range(first, last):
        op, high, low, close = tape[m]
        path = (op, high, low, close) if high_first else (op, low, high, close)
        vertices = [side * x for x in path]
        if m == first:
            vertices = vertices[next(j for j, x in enumerate(vertices) if x >= entry) :]
        worst = min(worst, *vertices)
        if m % 5 != 4 or m // 5 <= first // 5:
            continue
        a, b = (x.oriented(side) for x in bars[m // 5 - 1 : m // 5 + 1])
        if b.c > a.c > entry and good_signal(a, 1) and good_signal(b, 1):
            return (entry - worst) / SCALE, times[m + 1]
    return None, None
