"""Cross-check timed order exports against raw minutes, without calling the matcher."""

from __future__ import annotations

import argparse
from math import ceil, isclose
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu_batch import stage
from engine.fangfangtu_compare import load_panel, session_rows
from engine.fangfangtu_expand import PRICE, SPLITS
from engine.fangfangtu_metrics_audit import risk_table, verify_metrics
from engine.fangfangtu_registry import COURSE_STEPS
from engine.fangfangtu_screen_audit import classify, verify_context


def verify_order(r, tape, clock, *, low_first=False):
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
    strict_second = getattr(r, "pattern", None) == "strict_second"
    if (
        strict_second
        or r.version.startswith(("V6", "V7", "V8", "V9", "V10", "V11", "V12"))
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
    if r.version.startswith(
        ("V6", "V7", "V8", "V9", "V10", "V11", "V12", "V13", "V14", "V15")
    ):
        structure = round(r.structure_stop * 10000) * side
        if r.version.startswith(("V13", "V14", "V15")) and not strict_second:
            assert pd.isna(r.first_bar) and pd.isna(r.failure_bar)
            assert structure < min(lows[start - 5 : start])
        else:
            assert structure < min(lows[first - 5 : start])
        if r.version == "V15_wide":
            assert stop == min(channel, structure)
            risk_stop = stop
        else:
            assert stop == max(channel, structure)
            risk_stop = structure
        if r.version != "V6_stop":
            risk = (price - risk_stop + 200) / abs(price) + 0.0006
            assert isclose(r.fraction, min(1, 0.005 / risk))
    else:
        assert stop == channel
    # Walk actual OHLC vertices in the primary path, in chronological order.
    for m in range(start, start + 5):
        for j, value in enumerate(tape[m, [0, 2, 1, 3]] if low_first else tape[m]):
            if side * value >= price:
                fill = value if j == 0 else price * side
                if low_first:
                    assert clock[r.entry_time] == m and round(r.entry * 10000) == fill
                    return
                assert r.status == "filled" and clock[r.event_time] == m
                assert round(r.fill * 10000) == fill
                return
            if r.version != "V6_keep" and side * value <= stop:
                assert not low_first
                assert (
                    r.status == "invalidated"
                    and clock[r.event_time] == m
                    and pd.isna(r.fill)
                )
                return
    assert not low_first
    assert (
        r.status == "expired" and clock[r.event_time] == start + 4 and pd.isna(r.fill)
    )


def verify_exit(r, tape, clock, *, low_first=False):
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
        path = (tape[m, [0, 2, 1, 3]] if low_first else tape[m]) * side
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


def verify_confirmation(r, path, clock, first, first_vertex, entry):
    """Check post-fill diagnostics with minute vertices up to the last full block."""
    last = clock[r.exit_time]
    for end in range(first // 5 * 5 + 10, last + 1, 5):
        a, b = path[end - 10 : end - 5], path[end - 5 : end]
        if not b[-1, 3] > a[-1, 3] > entry:
            continue
        if all(
            bar[-1, 3] > bar[0, 0] and 3 * bar[-1, 3] >= 2 * bar.max() + bar.min()
            for bar in (a, b)
        ):
            worst = path[first:end].ravel()[first_vertex:].min()
            assert clock[r.risk_confirmed_at] == end
            assert isclose(
                r.confirmed_risk, max(0, entry - worst) / 10000, abs_tol=1e-12
            )
            return
    assert pd.isna(r.risk_confirmed_at) and pd.isna(r.confirmed_risk)


def course_eligible(row, version):
    """Independent check for both alternate fills and primary order availability."""
    if row.decision != "eligible":
        return False
    if version in COURSE_STEPS:
        return row.step <= COURSE_STEPS[version] and not (
            version == "V13_no_follow" and row.pattern == "follow"
        )
    if version == "V14_pullback":
        return row.pattern == "pullback_2"
    if row.pattern not in ("strict_second", "pullback_2"):
        return False
    if version == "V14_both":
        return True
    sign = 1 if row.side == "long" else -1
    if row.always_in != sign:
        return False
    if version in ("V14_bias", "V15_bias"):
        return True
    assert version in (
        "V14",
        "V14_cross",
        "V15_wide",
        "V15_be1r",
        "V15.1",
        "V15.2",
        "V15.3",
        "V15.4",
        "V15",
        "V15_cross",
    )
    return row.dir15 in (0, sign) and row.dir60 in (0, sign)


def verify_managed_exit(r, tape, clock, screen, *, low_first=False):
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
    if r.version.startswith(("V10", "V11", "V12", "V13", "V14", "V15")):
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
    course = r.version.startswith(("V13", "V14", "V15"))
    if hasattr(screen, "step"):
        assert screen.side == r.side and course_eligible(screen, r.version)
        assert r.pattern == screen.pattern and r.setup_context == screen.setup_context
        assert r.regime == screen.regime and r.structure_stop == screen.structure_stop
    if course and screen.step:
        kind = "swing" if screen.setup_context == "trend" else "scalp"
        full = sign * round(screen.objective * 10000)
        if full <= entry:
            kind, full = "gap", None
    elif r.version in ("V10.5", "V10_cross"):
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
        "V13_cross",
        "V14_cross",
        "V15_cross",
    )
    patient = (
        fixed or r.version in ("V12.3", "V12_exit", "V12_cross")
    ) and screen.setup_context == "trend"
    if course:
        patient = screen.setup_context == "trend" and (
            screen.step != 0 or screen.regime != "broad"
        )
    runner = r.version in ("V11.6", "V11_only6", "V11_cross")
    stage = (
        5
        if r.version == "V9_cross"
        or r.version.startswith(("V10", "V11", "V12", "V13", "V14", "V15"))
        else int(r.version[-1])
        if r.version.startswith("V9.")
        else 0
    )
    wide_stop = r.version == "V15_wide"
    be_1r = r.version == "V15_be1r"
    ar_stop = r.version in (
        "V15.1",
        "V15.2",
        "V15.3",
        "V15.4",
        "V15",
        "V15_cross",
        "V15_bias",
    )
    unify_swing = r.version in (
        "V15.2",
        "V15.3",
        "V15.4",
        "V15",
        "V15_cross",
        "V15_bias",
    )
    ema_runner = r.version in ("V15.3", "V15.4", "V15", "V15_cross", "V15_bias")
    fee_be = r.version in ("V15_be1r", "V15.4", "V15", "V15_cross", "V15_bias")
    full_runner = r.version in ("V15", "V15_cross", "V15_bias")
    be_level = entry + ((abs(entry) * 6 + 999999) // 1000000) * 100 if fee_be else entry
    init_channel = (ceil(min(q[start - 50 : start, lo]) / 100) - 1) * 100
    floor_stop = min(init_channel, structure) if wide_stop else structure
    base_reason = "wide_stop" if wide_stop and floor_stop != structure else "structure"
    init_risk = entry - max(floor_stop, init_channel)
    ar_level = None
    be_armed = False
    touched = confirmed = None
    half_px = half
    half_reason = None
    strong_reviews = 0
    last_regime = "initial"
    trigger = sign * round(r.entry_stop * 10000)
    path = q[:, [0, 2, 1, 3]] if low_first else q
    first_vertex = next(k for k, x in enumerate(path[first]) if x >= trigger)
    if hasattr(screen, "step"):
        verify_confirmation(r, path, clock, first, first_vertex, entry)
    marks = [entry]

    def mark(value):
        # Mark the position including any realized half. Ignore pre-entry and post-exit extremes.
        marks.append(value if taken is None else (half_px + value) / 2)

    for m in range(first, len(q)):
        block = m - m % 5
        action = None
        if m == first or block == m:
            channel = (ceil(min(q[block - 50 : block, lo]) / 100) - 1) * 100
            levels = [(floor_stop, base_reason), (channel, "channel")]
            trend = False
            if block > start:
                if be_1r and not be_armed and q[block - 1, 3] >= entry + init_risk:
                    be_armed = True
                if ar_stop and ar_level is None and block >= start + 10:
                    a_bar, b_bar = q[block - 10 : block - 5], q[block - 5 : block]
                    if b_bar[-1, 3] > a_bar[-1, 3] > entry and all(
                        bar[-1, 3] > bar[0, 0]
                        and 3 * bar[-1, 3] >= 2 * max(bar[:, hi]) + min(bar[:, lo])
                        for bar in (a_bar, b_bar)
                    ):
                        ar_level = ((min(q[start:block, lo]) - 1) // 100) * 100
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
                in_runner = taken is not None or touched is not None
                if ema_runner and in_runner:
                    if action in (
                        "weak_follow",
                        "failed_level",
                        "lost_level",
                        "failed_entry",
                    ):
                        action = None
                    if action is None:
                        closes = pd.Series(q[4:block:5, 3])
                        means = closes.ewm(span=20, adjust=False).mean()
                        below = (closes < means) & (closes < q[:block:5, 0])
                        if below.iloc[-2:].all():
                            action = "lost_ema"
                elif (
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
            if ar_level is not None:
                levels.append((ar_level, "actual_risk"))
            if swing is not None:
                levels.append((swing, "swing_stop"))
            stop, cause = max(levels, key=lambda x: x[0])
        early = (
            r.version != "V8_target"
            and not (patient and touched is None)
            and not (full_runner and touched is not None)
            and m == start + 10
            and max(q[start + 4, 3], q[start + 9, 3]) < entry
        )
        for j, p in enumerate(path[m]):
            if m == first and j < first_vertex:
                continue
            if (taken is not None or be_armed) and be_level > stop:
                stop, cause = be_level, "breakeven"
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
                if stage < 2 or (kind == "scalp" and not unify_swing):
                    px, reason = full, "measured" if kind == "breakout" else "target"
                    break
                if touched is None:
                    touched = block
                    if full_runner:
                        be_armed = True
                    elif stage >= 3 and taken is None:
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
            if "V13" in versions or "V15" in versions:
                eligible = course_eligible(row, v)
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
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    with stage(out, panel, "audit") as (folder, batch):
        _audit(panel, cache, out, folder, batch)


def _audit(panel, cache, out, folder, batch):
    frames, calendar, market = load_panel(panel, cache)
    if market != batch["market"]:
        raise ValueError("Market snapshot differs from comparison")
    sessions = set()
    orders = pd.read_csv(out / f"{panel}_orders.csv")
    trades = pd.read_csv(out / f"{panel}_trades.csv")
    stats = pd.read_csv(out / f"{panel}_summary.csv")
    alternate = {}
    daily = pd.read_csv(out / f"{panel}_daily.csv")
    if batch["mode"] in ("v12", "v13", "v14", "v15"):
        low = pd.read_csv(out / f"{panel}_low_first.csv")
        index = pd.MultiIndex.from_frame(daily[["version", "symbol", "date"]])
        totals = low.groupby(["version", "symbol", "date"]).net.sum()
        assert totals.index.difference(index).empty
        np.testing.assert_allclose(
            daily.low_first,
            totals.reindex(index, fill_value=0).astype(float),
            atol=1e-12,
            rtol=0,
        )
        for item in low.itertuples():
            alternate.setdefault((item.symbol, item.date), []).append(item)
    grouped = orders.groupby(["symbol", "date"]).indices
    timed = trades[~trades.version.isin(["V1", "V2"])]
    exits = timed.groupby(["symbol", "date"]).indices
    screens = None
    course = batch["mode"] in ("v13", "v14", "v15")
    if course or "V7" in set(stats.version):
        screens = pd.read_csv(out / f"{panel}_decisions.csv")
        if set(stats.version).intersection(
            ("V8", "V10.5", "V11.6", "V13", "V14", "V15")
        ):
            verify_availability(screens, trades, stats.version.unique())
        screen_days = screens.groupby(["symbol", "date"]).indices
        keys = ["symbol", "date", "valid_from", "side", "entry_stop", "initial_stop"]
        if course:
            keys.extend(["pattern", "structure_stop"])
        for version in stats.version.unique():
            status = version + "_status"
            submitted = screens[screens[status].notna()].rename(
                columns={status: "status"}
            )
            expected = orders[orders.version == version]
            cols = (
                [k for k in keys if k != "initial_stop"]
                if version == "V15_wide"
                else keys
            )
            pd.testing.assert_frame_equal(
                submitted[[*cols, "status"]].reset_index(drop=True),
                expected[[*cols, "status"]].reset_index(drop=True),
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
            sessions.add((symbol, day))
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
            for item in alternate.pop((symbol, day), []):
                # Order verification keeps canonical OHLC for levels, switching only vertex order.
                verify_order(item, tape, clock, low_first=True)
                if item.version == "V7":
                    verify_exit(item, tape, clock, low_first=True)
                else:
                    verify_managed_exit(
                        item, tape, clock, references[item.valid_from], low_first=True
                    )
                sign = 1 if item.side == "long" else -1
                expected = (
                    (item.exit / item.entry - 1) * sign - 0.0006
                ) * item.fraction
                assert isclose(item.net, expected, rel_tol=0, abs_tol=1e-12)
            for r in orders.iloc[grouped.get((symbol, day), [])].itertuples():
                verify_order(r, tape, clock)
                checked += 1
            for r in timed.iloc[exits.get((symbol, day), [])].itertuples():
                if r.version.startswith(
                    ("V8", "V9", "V10", "V11", "V12", "V13", "V14", "V15")
                ):
                    path = verify_managed_exit(r, tape, clock, references[r.valid_from])
                    if r.version.startswith(("V12", "V13", "V14", "V15")) or (
                        r.version == "V11_only4" and "V12.3" in set(stats.version)
                    ):
                        excursions.append(
                            {**{k: getattr(r, k) for k in trade_fields}, **path}
                        )
                else:
                    verify_exit(r, tape, clock)
                closed += 1
    if "V12.3" in set(stats.version):
        expected = trades.version.str.startswith(
            ("V12", "V13", "V14", "V15")
        ) | trades.version.eq("V11_only4")
        assert len(excursions) == expected.sum()
        columns = [*trade_fields, "mfe_r", "mae_r", "gross_r", "net_r", "giveback_r"]
        pd.DataFrame(excursions, columns=columns).to_csv(
            folder / f"{panel}_excursions.csv", index=False
        )
    if screens is not None:
        assert examined == len(screens)
        print(panel, "context screens", examined, "OK")
    assert not alternate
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
    if set(stats.version).intersection(("V8", "V10.5", "V11.6", "V13", "V14", "V15")):
        keys.extend(
            [
                "valid_from",
                "valid_through",
                "entry_stop",
                "initial_stop",
                "structure_stop",
            ]
        )
    if course:
        keys.append("pattern")
    pd.testing.assert_frame_equal(
        filled[keys].reset_index(drop=True), timed[keys].reset_index(drop=True)
    )
    if trades.empty:
        numeric = ["entry", "exit", "gross", "net", "net_tick", "fraction"]
        trades = trades.astype(dict.fromkeys(numeric, float))
    sides = np.where(trades.side == "long", 1, -1)
    net = ((trades.exit / trades.entry - 1) * sides - 0.0006) * trades.fraction
    np.testing.assert_allclose(net, trades.net, rtol=0, atol=1e-12)
    if set(stats.version).intersection(("V8", "V10.5", "V11.6", "V13", "V14", "V15")):
        gross = (trades.exit / trades.entry - 1) * sides * trades.fraction
        tick = (
            (trades.exit - sides * 0.01) / (trades.entry + sides * 0.01) - 1
        ) * sides
        np.testing.assert_allclose(gross, trades.gross, rtol=0, atol=1e-12)
        np.testing.assert_allclose(
            (tick - 0.0006) * trades.fraction, trades.net_tick, rtol=0, atol=1e-12
        )
    verify_metrics(
        stats,
        trades,
        daily,
        pd.read_csv(out / f"{panel}_curves.csv"),
        calendar,
        batch["versions"],
        sessions,
    )
    if batch["mode"] in ("v12", "v13", "v14", "v15"):
        risk = risk_table(trades)
        if course:
            risk.rename(
                columns={
                    "actual_risk": "initial_fill_risk",
                    "actual_risk_fraction": "initial_fill_risk_fraction",
                },
                inplace=True,
            )
            for field in ("pattern", "confirmed_risk", "risk_confirmed_at"):
                risk[field] = trades[field]
        risk.to_csv(folder / f"{panel}_risk.csv", index=False)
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
            "extra",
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
