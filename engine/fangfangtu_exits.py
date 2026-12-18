"""V8. Same V7 candidates, separate position and exit paths in every arm."""

from __future__ import annotations

from dataclasses import dataclass

from engine import fangfangtu_v10 as v10
from engine import fangfangtu_v11 as v11
from engine import fangfangtu_v12 as v12
from engine.constants import TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu_context import screen
from engine.fangfangtu_dynamic import DYNAMIC, FILTERED, STAGES, Rolling, cost_screen
from engine.fangfangtu_patterns import CENT, SCALE, aggregate, outside
from engine.fangfangtu_timing import (
    good_signal,
    oriented_trigger,
    protective_stop,
    simulate,
    submit,
)
from engine.stress import adverse_gross

EXITS = ("V7", "V8_target", "V8_early", "V8", "V8_cross")


@dataclass(frozen=True)
class Policy:
    kind: str
    half: int | None = None
    full: int | None = None
    trail: bool = False


def policy(bars, side, info, entry):
    """Trade-oriented prices. bars ends at the signal. Round limits toward entry."""
    window = [b.oriented(side) for b in bars[-13:-1]]
    signal = bars[-1].oriented(side)
    low = min(b.l for b in window)
    high = max(b.h for b in window)
    kind = info["regime"]
    if kind == "tight":
        return Policy(kind, trail=True)
    if kind == "breakout":
        base = window[:-2]
        move = 2 * max(b.h for b in base) - min(b.l for b in base)
        return Policy(
            kind,
            full=max(move // CENT * CENT, oriented_trigger(entry, side)),
            trail=True,
        )
    target = side * round(info["target"] * SCALE) // CENT * CENT
    if signal.l < low < signal.c < high:
        kind = "failed_break"
    mid = (low + high) // (2 * CENT) * CENT
    half = mid if kind in ("range", "failed_break") and entry < mid < target else None
    return Policy(kind, half, target)


def manage(
    plan,
    side,
    structure,
    entry,
    first,
    channel,
    bars,
    tape,
    *,
    early,
    high_first,
    cross,
    rolling=None,
    runner=False,
    patient=False,
    fixed=False,
):
    """Return up to two (minute, raw fill, reason) legs in chronological order."""
    legs = []
    initial = first // 5
    trail = None
    for m in range(first, len(tape)):
        action = None
        i = m // 5
        if m == first or m % 5 == 0:
            raw, reason = protective_stop(channel[i], side, structure)
            stop = side * raw
            if rolling and i > initial:
                action = rolling.update(
                    bars[i - 12 : i], side, entry, plan.full, i, initial
                )
                if (
                    patient
                    and rolling.touched is None
                    and i >= initial + 2
                    and action in (None, "failed_entry")
                ):
                    action = "lost_ema" if v12.lost_ema(bars[:i], side) else None
                if runner and legs and not action:
                    last = bars[i - 1].oriented(side)
                    if (
                        rolling.touched is None
                        and last.c < plan.half
                        and good_signal(last, -1)
                    ):
                        action = "lost_midpoint"
            if (
                plan.trail or (rolling and rolling.trail) or (runner and legs)
            ) and i >= initial + 3:
                a, b, c = (bar.oriented(side) for bar in bars[i - 3 : i])
                if b.l < min(a.l, c.l) and c.c > b.h:
                    candidate = outside(b.l, -1)
                    trail = candidate if trail is None else max(trail, candidate)
            if trail is not None and trail > stop:
                stop, reason = trail, "swing_stop"
            if legs and entry > stop:
                stop, reason = entry, "breakeven"
        op, h, l, c = tape[m]
        path = [side * p for p in ((op, h, l, c) if high_first else (op, l, h, c))]
        if m == first:
            # The stop order has just filled. Ignore all prior extremes.
            path = path[next(j for j, x in enumerate(path) if x >= entry) :]
        if action:
            return [*legs, (m, op, reason if side * op <= stop else action)]
        if (
            early
            and not (patient and rolling and rolling.touched is None)
            and m == 5 * (initial + 2)
            and all(side * b.c < entry for b in bars[initial : initial + 2])
        ):
            return [*legs, (m, op, reason if side * op <= stop else "no_follow")]
        for j, x in enumerate(path):
            opening = j == 0 and m != first
            if x <= stop:
                return [*legs, (m, op if opening else side * stop, reason)]
            if (
                not legs
                and plan.half is not None
                and (x > plan.half if cross else x >= plan.half)
            ):
                legs.append((m, side * plan.half, "midpoint"))
                if entry > stop:
                    stop, reason = entry, "breakeven"
            if plan.full is not None and (x > plan.full if cross else x >= plan.full):
                if fixed:
                    return [(m, side * plan.full, "one_r")]
                if rolling and rolling.stage >= 2 and plan.kind != "scalp":
                    if rolling.touched is None:
                        rolling.touched = i
                        if rolling.stage >= 3 and not legs:
                            legs.append((m, side * plan.full, "level_half"))
                            if entry > stop:
                                stop, reason = entry, "breakeven"
                    continue
                return [
                    *legs,
                    (
                        m,
                        side * plan.full,
                        "measured" if plan.kind == "breakout" else "target",
                    ),
                ]
    return [*legs, (len(tape) - 1, tape[-1][3], "session_close")]


def trade(position, plan, legs, times, side):
    last, px, reason = legs[-1]
    avg = sum(p for _, p, _ in legs) / len(legs) / SCALE
    entry = position["entry"]
    fraction = position["fraction"]
    gross = adverse_gross(entry, avg, side, 0)
    tick = adverse_gross(entry, avg, side, TICK_SIZE)
    return dict(
        **position,
        exit_time=times[last],
        exit=avg,
        reason=reason,
        exit_model=plan.kind,
        half_limit=side * plan.half / SCALE if plan.half is not None else None,
        full_limit=side * plan.full / SCALE if plan.full is not None else None,
        half_time=times[legs[0][0]] if len(legs) == 2 else None,
        half_price=legs[0][1] / SCALE if len(legs) == 2 else None,
        last_price=px / SCALE,
        gross=gross * fraction,
        net=net_of_commission(gross) * fraction,
        net_tick=net_of_commission(tick) * fraction,
    )


def execute(version, orders, channel, bars, tape, times, decisions, *, high_first):
    if version == "V7":
        return simulate("V6", orders, channel, bars, tape, times, high_first=high_first)
    trades, log = [], []
    busy_through = -1
    for i, order in sorted(orders.items()):
        if i <= busy_through:
            continue
        record, position, m, _, structure = submit(
            "V6", order, channel, bars, tape, times, i, high_first
        )
        log.append(record)
        if position is None:
            continue
        side = order.side
        entry = round(position["entry"] * SCALE) * side
        info = decisions[times[5 * i]]
        plan = (
            Policy("original")
            if version == "V8_early"
            else policy(bars[:i], side, info, entry)
        )
        if version in v10.STYLED:
            if info["style"] == "swing":
                plan = Policy("swing", trail=True)
            else:
                plan = Policy("scalp", full=v10.scalp_target(info, side))
        # A gap beyond a resting target cannot realize a pre-entry gain.
        if plan.full is not None and plan.full <= entry:
            plan = Policy("gap")
        if version in v12.FIXED:
            # Place the first cent limit at or beyond 1R using the actual fill.
            risk = entry - side * round(position["initial_stop"] * SCALE)
            target = -((-(entry + risk)) // CENT) * CENT
            plan = Policy(plan.kind, full=target, trail=plan.trail)
        rolling = (
            Rolling(5)
            if version.startswith(("V10", "V11", "V12"))
            else Rolling(STAGES[version])
            if version in STAGES
            else None
        )
        legs = manage(
            plan,
            side,
            structure,
            entry,
            m,
            channel,
            bars,
            tape,
            early=version != "V8_target",
            high_first=high_first,
            cross=version
            in (
                "V8_cross",
                "V9_cross",
                "V10_cross",
                "V11_cross",
                "V12_cross",
                "V12_1R_cross",
            ),
            fixed=version in v12.FIXED,
            runner=version in v11.RUNNERS,
            patient=version in v12.PATIENT and info["setup_context"] == "trend",
            rolling=rolling,
        )
        trades.append(trade(position, plan, legs, times, side))
        if version.startswith(("V10", "V11", "V12")):
            trades[-1].update(
                {
                    k: info[k]
                    for k in (
                        "open_bias",
                        "dir15",
                        "dir60",
                        "always_in",
                        "bias_age",
                        "phase",
                        "style",
                    )
                }
            )
        if version.startswith(("V11", "V12")):
            trades[-1].update({k: info[k] for k in v11.FIELDS})
        if version.startswith("V12") or (
            version == v12.BASE and "setup_context" in info
        ):
            trades[-1].update({k: info[k] for k in v12.FIELDS})
        if rolling:
            trades[-1].update(
                rolling.fields(times),
                half_reason=legs[0][2] if len(legs) == 2 else None,
            )
        busy_through = legs[-1][0] // 5
    return trades, log


def replay(
    rows, previous, *, dynamic=False, multi=False, quality=False, adaptive=False
):
    quality = quality or adaptive
    multi = multi or quality
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    selected, channel, decisions = screen(bars, times, previous)
    deals, alternative, ambiguous, journal = {}, {}, {}, []
    versions = (
        v12.VERSIONS
        if adaptive
        else v11.VERSIONS
        if quality
        else v10.V10
        if multi
        else DYNAMIC
        if dynamic
        else EXITS
    )
    candidates = selected["V7"]
    filtered = {}
    if dynamic or multi:
        for i, order in candidates.items():
            info = decisions[times[i * 5]]
            limit = policy(
                bars[:i],
                order.side,
                info,
                order.side * round(info["entry_stop"] * SCALE),
            )
            info.update(cost_screen(info, limit, order.side))
            if info["cost_ok"]:
                filtered[i] = order
                if multi:
                    info.update(v10.assess(bars[:i], order.side))
                    # V10.5 uses the nearest V7 obstacle as the gross room proxy.
                    info["style_cost_ok"] = cost_screen(
                        info, Policy(info["style"]), order.side
                    )["cost_ok"]
                    if quality and v10.allowed(info, "V10.4"):
                        info.update(v11.assess(bars[:i], order, info))
                        if adaptive:
                            info.update(v12.assess(bars[i - 1], order.side, info))
    for v in versions:
        pool = filtered if v in FILTERED else candidates
        if v.startswith("V10"):
            pool = {}
            for i, order in filtered.items():
                info = decisions[times[i * 5]]
                if v10.allowed(info, v) and (
                    v not in v10.STYLED or info["style_cost_ok"]
                ):
                    pool[i] = order
        if v.startswith(("V11", "V12")):
            check = v12.allowed if v.startswith("V12") else v11.allowed
            pool = {
                i: order
                for i, order in filtered.items()
                if v10.allowed(decisions[times[i * 5]], "V10.4")
                and check(decisions[times[i * 5]], v)
            }
        args = (
            v,
            pool,
            channel,
            bars,
            tape,
            times,
            decisions,
        )
        deals[v], log = execute(*args, high_first=True)
        alternative[v], _ = execute(*args, high_first=False)
        ambiguous[v] = sum(r["ambiguous"] for r in log)
        for r in log:
            journal.append(dict(r, version=v))
            decisions[r["valid_from"]][v + "_status"] = r["status"]
    for row in decisions.values():
        if adaptive:
            for field in v12.FIELDS:
                row.setdefault(field, None)
        if quality:
            for field in v11.FIELDS:
                row.setdefault(field, None)
        for v in versions:
            row.setdefault(v + "_status", None)
        if row["decision"] == "eligible" and row["V7_status"] is None:
            row["decision"] = "in_position"
    return deals, alternative, ambiguous, journal, list(decisions.values())
