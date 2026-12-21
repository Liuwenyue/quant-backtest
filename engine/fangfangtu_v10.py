"""Intraday V10 gates. All clocks start at the regular session open."""

from __future__ import annotations

from engine.fangfangtu_patterns import CENT, SCALE, Bar
from engine.fangfangtu_timing import good_signal

V10 = ("V7", "V9.5", "V10.1", "V10.2", "V10.3", "V10.4", "V10.5", "V10_cross")
STYLED = ("V10.5", "V10_cross")
GATES = ("opening", "higher", "always", "climax")


def stage(version):
    return 5 if version in STYLED else int(version[-1])


def combine(bars):
    return Bar(bars[0].o, max(b.h for b in bars), min(b.l for b in bars), bars[-1].c)


def direction(bar):
    # Body at least half of the range, close in its directional outer third.
    if 2 * abs(bar.c - bar.o) < bar.h - bar.l:
        return 0
    return int(good_signal(bar, 1)) - int(good_signal(bar, -1))


def latest(bars, n):
    end = len(bars) // n * n
    if not end:
        return 0
    return direction(combine(bars[end - n : end]))


def session_ema(bars):
    ema = bars[0].c
    values = []
    for bar in bars:
        ema += 2 / 21 * (bar.c - ema)
        values.append(ema)
    return values


def always_in(bars, means=None):
    """Two strong closes beyond the preceding half-hour establish a bias."""
    means = session_ema(bars) if means is None else means
    bias = age = contrary = 0
    for i, bar in enumerate(bars):
        ema = means[i]
        if i < 7:
            continue
        prev = bars[i - 1]
        base = combine(bars[i - 7 : i - 1])
        for sign in (1, -1):
            if (
                good_signal(bar, sign)
                and good_signal(prev, sign)
                and sign * bar.c > sign * prev.c > base.oriented(sign).h
                and sign * (bar.c - ema) > 0
            ):
                if sign != bias:
                    age = 0
                bias = sign
                break
        contrary = contrary + 1 if bias * (bar.c - ema) < 0 else 0
        if contrary >= 2:
            bias = 0
        age = age + 1 if bias else 0
    return bias, age


def phase(bars, side, age):
    if not age:
        return "neutral"
    if age <= 6:
        return "early"
    if age <= 12:
        return "middle"
    # Look for a range expansion in the last three bars, after a long run.
    for i in range(len(bars) - 3, len(bars)):
        b = bars[i].oriented(side)
        base = bars[i - 10 : i]
        if (
            good_signal(b, 1)
            and b.h > combine(base).oriented(side).h
            and 5 * (b.h - b.l) >= sum(x.h - x.l for x in base)
        ):
            return "climax"
    return "late"


def assess(closed, side, means=None):
    """Only completed five-minute bars, through the signal, may be passed."""
    if len(closed) < 13:
        raise ValueError("Need one hour plus signal")
    opening = 0
    if len(closed) >= 18:
        box = combine(closed[:18])
        opening = direction(box)
        if opening * (2 * closed[-1].c - box.h - box.l) <= 0:
            opening = 0
    fast, slow = latest(closed, 3), latest(closed, 12)
    bias, age = always_in(closed, means)
    market = phase(closed, bias, age)
    swing = (bias == side and market in ("early", "middle")) or (
        market == "neutral" and fast == slow == side
    )
    return {
        "open_bias": opening,
        "dir15": fast,
        "dir60": slow,
        "always_in": bias,
        "bias_age": age,
        "phase": market,
        "style": "swing" if swing else "scalp",
        "opening_ok": opening != -side,
        "higher_ok": not (fast == slow == -side),
        "always_ok": bias != -side,
        "climax_ok": market != "climax" or bias != side,
    }


def allowed(info, version):
    return all(info[gate + "_ok"] for gate in GATES[: stage(version)])


def scalp_target(info, side):
    return side * round(info["target"] * SCALE) // CENT * CENT
