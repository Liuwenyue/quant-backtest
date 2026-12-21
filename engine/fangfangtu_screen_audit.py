"""Rebuild screens directly from minute OHLC without production signals."""

from math import ceil, isclose

import numpy as np
import pandas as pd


def classify(hh, ll, closes, opens):
    bull, bear = (closes > opens), (closes < opens)
    if all(
        (closes[-2:] > max(hh[:10]))
        & bull[-2:]
        & (3 * closes[-2:] >= 2 * hh[-2:] + ll[-2:])
    ):
        kind, direction = "breakout", 1
    elif all(
        (closes[-2:] < min(ll[:10]))
        & bear[-2:]
        & (3 * closes[-2:] <= 2 * ll[-2:] + hh[-2:])
    ):
        kind, direction = "breakout", -1
    else:
        top = max(hh[6:]) - max(hh[:6])
        bottom = min(ll[6:]) - min(ll[:6])
        if top * bottom > 0:
            direction = int(np.sign(top))
            movement = np.abs(np.diff(np.r_[opens[0], closes])).sum()
            down = np.diff(ll) < 0 if direction == 1 else np.diff(hh) > 0
            prolonged = any(down[:-2] & down[1:-1] & down[2:])
            strong = (
                movement > 0 and 5 * direction * (closes[-1] - opens[0]) >= 2 * movement
            )
            kind = "tight" if strong and not prolonged else "broad"
        else:
            direction = 0
            kind = "congestion" if 6 * (max(hh) - min(ll)) <= sum(hh - ll) else "range"
    return kind, direction


def verify_multi(r, tape, start, side):
    """Rebuild V10 clocks and trend state from the signal cutoff in raw minutes."""

    def direction(q):
        op, hi, lo, cl = q[0, 0], max(q[:, 1]), min(q[:, 2]), q[-1, 3]
        if 2 * abs(cl - op) < hi - lo:
            return 0
        if cl > op and 3 * cl >= 2 * hi + lo:
            return 1
        return -1 if cl < op and 3 * cl <= 2 * lo + hi else 0

    opening = 0
    if start >= 90:
        opening = direction(tape[:90])
        if (
            opening * (2 * tape[start - 1, 3] - max(tape[:90, 1]) - min(tape[:90, 2]))
            <= 0
        ):
            opening = 0
    assert r.open_bias == opening and r.opening_ok == (opening != -side)
    fast, slow = [
        direction(tape[start - start % n - n : start - start % n]) for n in (15, 60)
    ]
    assert (r.dir15, r.dir60) == (fast, slow) and r.higher_ok == (
        fast != -side or slow != -side
    )
    a = tape[:start].reshape(-1, 5, 4)
    hi, lo = a[:, :, 1].max(axis=1), a[:, :, 2].min(axis=1)
    op, cl = a[:, 0, 0], a[:, -1, 3]
    ema = pd.Series(cl).ewm(span=20, adjust=False).mean().to_numpy()
    up = (cl > op) & (3 * cl >= 2 * hi + lo)
    down = (cl < op) & (3 * cl <= hi + 2 * lo)
    bias = 0
    origin = None
    for i in range(7, len(a)):
        old = bias
        if (
            up[i - 1 : i + 1].all()
            and cl[i] > cl[i - 1] > max(hi[i - 7 : i - 1])
            and cl[i] > ema[i]
        ):
            bias = 1
        elif (
            down[i - 1 : i + 1].all()
            and cl[i] < cl[i - 1] < min(lo[i - 7 : i - 1])
            and cl[i] < ema[i]
        ):
            bias = -1
        elif bias and np.all(bias * (cl[i - 1 : i + 1] - ema[i - 1 : i + 1]) < 0):
            bias = 0
        if old != bias:
            origin = i
    age = len(a) - origin if bias else 0
    assert (r.always_in, r.bias_age) == (bias, age) and r.always_ok == (bias != -side)
    label = (
        "neutral"
        if not bias
        else "early"
        if age <= 6
        else "middle"
        if age <= 12
        else "late"
    )
    if age > 12:
        strong, edge = (up, hi) if bias > 0 else (down, -lo)
        for i in range(len(a) - 3, len(a)):
            if (
                strong[i]
                and edge[i] > max(edge[i - 10 : i])
                and 5 * (hi[i] - lo[i]) >= sum(hi[i - 10 : i] - lo[i - 10 : i])
            ):
                label = "climax"
    assert r.phase == label and r.climax_ok == (label != "climax" or bias != side)
    swing = (0 < age <= 12 and bias == side) or (bias == 0 and fast == slow == side)
    assert r.style == ("swing" if swing else "scalp")
    entry = round(r.entry_stop * 10000) * side
    risk = entry - round(r.initial_stop * 10000) * side
    reward = round(r.target * 10000) * side // 100 * 100 - entry
    assert r.style_cost_ok == ((reward - risk - 400) * 10000 >= 12 * abs(entry))


def verify_quality(r, blocks, side, entry):
    """Check V11 price tests independently, using completed minute blocks only."""
    hi, lo = (1, 2) if side == 1 else (2, 1)
    h, l = blocks[:, :, hi].max(axis=1), blocks[:, :, lo].min(axis=1)
    o, c = blocks[:, 0, 0], blocks[:, -1, 3]
    a, b = int(r.first_index), int(r.failed_index)
    assert 3 <= a < b < len(c)
    pivot = l[a - 1]
    bounce = max(h[a:b])
    low = min(l[b:])
    w = slice(-13, -1)
    amplitude = sum(h[w] - l[w]) / 12
    assert r.legs_ok == all(
        d >= amplitude / 2
        for d in (max(h[a - 3 : a - 1]) - pivot, bounce - pivot, bounce - low)
    )
    assert r.edge_ok == (r.regime != "range" or 3 * entry <= 2 * min(l[w]) + max(h[w]))
    ema = pd.Series(c).ewm(span=20, adjust=False).mean().to_numpy()
    above = l > ema
    count = anchor = 0
    for j in range(5, len(c)):
        if above[j - 5 : j + 1].all():
            anchor = anchor + 1 if j >= 6 and above[j - 6] else 6
            count = 0
        elif anchor and above[j - 1] and not above[j]:
            count += 1
    assert (r.clear_bars, r.ema_touch, r.ema_reclaim) == (
        anchor,
        count,
        c[-1] > ema[-1],
    )
    assert r.ema_ok == (
        r.regime == "range" or not count or (count < 3 and c[-1] > ema[-1])
    )
    gap = any(
        c[i] > o[i]
        and 3 * c[i] >= 2 * h[i] + l[i]
        and min(c[i], min(l[i + 1 :])) > max(h[i - 6 : i])
        for i in range(max(6, len(c) - 12), len(c) - 1)
    )
    micro = abs(low - pivot) <= amplitude / 4 and bounce - pivot >= amplitude / 2
    assert (r.gap_open, r.micro_double, r.recovered) == (gap, micro, c[-1] > pivot)
    assert r.pattern_ok == (r.regime != "broad" or r.always_in == side or gap or micro)
    assert r.trap_ok == (r.always_in == side or gap or c[-1] > pivot)
    if hasattr(r, "setup_context"):
        trend = r.regime in ("breakout", "tight") or (
            r.regime == "broad" and r.always_in == side
        )
        assert r.setup_context == ("trend" if trend else r.regime)
        assert r.trend_ok == (not trend or r.ema_ok)
        strong = 2 * (c[-1] - o[-1]) >= h[-1] - l[-1] and r.good
        assert r.reversal_ok == (trend or (strong and c[-1] > pivot))


def verify_context(r, tape, clock, previous):
    """Only minutes strictly before order activation may determine the screen."""
    start = clock[r.valid_from]
    assert start >= 65 and start % 5 == 0 and clock[r.signal_bar] == start - 5
    side = 1 if r.side == "long" else -1
    prior = tape[: start - 5]
    signal = tape[start - 5 : start]
    high_index = 1 if side == 1 else 2
    low_index = 2 if side == 1 else 1
    assert round(r.window_high * 10000) == max(prior[-60:, 1])
    assert round(r.window_low * 10000) == min(prior[-60:, 2])
    assert round(r.session_level * 10000) * side == max(prior[:, high_index] * side)
    assert round(r.local_level * 10000) * side == max(prior[-60:, high_index] * side)
    if previous is None:
        assert pd.isna(r.previous_level)
    else:
        assert round(r.previous_level * 10000) == previous[side == 1]
    if start >= 90:
        assert round(r.opening_level * 10000) * side == max(
            tape[:90, high_index] * side
        )
    else:
        assert pd.isna(r.opening_level)
    op, close = signal[0, 0] * side, signal[-1, 3] * side
    high, low = max(signal[:, high_index] * side), min(signal[:, low_index] * side)
    assert r.good == (close > op and 3 * (close - low) >= 2 * (high - low))
    entry = (ceil(high / 100) + 1) * 100
    assert entry == round(r.entry_stop * 10000) * side
    levels = [r.local_level, r.session_level, r.opening_level, r.previous_level]
    nearby = [
        side * round(p * 10000)
        for p in levels
        if pd.notna(p) and side * round(p * 10000) >= close
    ]
    if nearby:
        risk = entry - side * round(r.initial_stop * 10000)
        assert risk > 0 and min(nearby) == round(r.target * 10000) * side
        assert isclose(r.room_r, (min(nearby) - entry) / risk, abs_tol=1e-12)
        assert r.room_ok == (min(nearby) - entry >= risk)
    else:
        assert pd.isna(r.target) and not r.room_ok
    # Reconstruct from minute extrema rather than calling the signal generator.
    blocks = prior[-60:].reshape(12, 5, 4)
    hh = blocks[:, :, 1].max(axis=1)
    ll = blocks[:, :, 2].min(axis=1)
    closes = blocks[:, -1, 3]
    opens = blocks[:, 0, 0]
    kind, direction = classify(hh, ll, closes, opens)
    assert r.regime == kind and r.relative_direction == side * direction
    floor, ceiling = (min(ll), max(hh)) if side == 1 else (-max(hh), -min(ll))
    if start <= 90:
        level, begin = r.previous_level, start - 15
    else:
        level, begin = r.opening_level, max(90, start - 15)
    reject = False
    if pd.notna(level):
        boundary = side * round(level * 10000)
        for m in range(begin, start, 5):
            if (
                max(tape[m : m + 5, high_index] * side) >= boundary
                and max(close, tape[m + 4, 3] * side) < boundary
            ):
                reject = True
    assert r.rejected_level == reject
    if direction * side < 0:
        expected = "countertrend"
    elif kind == "congestion":
        expected = "congestion"
    elif kind == "range" and (
        3 * low > 2 * floor + ceiling or 2 * entry > floor + ceiling
    ):
        expected = "range_position"
    elif kind == "broad" and 2 * low > floor + ceiling:
        expected = "shallow_pullback"
    elif reject:
        expected = "failed_previous" if start <= 90 else "failed_opening"
    else:
        expected = "pass"
    assert r.location == expected
    allowed = r.good and r.location == "pass" and r.room_ok
    assert allowed == (r.decision in ("eligible", "in_position"))
    assert (r.decision == "eligible") == pd.notna(r.V7_status)
    if hasattr(r, "cost_ok"):
        if not allowed:
            assert pd.isna(r.cost_ok) and pd.isna(r.net_room_r)
            return
        target = (side * round(r.target * 10000) // 100) * 100
        if kind == "breakout":
            top, base = (
                (max(hh[:10]), min(ll[:10]))
                if side == 1
                else (-min(ll[:10]), -max(hh[:10]))
            )
            target = max((2 * top - base) // 100 * 100, entry + 100)
        mid = (floor + ceiling) // 200 * 100
        failed = kind == "broad" and low < floor < close < ceiling
        reward = target - entry
        if (kind == "range" or failed) and entry < mid < target:
            reward = (mid + target) / 2 - entry
        expenses = 200 + abs(entry) * 0.0006
        ratio = (reward - expenses) / (risk + expenses)
        assert isclose(r.net_room_r, ratio, abs_tol=1e-12)
        if hasattr(r, "open_bias") and r.cost_ok:
            verify_multi(r, tape, start, side)
            if hasattr(r, "first_index") and all(
                (r.opening_ok, r.higher_ok, r.always_ok, r.climax_ok)
            ):
                verify_quality(r, tape[:start].reshape(-1, 5, 4) * side, side, entry)
        assert r.cost_ok == (ratio >= 1 or isclose(ratio, 1, abs_tol=1e-12, rel_tol=0))
