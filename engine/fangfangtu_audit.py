"""Cross-check timed order exports against raw minutes, without calling the matcher."""

from __future__ import annotations

import argparse
from math import ceil, isclose
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu_compare import load_panel, session_rows
from engine.fangfangtu_expand import PRICE, SPLITS


def verify_order(r, tape, clock):
    side = 1 if r.side == "long" else -1
    start = clock[r.valid_from]
    assert start % 5 == 0 and start >= 55
    assert clock[r.signal_bar] == start - 5 and clock[r.valid_through] == start + 4
    highs = tape[:, 1 if side == 1 else 2] * side
    lows = tape[:, 2 if side == 1 else 1] * side
    extreme = max(highs[start - 5 : start])
    assert extreme == side * round(r.extreme * 10000)
    price = (ceil(extreme / 100) + 1) * 100
    assert price == side * round(r.entry_stop * 10000)
    stop = side * round(r.initial_stop * 10000)
    channel = (ceil(min(lows[start - 50 : start]) / 100) - 1) * 100
    if (
        r.version.startswith(("V6", "V7", "V8", "V9", "V10", "V11", "V12"))
        or r.version == "V4"
    ):
        first, fail = clock[r.first_bar], clock[r.failure_bar]
        assert first < fail < start
        assert (
            max(highs[first : first + 5])
            >= (ceil(max(highs[first - 5 : first]) / 100) + 1) * 100
        )
        first_low = min(lows[first - 5 : first])
        assert min(lows[fail : fail + 5]) < first_low
        assert all(lows[first + 5 : fail] >= first_low)
        for k in range(fail + 5, start, 5):
            assert max(highs[k : k + 5]) < (ceil(max(highs[k - 5 : k]) / 100) + 1) * 100
    if r.version.startswith(("V6", "V7", "V8", "V9", "V10", "V11", "V12")):
        structure = round(r.structure_stop * 10000) * side
        assert structure < min(lows[first - 5 : start])
        assert stop == max(channel, structure)
        if r.version != "V6_stop":
            risk = (price - structure + 200) / abs(price) + 0.0006
            assert isclose(r.fraction, min(1, 0.005 / risk))
    else:
        assert stop == channel
    # Walk actual OHLC vertices in the primary path, in chronological order.
    for m in range(start, start + 5):
        for j, value in enumerate(tape[m]):
            if side * value >= price:
                fill = value if j == 0 else price * side
                assert r.status == "filled" and clock[r.event_time] == m
                assert round(r.fill * 10000) == fill
                return
            if r.version != "V6_keep" and side * value <= stop:
                assert (
                    r.status == "invalidated"
                    and clock[r.event_time] == m
                    and pd.isna(r.fill)
                )
                return
    assert (
        r.status == "expired" and clock[r.event_time] == start + 4 and pd.isna(r.fill)
    )


def verify_exit(r, tape, clock):
    # Orient both directions as longs. Replay only the path after the fill.
    side = 1 if r.side == "long" else -1
    first = clock[r.entry_time]
    structure = (
        round(r.structure_stop * 10000) * side if pd.notna(r.structure_stop) else None
    )
    for m in range(first, len(tape)):
        if m == first or m % 5 == 0:
            start = m - m % 5
            low = min(tape[start - 50 : start, 2 if side == 1 else 1] * side)
            stop = (ceil(low / 100) - 1) * 100
            reason = "channel"
            if structure is not None and structure >= stop:
                stop, reason = structure, "structure"
        path = tape[m] * side
        if m == first:
            level = round(r.entry_stop * 10000) * side
            k = next(i for i, x in enumerate(path) if x >= level)
            path = path[k:]
        if min(path) <= stop:
            assert clock[r.exit_time] == m and r.reason == reason
            assert round(r.exit * 10000) * side == min(path[0], stop)
            return
    assert r.reason == "session_close" and clock[r.exit_time] == len(tape) - 1
    assert round(r.exit * 10000) == tape[-1, 3]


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


def verify_managed_exit(r, tape, clock, screen):
    """Rebuild resting limits and all actual fills from the minute export."""
    sign = 1 if r.side == "long" else -1
    q = tape * sign
    hi, lo = (1, 2) if sign == 1 else (2, 1)
    start = clock[r.valid_from]
    first = clock[r.entry_time]
    entry = round(r.entry * 10000) * sign
    structure = round(r.structure_stop * 10000) * sign
    prior = q[start - 65 : start - 5]
    half = full = None
    kind = screen.regime
    if r.version.startswith(("V10", "V11", "V12")):
        for key in (
            "open_bias",
            "dir15",
            "dir60",
            "always_in",
            "phase",
            "style",
            "bias_age",
        ):
            assert getattr(screen, key) == getattr(r, key)
    if r.version.startswith(("V11", "V12")):
        assert (
            clock[r.first_bar] == screen.first_index * 5
            and clock[r.failure_bar] == screen.failed_index * 5
        )
        for key in (
            "first_index",
            "failed_index",
            "ema_touch",
            "clear_bars",
            "ema_reclaim",
            "gap_open",
            "micro_double",
            "recovered",
            "legs_ok",
            "edge_ok",
            "ema_ok",
            "pattern_ok",
            "trap_ok",
        ):
            assert getattr(r, key) == getattr(screen, key)
    if r.version.startswith("V12") or (
        r.version == "V11_only4" and hasattr(screen, "setup_context")
    ):
        for key in ("setup_context", "trend_ok", "reversal_ok"):
            assert getattr(r, key) == getattr(screen, key)
    if r.version in ("V10.5", "V10_cross"):
        kind = screen.style
        if kind == "scalp":
            full = sign * round(screen.target * 10000) // 100 * 100
            if full <= entry:
                kind, full = "gap", None
    elif r.version == "V8_early":
        kind = "original"
    elif kind == "breakout":
        box = prior[:50]
        projection = 2 * max(box[:, hi]) - min(box[:, lo])
        full = max(projection // 100, ceil(entry / 100) + 1) * 100
    elif kind != "tight":
        bottom, top = min(prior[:, lo]), max(prior[:, hi])
        if min(q[start - 5 : start, lo]) < bottom < q[start - 1, 3] < top:
            kind = "failed_break"
        full = (sign * round(screen.target * 10000) // 100) * 100
        mid = ((bottom + top) // 200) * 100
        if full <= entry:
            kind, full = "gap", None
        elif kind in ("range", "failed_break") and entry < mid < full:
            half = mid
    fixed = r.version in ("V12_1R", "V12_1R_cross")
    if fixed:
        half = None
        full = ceil((2 * entry - sign * round(r.initial_stop * 10000)) / 100) * 100
    assert kind == r.exit_model

    def check_price(value, expected):
        if expected is None:
            assert pd.isna(value)
        else:
            assert round(value * 10000) * sign == expected

    check_price(r.half_limit, half)
    check_price(r.full_limit, full)
    # Compare the first possible fill for each leg, including gap and stop priority.
    taken = None
    swing = None
    strict = r.version in (
        "V8_cross",
        "V9_cross",
        "V10_cross",
        "V11_cross",
        "V12_cross",
        "V12_1R_cross",
    )
    patient = (
        fixed or r.version in ("V12.3", "V12_exit", "V12_cross")
    ) and screen.setup_context == "trend"
    runner = r.version in ("V11.6", "V11_only6", "V11_cross")
    stage = (
        5
        if r.version == "V9_cross" or r.version.startswith(("V10", "V11", "V12"))
        else int(r.version[-1])
        if r.version.startswith("V9.")
        else 0
    )
    touched = confirmed = None
    half_px = half
    half_reason = None
    strong_reviews = 0
    last_regime = "initial"
    trigger = sign * round(r.entry_stop * 10000)
    first_vertex = next(k for k, x in enumerate(q[first]) if x >= trigger)
    marks = [entry]

    def mark(value):
        # Mark the position including any realized half. Ignore pre-entry and post-exit extremes.
        marks.append(value if taken is None else (half_px + value) / 2)

    for m in range(first, len(q)):
        block = m - m % 5
        action = None
        if m == first or block == m:
            channel = (ceil(min(q[block - 50 : block, lo]) / 100) - 1) * 100
            levels = [(structure, "structure"), (channel, "channel")]
            trend = False
            if stage and block > start:
                values = tape[block - 60 : block].reshape(12, 5, 4)
                rolling, direction = classify(
                    values[:, :, 1].max(axis=1),
                    values[:, :, 2].min(axis=1),
                    values[:, -1, 3],
                    values[:, 0, 0],
                )
                last_regime = f"{rolling}/{direction * sign}"
                if rolling in ("tight", "breakout"):
                    trend = direction == sign
                    strong_reviews += int(trend)
                    if not trend:
                        action = "opposite_trend"
                x, y = q[block - 6, 3], q[block - 1, 3]
                if not action and touched is not None and confirmed is None:
                    if y <= full:
                        action = "failed_level"
                    elif block >= touched + 10:
                        strong = True
                        for bar in np.split(q[block - 10 : block], 2):
                            c = bar[-1, 3]
                            strong &= c > bar[0, 0] and 3 * c >= 2 * max(
                                bar[:, hi]
                            ) + min(bar[:, lo])
                        if strong and y > x > full:
                            confirmed = block
                        else:
                            action = "weak_follow"
                if not action and stage >= 4:
                    recent = q[block - 5 : block]
                    if confirmed is not None and y <= full:
                        action = "lost_level"
                    elif (
                        block >= start + 10
                        and x > entry > y
                        and y < recent[0, 0]
                        and 3 * y <= max(recent[:, hi]) + 2 * min(recent[:, lo])
                    ):
                        action = "failed_entry"
                    elif (
                        runner
                        and taken is not None
                        and touched is None
                        and y < half
                        and y < recent[0, 0]
                        and 3 * y <= max(recent[:, hi]) + 2 * min(recent[:, lo])
                    ):
                        action = "lost_midpoint"
                    if (
                        patient
                        and touched is None
                        and block >= start + 10
                        and action in (None, "failed_entry")
                    ):
                        closes = pd.Series(q[4:block:5, 3])
                        means = closes.ewm(span=20, adjust=False).mean()
                        below = (closes < means) & (closes < q[:block:5, 0])
                        action = "lost_ema" if below.iloc[-2:].all() else None
            if (
                trend
                or (runner and taken is not None)
                or kind in ("tight", "breakout", "swing")
            ) and block >= start + 15:
                left, center, right = np.split(q[block - 15 : block], 3)
                pivot = min(center[:, lo])
                if pivot < min(min(left[:, lo]), min(right[:, lo])) and right[
                    -1, 3
                ] > max(center[:, hi]):
                    update = ((pivot - 1) // 100) * 100
                    swing = update if swing is None else max(swing, update)
            if swing is not None:
                levels.append((swing, "swing_stop"))
            stop, cause = max(levels, key=lambda x: x[0])
        early = (
            r.version != "V8_target"
            and not (patient and touched is None)
            and m == start + 10
            and max(q[start + 4, 3], q[start + 9, 3]) < entry
        )
        for j, p in enumerate(q[m]):
            if m == first and j < first_vertex:
                continue
            if taken is not None and entry > stop:
                stop, cause = entry, "breakeven"
            if p <= stop:
                px, reason = (p if j == 0 else stop), cause
                break
            if action or early:
                px, reason = p, action or "no_follow"
                break
            if taken is None and half is not None and p >= half + strict:
                mark(half)
                taken = m
                half_reason = "midpoint"
            if full is not None and p >= full + strict:
                if fixed:
                    px, reason = full, "one_r"
                    break
                if stage < 2 or kind == "scalp":
                    px, reason = full, "measured" if kind == "breakout" else "target"
                    break
                if touched is None:
                    touched = block
                    if stage >= 3 and taken is None:
                        mark(full)
                        taken, half_px, half_reason = m, full, "level_half"
            mark(p)
            if m == len(q) - 1 and j == 3:
                px, reason = p, "session_close"
                break
        else:
            continue
        assert clock[r.exit_time] == m and r.reason == reason
        if stage:
            assert r.last_regime == last_regime and r.reviews == (block - start) // 5
            assert strong_reviews == r.strong_reviews
            assert (clock[r.touch_bar] if pd.notna(r.touch_bar) else None) == touched
            assert (
                clock[r.confirmed_at] if pd.notna(r.confirmed_at) else None
            ) == confirmed
            assert (r.half_reason if pd.notna(r.half_reason) else None) == half_reason
        mark(px)
        check_price(r.last_price, px)
        if taken is not None:
            assert clock[r.half_time] == taken
            check_price(r.half_price, half_px)
            px = (half_px + px) / 2
        else:
            assert pd.isna(r.half_time) and pd.isna(r.half_price)
        assert isclose(px * sign / 10000, r.exit, rel_tol=0, abs_tol=1e-12)
        risk = entry - sign * round(r.initial_stop * 10000)
        assert risk > 0 and px == marks[-1]
        return {
            "mfe_r": (max(marks) - entry) / risk,
            "mae_r": (entry - min(marks)) / risk,
            "gross_r": (px - entry) / risk,
            "net_r": r.net * abs(entry) / r.fraction / risk,
            "giveback_r": (max(marks) - px) / risk,
        }
    raise AssertionError("Missing final fill")


def verify_availability(screens, trades, versions):
    """A qualifying order is skipped only while that version holds a position."""
    for v in versions:
        ends = {
            (t.symbol, t.date, t.valid_from): t.exit_time
            for t in trades[trades.version == v].itertuples()
        }
        busy = {}
        selected = screens.assign(submitted=screens[v + "_status"])
        for row in selected.sort_values(["symbol", "date", "valid_from"]).itertuples():
            key = row.symbol, row.date
            eligible = row.decision in ("eligible", "in_position")
            if v in ("V8_cost", "V9.5", "V9_cross"):
                eligible = eligible and row.cost_ok
            if v.startswith("V10"):
                gates = (
                    row.opening_ok,
                    row.higher_ok,
                    row.always_ok,
                    row.climax_ok,
                    row.style_cost_ok,
                )
                n = 5 if v == "V10_cross" else int(v[-1])
                eligible = eligible and row.cost_ok and all(gates[:n])
            if v.startswith(("V11", "V12")) and eligible:
                eligible = (
                    row.cost_ok
                    and row.opening_ok
                    and row.higher_ok
                    and row.always_ok
                    and row.climax_ok
                )
                if eligible and v.startswith("V12"):
                    eligible = row.pattern_ok
                    if v not in ("V12_signal", "V12_exit"):
                        eligible = eligible and row.trend_ok
                    if v not in ("V12.1", "V12_exit"):
                        eligible = eligible and row.reversal_ok
                elif eligible:
                    gates = [
                        row.legs_ok,
                        row.edge_ok,
                        row.ema_ok,
                        row.pattern_ok,
                        row.trap_ok,
                        True,
                    ]
                    n = 6 if v == "V11_cross" else int(v[-1])
                    eligible = gates[n - 1] if "only" in v else all(gates[:n])
            allowed = eligible and row.valid_from > busy.get(key, "")
            status = row.submitted
            assert pd.notna(status) == allowed
            if status == "filled":
                busy[key] = ends[(*key, row.valid_from)]


def audit(panel, cache, out):
    frames, calendar, _ = load_panel(panel, cache)
    orders = pd.read_csv(out / f"{panel}_orders.csv")
    trades = pd.read_csv(out / f"{panel}_trades.csv")
    stats = pd.read_csv(out / f"{panel}_summary.csv")
    grouped = orders.groupby(["symbol", "date"]).indices
    timed = trades[~trades.version.isin(["V1", "V2"])]
    exits = timed.groupby(["symbol", "date"]).indices
    screens = None
    if "V7" in set(stats.version):
        screens = pd.read_csv(out / f"{panel}_decisions.csv")
        if set(stats.version).intersection(("V8", "V10.5", "V11.6")):
            verify_availability(screens, trades, stats.version.unique())
        screen_days = screens.groupby(["symbol", "date"]).indices
        keys = ["symbol", "date", "valid_from", "side", "entry_stop", "initial_stop"]
        for version in stats.version.unique():
            status = version + "_status"
            submitted = screens[screens[status].notna()].rename(
                columns={status: "status"}
            )
            expected = orders[orders.version == version]
            pd.testing.assert_frame_equal(
                submitted[[*keys, "status"]].reset_index(drop=True),
                expected[[*keys, "status"]].reset_index(drop=True),
                check_dtype=False,
            )
    trade_fields = [
        "version",
        "symbol",
        "date",
        "side",
        "valid_from",
        "entry_time",
        "entry",
        "initial_stop",
        "exit_time",
        "exit",
        "reason",
        "net",
        "setup_context",
    ]
    excursions = []
    examined = 0
    checked = 0
    closed = 0
    for symbol, frame in frames:
        previous = None
        for day, rows, reason, reset in session_rows(frame, calendar):
            if reset:
                previous = None
            if reason:
                previous = None
                continue
            if screens is None and (symbol, day) not in grouped:
                continue
            tape = np.rint(rows[PRICE].to_numpy() * 10000).astype("int64")
            clock = {t: i for i, t in enumerate(rows.index.strftime("%H:%M"))}
            if screens is not None:
                split, ratio = SPLITS.get(symbol, (None, 1))
                factor = ratio if split == day else 1
                levels = (
                    None
                    if previous is None
                    else tuple(round(x * 10000 / factor) for x in previous)
                )
                references = {}
                for r in screens.iloc[screen_days.get((symbol, day), [])].itertuples():
                    verify_context(r, tape, clock, levels)
                    references[r.valid_from] = r
                    examined += 1
                previous = (rows.low.min(), rows.high.max())
            for r in orders.iloc[grouped.get((symbol, day), [])].itertuples():
                verify_order(r, tape, clock)
                checked += 1
            for r in timed.iloc[exits.get((symbol, day), [])].itertuples():
                if r.version.startswith(("V8", "V9", "V10", "V11", "V12")):
                    path = verify_managed_exit(r, tape, clock, references[r.valid_from])
                    if r.version.startswith("V12") or (
                        r.version == "V11_only4" and "V12.3" in set(stats.version)
                    ):
                        excursions.append(
                            {**{k: getattr(r, k) for k in trade_fields}, **path}
                        )
                else:
                    verify_exit(r, tape, clock)
                closed += 1
    if "V12.3" in set(stats.version):
        expected = trades.version.str.startswith("V12") | trades.version.eq("V11_only4")
        assert len(excursions) == expected.sum()
        columns = [*trade_fields, "mfe_r", "mae_r", "gross_r", "net_r", "giveback_r"]
        pd.DataFrame(excursions, columns=columns).to_csv(
            out / f"{panel}_excursions.csv", index=False
        )
    if screens is not None:
        assert examined == len(screens)
        print(panel, "context screens", examined, "OK")
    assert closed == len(timed)
    assert checked == len(orders)
    keys = [
        "symbol",
        "date",
        "version",
        "side",
        "signal_bar",
        "entry_time",
        "entry",
        "fraction",
    ]
    filled = orders[orders.status == "filled"].rename(
        columns={"event_time": "entry_time", "fill": "entry"}
    )
    if set(stats.version).intersection(("V8", "V10.5", "V11.6")):
        keys.extend(
            [
                "valid_from",
                "valid_through",
                "entry_stop",
                "initial_stop",
                "structure_stop",
            ]
        )
    pd.testing.assert_frame_equal(
        filled[keys].reset_index(drop=True), timed[keys].reset_index(drop=True)
    )
    sides = np.where(trades.side == "long", 1, -1)
    net = ((trades.exit / trades.entry - 1) * sides - 0.0006) * trades.fraction
    np.testing.assert_allclose(net, trades.net, rtol=0, atol=1e-12)
    if set(stats.version).intersection(("V8", "V10.5", "V11.6")):
        gross = (trades.exit / trades.entry - 1) * sides * trades.fraction
        tick = (
            (trades.exit - sides * 0.01) / (trades.entry + sides * 0.01) - 1
        ) * sides
        np.testing.assert_allclose(gross, trades.gross, rtol=0, atol=1e-12)
        np.testing.assert_allclose(
            (tick - 0.0006) * trades.fraction, trades.net_tick, rtol=0, atol=1e-12
        )
    for s in stats.itertuples():
        group = trades[trades.version == s.version]
        portfolio = s.symbol == "portfolio"
        if not portfolio:
            group = group[group.symbol == s.symbol]
        assert len(group) == s.trades
        daily = group.groupby("date").net.sum() / (3 if portfolio else 1)
        nav = np.r_[1.0, (1 + daily).cumprod()]
        dd = max(1 - nav / np.maximum.accumulate(nav))
        assert isclose(nav[-1] - 1, s.net, abs_tol=1e-12) and isclose(
            dd, s.drawdown, abs_tol=1e-12
        )
    print(
        panel,
        "orders",
        checked,
        "timed fills",
        len(timed),
        "summary rows",
        len(stats),
        "OK",
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path, default=Path("results/fft-timing"))
    parser.add_argument(
        "--panel",
        choices=[
            "history",
            "recent",
            "both",
            "validation",
            "bridge",
            "november",
            "early_nov",
            "july",
        ],
        default="history",
    )
    args = parser.parse_args()
    for panel in ("history", "recent") if args.panel == "both" else (args.panel,):
        audit(panel, args.cache, args.out)
