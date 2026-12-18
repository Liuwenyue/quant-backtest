"""V7 context gates for confirmed H2/L2 setups. All inputs end at the signal close."""

from __future__ import annotations

from itertools import groupby, pairwise

from engine.fangfangtu_expand import SPLITS
from engine.fangfangtu_patterns import SCALE, aggregate, efficiency
from engine.fangfangtu_timing import oriented_trigger, plans, protective_stop, simulate

CONTEXT = ("V6", "V6_good", "V7_place", "V7_room", "V7_all", "V7", "V7_no_depth")


def prior_range(rows, symbol, day):
    """Use only the immediately preceding complete session, in today's share units."""
    if rows is None:
        return None
    split, factor = SPLITS.get(symbol, (None, 1))
    divisor = factor if day == split else 1
    return tuple(round(x * SCALE / divisor) for x in (rows.low.min(), rows.high.max()))


def bounds(bars):
    return min(b.l for b in bars), max(b.h for b in bars)


def regime(window):
    """Twelve completed bars before the signal. Prices oriented toward the trade."""
    for direction in (1, -1):
        w = [b.oriented(direction) for b in window]
        ceiling = max(b.h for b in w[:-2])
        if all(
            b.c > ceiling and b.c > b.o and 3 * (b.h - b.c) <= b.h - b.l for b in w[-2:]
        ):
            return "breakout", direction
    for direction in (1, -1):
        w = [b.oriented(direction) for b in window]
        low, high = bounds(w[:6])
        new_low, new_high = bounds(w[6:])
        if new_low > low and new_high > high:
            retreats = (b.l < a.l for a, b in pairwise(w))
            longest = max(
                (len(list(g)) for falling, g in groupby(retreats) if falling), default=0
            )
            if longest <= 2 and efficiency(w) >= 0.4:
                return "tight", direction
            return "broad", direction
    lo, hi = bounds(window)
    if len(window) * (hi - lo) <= 2 * sum(b.h - b.l for b in window):
        return "congestion", 0
    return "range", 0


def location(kind, direction, low, high, signal, entry):
    if direction < 0:
        return "countertrend"
    if kind == "congestion":
        return "congestion"
    if kind == "range" and (
        3 * (signal.l - low) > high - low or 2 * entry > high + low
    ):
        return "range_position"
    if kind == "broad" and 2 * signal.l > high + low:
        return "shallow_pullback"
    return "pass"


def context(closed, order, channel, previous):
    if len(closed) < 13:
        raise ValueError("context requires twelve bars before the signal")
    side = order.side
    bars = [b.oriented(side) for b in closed]
    window, signal = bars[-13:-1], bars[-1]
    kind, direction = regime(window)
    low, high = bounds(window)
    entry = oriented_trigger(signal.h, side)
    protection = side * protective_stop(channel, side, order.stop)[0]
    risk = entry - protection
    place = location(kind, direction, low, high, signal, entry)
    # Rejection at a prior extreme in the first 90 minutes, or at the fixed
    # opening range afterwards. Only bars AFTER the level was known can reject it.
    levels = {"local": high, "session": max(b.h for b in bars[:-1])}
    if previous is not None:
        levels["previous"] = max(side * p for p in previous)
    if len(bars) >= 18:
        levels["opening"] = max(b.h for b in bars[:18])
    if len(bars) <= 18:
        key, recent = "previous", bars[-3:]
    else:
        key, recent = "opening", bars[18:][-3:]
    rejected = (
        key in levels
        and signal.c < levels[key]
        and any(b.h >= levels[key] and b.c < levels[key] for b in recent)
    )
    if rejected and place == "pass":
        place = "failed_" + key
    ahead = [(p, k) for k, p in levels.items() if p >= signal.c]
    target, obstacle = min(ahead) if ahead else (None, "none")
    space = target is not None and target - entry >= risk
    return {
        "regime": kind,
        "relative_direction": direction,
        "location": place,
        "rejected_level": rejected,
        "room_ok": space,
        "window_low": min(side * low, side * high) / SCALE,
        "window_high": max(side * low, side * high) / SCALE,
        "entry_stop": side * entry / SCALE,
        "initial_stop": side * protection / SCALE,
        "obstacle": obstacle,
        "target": side * target / SCALE if target is not None else None,
        "room_r": (target - entry) / risk if target is not None else None,
        **{k + "_level": side * p / SCALE for k, p in levels.items()},
    }


def screen(bars, times, previous):
    orders, channel, _ = plans(bars)
    selected = {v: {} for v in CONTEXT}
    decisions = {}
    for i, order in orders["V4"].items():
        data = context(bars[:i], order, channel[i], previous)
        good = i in orders["V6_good"]
        place = data["location"] == "pass"
        room = data["room_ok"]
        flags = {
            "V6": True,
            "V6_good": good,
            "V7_place": good and place,
            "V7_room": good and room,
            "V7_all": place and room,
            "V7": good and place and room,
            # Post-hoc sensitivity: drop just the broad-channel midpoint rule.
            "V7_no_depth": good
            and room
            and not data["rejected_level"]
            and data["location"] in ("pass", "shallow_pullback"),
        }
        for v, allowed in flags.items():
            if allowed:
                selected[v][i] = order
        reason = (
            "weak_signal"
            if not good
            else data["location"]
            if not place
            else "insufficient_room"
            if not room
            else "eligible"
        )
        decisions[times[5 * i]] = dict(
            data,
            signal_bar=times[5 * i - 5],
            valid_from=times[5 * i],
            side="long" if order.side == 1 else "short",
            good=good,
            decision=reason,
        )
    return selected, channel, decisions


def replay(rows, previous):
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    selected, channel, decisions = screen(bars, times, previous)
    deals, alternative, ambiguous, journal = {}, {}, {}, []
    for v, group in selected.items():
        # Identical V6 risk, order, path and exit logic in every arm.
        args = "V6", group, channel, bars, tape, times
        deals[v], log = simulate(*args)
        ambiguous[v] = sum(r["ambiguous"] for r in log)
        if ambiguous[v]:
            alternative[v] = simulate(*args, high_first=False)[0]
        for r in log:
            journal.append(dict(r, version=v))
            decisions[r["valid_from"]][v + "_status"] = r["status"]
    for row in decisions.values():
        for version in CONTEXT:
            row.setdefault(version + "_status", None)
        if row["decision"] == "eligible" and row["V7_status"] is None:
            row["decision"] = "in_position"
    return deals, alternative, ambiguous, journal, list(decisions.values())
