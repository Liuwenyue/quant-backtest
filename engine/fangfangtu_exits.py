"""V8. Same V7 candidates, separate position and exit paths in every arm."""

from __future__ import annotations

from engine import fangfangtu_v10 as v10
from engine import fangfangtu_v11 as v11
from engine import fangfangtu_v12 as v12
from engine import fangfangtu_v13 as v13
from engine.fangfangtu_context import screen
from engine.fangfangtu_dynamic import DYNAMIC, Rolling, cost_screen
from engine.fangfangtu_management import Policy, manage, policy, trade
from engine.fangfangtu_patterns import CENT, SCALE, aggregate
from engine.fangfangtu_registry import EXITS, STRATEGIES, SUITES, suite
from engine.fangfangtu_timing import (
    simulate,
    submit,
)

__all__ = [
    "DYNAMIC",
    "EXITS",
    "Policy",
    "execute",
    "manage",
    "policy",
    "replay",
    "trade",
]


def execute(
    version,
    orders,
    channel,
    bars,
    tape,
    times,
    decisions,
    *,
    high_first,
    ema=None,
    regimes=None,
):
    if version == "V7":
        return simulate("V6", orders, channel, bars, tape, times, high_first=high_first)
    cfg = STRATEGIES[version]
    trades, log = [], []
    busy_through = -1
    for i, order in sorted(orders.items()):
        if i <= busy_through:
            continue
        record, position, m, _, structure = submit(
            "V6",
            order,
            channel,
            bars,
            tape,
            times,
            i,
            high_first,
            wide_stop=cfg.wide_stop,
        )
        info = decisions[times[5 * i]]
        if "pattern" in info:
            record["pattern"] = info["pattern"]
        log.append(record)
        if position is None:
            continue
        side = order.side
        entry = round(position["entry"] * SCALE) * side
        plan = (
            v13.objective(info, side)
            if info.get("step")
            else Policy("original")
            if version == "V8_early"
            else policy(bars[:i], side, info, entry)
        )
        if cfg.styled:
            if info["style"] == "swing":
                plan = Policy("swing", trail=True)
            else:
                plan = Policy("scalp", full=v10.scalp_target(info, side))
        # A gap beyond a resting target cannot realize a pre-entry gain.
        if plan.full is not None and plan.full <= entry:
            plan = Policy("gap")
        if cfg.fixed:
            # Place the first cent limit at or beyond 1R using the actual fill.
            risk = entry - side * round(position["initial_stop"] * SCALE)
            target = -((-(entry + risk)) // CENT) * CENT
            plan = Policy(plan.kind, full=target, trail=plan.trail)
        rolling = Rolling(cfg.stage, regimes=regimes) if cfg.stage else None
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
            cross=cfg.cross,
            fixed=cfg.fixed,
            runner=cfg.runner,
            patient=cfg.patient
            and info["setup_context"] == "trend"
            and not (
                cfg.family in ("V13", "V14", "V15")
                and info["regime"] == "broad"
                and info["step"] == 0
            ),
            ema=ema,
            rolling=rolling,
            wide_stop=cfg.wide_stop,
            be_1r=cfg.be_1r,
            ar_stop=cfg.ar_stop,
            unify_swing=cfg.unify_swing,
            ema_runner=cfg.ema_runner,
            fee_be=cfg.fee_be,
            full_runner=cfg.full_runner,
        )
        trades.append(trade(position, plan, legs, times, side))
        if version.startswith(("V10", "V11", "V12", "V13", "V14", "V15")):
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
        if "pattern" in info:
            excursion, confirmed = v13.risk_at_confirmation(
                bars, tape, times, side, entry, m, legs[-1][0], high_first
            )
            trades[-1].update(
                pattern=info["pattern"],
                regime=info["regime"],
                setup_context=info["setup_context"],
                confirmed_risk=excursion,
                risk_confirmed_at=confirmed,
            )
        if rolling:
            trades[-1].update(
                rolling.fields(times),
                half_reason=legs[0][2] if len(legs) == 2 else None,
            )
        busy_through = legs[-1][0] // 5
    return trades, log


def replay(
    rows,
    previous,
    *,
    dynamic=False,
    multi=False,
    quality=False,
    adaptive=False,
    course=False,
    second=False,
    manage_exits=False,
):
    second = second or manage_exits
    course = course or second
    adaptive = adaptive or course
    quality = quality or adaptive
    multi = multi or quality
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    selected, channel, decisions = screen(bars, times, previous)
    deals, alternative, ambiguous, journal = {}, {}, {}, []
    mode = suite(
        exits=True,
        dynamic=dynamic,
        multi=multi,
        quality=quality,
        adaptive=adaptive,
        course=course,
        second=second,
        manage_exits=manage_exits,
    )
    versions = SUITES[mode]
    candidates = selected["V7"]
    ema = v10.session_ema(bars) if multi and (candidates or course) else None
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
            if info["cost_ok"] and multi:
                info.update(v10.assess(bars[:i], order.side, ema))
                # V10.5 uses the nearest V7 obstacle as the gross room proxy.
                info["style_cost_ok"] = cost_screen(
                    info, Policy(info["style"]), order.side
                )["cost_ok"]
                if quality and v10.allowed(info, "V10.4"):
                    info.update(v11.assess(bars[:i], order, info, ema))
                    if adaptive:
                        info.update(v12.assess(bars[i - 1], order.side, info))
    if course:
        legacy = {
            i: order
            for i, order in candidates.items()
            if STRATEGIES["V12.3"].allowed(decisions[times[i * 5]])
        }
        candidates, decisions = v13.screen_course(
            bars, times, previous, channel, ema, legacy, decisions
        )
    regimes = {}  # shared only within one stock and one session
    for v in versions:
        cfg = STRATEGIES[v]
        if course and v == "V12.3":
            pool = legacy
        elif cfg.cost_filter:
            pool = {
                i: order
                for i, order in candidates.items()
                if cfg.allowed(decisions[times[i * 5]])
            }
        else:
            pool = candidates
        args = (
            v,
            pool,
            channel,
            bars,
            tape,
            times,
            decisions,
        )
        deals[v], log = execute(*args, high_first=True, ema=ema, regimes=regimes)
        alternative[v], _ = execute(*args, high_first=False, ema=ema, regimes=regimes)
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
        if not course and row["decision"] == "eligible" and row["V7_status"] is None:
            row["decision"] = "in_position"
    return deals, alternative, ambiguous, journal, list(decisions.values())
