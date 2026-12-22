"""Position management on the primary and alternate minute paths."""

from dataclasses import dataclass

from engine import fangfangtu_v12 as v12
from engine.constants import COST_PER_SIDE, TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu_patterns import CENT, SCALE, outside
from engine.fangfangtu_timing import good_signal, oriented_trigger, protective_stop
from engine.stress import adverse_gross


def fee_breakeven(entry):
    """First oriented cent at or above entry covering round-trip commission."""
    fee_bps = round(2 * COST_PER_SIDE * SCALE)
    cents = (abs(entry) * fee_bps + SCALE * CENT - 1) // (SCALE * CENT)
    return entry + cents * CENT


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
    ema=None,
    wide_stop=False,
    be_1r=False,
    ar_stop=False,
    unify_swing=False,
    ema_runner=False,
    fee_be=False,
    full_runner=False,
):
    """Return up to two (minute, raw fill, reason) legs in chronological order."""
    legs = []
    initial = first // 5
    trail = None
    ar_level = None
    be_armed = False
    be_level = fee_breakeven(entry) if fee_be else entry
    floor_stop = structure
    if wide_stop:
        ch_init = channel[initial][0 if side == 1 else 1]
        if not structure or side * (ch_init - structure) < 0:
            floor_stop = ch_init
    init_raw, _ = protective_stop(channel[initial], side, floor_stop)
    init_risk = entry - side * init_raw
    for m in range(first, len(tape)):
        action = None
        i = m // 5
        if m == first or m % 5 == 0:
            raw, reason = protective_stop(channel[i], side, floor_stop)
            if wide_stop and reason == "structure" and floor_stop != structure:
                reason = "wide_stop"
            stop = side * raw
            if i > initial:
                if (
                    be_1r
                    and not be_armed
                    and bars[i - 1].oriented(side).c >= entry + init_risk
                ):
                    be_armed = True
                if ar_stop and ar_level is None and i >= initial + 2:
                    a, b = (bar.oriented(side) for bar in bars[i - 2 : i])
                    if b.c > a.c > entry and good_signal(a, 1) and good_signal(b, 1):
                        floor = min(bar.oriented(side).l for bar in bars[initial:i])
                        ar_level = outside(floor, -1)
            if rolling and i > initial:
                action = rolling.update(
                    bars[i - 12 : i], side, entry, plan.full, i, initial
                )
                in_runner = bool(legs) or rolling.touched is not None
                if ema_runner and in_runner:
                    if action in (
                        "weak_follow",
                        "failed_level",
                        "lost_level",
                        "failed_entry",
                    ):
                        action = None
                    if action is None and v12.lost_ema(bars[:i], side, ema):
                        action = "lost_ema"
                else:
                    if (
                        patient
                        and rolling.touched is None
                        and i >= initial + 2
                        and action in (None, "failed_entry")
                    ):
                        action = (
                            "lost_ema" if v12.lost_ema(bars[:i], side, ema) else None
                        )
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
            if ar_level is not None and ar_level > stop:
                stop, reason = ar_level, "actual_risk"
            if trail is not None and trail > stop:
                stop, reason = trail, "swing_stop"
            if (legs or be_armed) and be_level > stop:
                stop, reason = be_level, "breakeven"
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
            and not (full_runner and rolling and rolling.touched is not None)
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
                if be_level > stop:
                    stop, reason = be_level, "breakeven"
            if plan.full is not None and (x > plan.full if cross else x >= plan.full):
                if fixed:
                    return [(m, side * plan.full, "one_r")]
                if (
                    rolling
                    and rolling.stage >= 2
                    and (plan.kind != "scalp" or unify_swing)
                ):
                    if rolling.touched is None:
                        rolling.touched = i
                        if full_runner:
                            be_armed = True
                            if be_level > stop:
                                stop, reason = be_level, "breakeven"
                        elif rolling.stage >= 3 and not legs:
                            legs.append((m, side * plan.full, "level_half"))
                            if be_level > stop:
                                stop, reason = be_level, "breakeven"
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
