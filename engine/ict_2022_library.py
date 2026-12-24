"""Strict distilled-library ICT 2022 Model on the frozen panels.

Every trading rule traces directly to ``ict-workspace/concepts/`` with zero
Abu/V15 rules and zero arbitrary bar-count or dollar-floor magic numbers:

1. HTF Daily Bias (``25-htf-bias/daily-bias.md``, ``01-market-structure/swing-high.md``,
   ``mss.md``): completed prior daily bars -> confirmed 3-bar daily swing
   highs/lows (``H_n > H_{n-1}`` and ``H_n > H_{n+1}``), daily MSS, and daily
   institutional order flow (IOF). Conflict or absence -> neutral (no trade).
2. NY Indices Killzones (``10-killzones/killzone-times-table.md``, EP17 25:38,
   EP41 03:24/05:53): AM 09:30-11:00 (bars 0-17) and PM 13:30-15:55 (bars
   48-76). Order placement must occur inside AM or PM; fills may occur after
   the window closes (EP18 48:30). A sweep pairs with MSS only inside the same
   session (AM sweep does not carry across NY lunch into PM).
3. Unswept Liquidity Pool Sweep (``02-liquidity/liquidity-pool.md``,
   ``liquidity-sweep.md``): live unswept pools seeded from PDH/PDL, unswept
   daily swings, and unswept confirmed 3-bar M5 swings (marked swept once
   breached).
4. MSS with Displacement (``01-market-structure/mss.md``,
   ``09-displacement/displacement-definition.md``): candle ``u`` closes in the
   trade direction strictly beyond the nearest prior confirmed 3-bar swing
   point (STH for longs, STL for shorts) with body >= 50% of its range
   ("volume of the move is inside the bodies", EP19 15:16).
5. FVG in Discount/Premium (``06-fair-value-gaps/fair-value-gap.md``,
   ``05-pd-arrays/dealing-range.md``, ``discount-array.md``,
   ``premium-array.md``): strict 3-candle wick-to-wick gap (``c1.h < c3.l``
   oriented) whose entry edge sits strictly in discount (``< EQ``) for longs
   or premium (``> EQ``) for shorts of the sweep-to-displacement dealing range.
6. Limit Order at FVG Near Edge (``31-models/ict-2022-model.md``, EP18 32:47,
   EP20 14:19): one resting limit order at a time at ``c3.l`` (long) /
   ``c3.h`` (short); automatically cancelled if the DOL target pool is taken
   before fill (``liquidity-pool.md``: once swept, a pool stops being a draw).
7. Structural Stop (``32-risk-management/stop-placement-by-pd-array.md``,
   EP06 36:06, EP25 43:39): two cents beyond candle 1 / candle 2 extreme
   (``min(c1.l, c2.l) - 2*CENT`` oriented), sized with the repository's 0.5%
   risk budget (``size()``) for apples-to-apples portfolio comparison with V15.
8. Opposing Unswept DOL Target & ICT Partial Takes
   (``02-liquidity/draw-on-liquidity.md``, ``32-risk-management/r-multiple.md``,
   ``partial-takes.md``): nearest unswept opposing liquidity pool beyond entry
   meeting the R-multiple floor:
   - ``ICT_LIB_1R``: >= 1:1 R (``ICT-2020-OTE-VOL01`` 41:51), single TP at DOL.
   - ``ICT_LIB_2R``: >= 2:1 R (``ICT-2017-OTE`` 17:17), single TP at DOL.
   - ``ICT_LIB_PARTIAL``: >= 2:1 R DOL, 50% partial at 1R -> SL to breakeven
     -> 50% runner to DOL (``partial-takes.md`` Conservative schedule).

This module is named outside ``fangfangtu*.py`` so the frozen V15 pipeline and
its SHA-256 lock remain completely untouched.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from engine.constants import TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu_compare import load_panel, session_rows, summarize
from engine.fangfangtu_patterns import CENT, SCALE, aggregate, size
from engine.fangfangtu_schema import as_table
from engine.stress import adverse_gross

VERSION = "ICT_LIB_2R"
VARIANTS = ("ICT_LIB_1R", "ICT_LIB_2R", "ICT_LIB_PARTIAL")
PANEL_ORDER = (
    "july",
    "history",
    "bridge",
    "november",
    "early_nov",
    "recent",
    "validation",
)
WINDOW_AM = frozenset(range(18))  # 09:30-11:00 NY (indices AM clipped at open)
WINDOW_PM = frozenset(range(48, 77))  # 13:30-15:55 NY (bar 77 closes at 16:00)
WINDOW = WINDOW_AM | WINDOW_PM
PM_START = 48

TRADE_FIELDS = [
    "version",
    "symbol",
    "date",
    "side",
    "status",
    "signal_bar",
    "valid_from",
    "entry_time",
    "entry",
    "exit_time",
    "exit",
    "reason",
    "exit_model",
    "limit",
    "initial_stop",
    "target",
    "target_r",
    "fraction",
    "ambiguous",
    "gross",
    "net",
    "net_tick",
]
ORDER_FIELDS = [
    "symbol",
    "date",
    "side",
    "status",
    "signal_bar",
    "valid_from",
    "entry_time",
    "entry",
    "exit_time",
    "exit",
    "reason",
    "exit_model",
    "limit",
    "initial_stop",
    "target",
    "target_r",
    "fraction",
    "ambiguous",
    "gross",
    "net",
    "net_tick",
]


def _variant_spec(variant: str) -> tuple[float, bool]:
    if variant == "ICT_LIB_1R":
        return 1.0, False
    if variant == "ICT_LIB_2R":
        return 2.0, False
    if variant == "ICT_LIB_PARTIAL":
        return 2.0, True
    raise ValueError(f"Unknown variant: {variant}")


def daily_bias(daily_bars: list[dict]) -> tuple[int, list[int], list[int]]:
    """Compute causal ICT Daily Bias and unswept daily liquidity pools.

    Uses only completed prior daily bars:
    - Confirmed 3-bar daily swing highs/lows (``swing-high.md``).
    - Most recent daily MSS (trade-through of a confirmed daily swing).
    - Daily IOF on the latest two completed sessions (``daily-bias.md`` #3):
      higher high without breaking prior low = +1; lower low without breaking
      prior high = -1; inside/outside bar = 0 (neutral).
    - When both daily MSS and daily IOF are present and disagree, output 0
      (neutral / no trade).

    Returns ``(bias, unswept_upside_pools, unswept_downside_pools)`` in raw
    scaled integer price coordinates (PDH and PDL are always included).
    """
    n = len(daily_bars)
    if n < 1:
        return 0, [], []
    pdh = daily_bars[-1]["h"]
    pdl = daily_bars[-1]["l"]
    unswept_highs: list[int] = []
    unswept_lows: list[int] = []
    last_mss = 0
    for d in range(n):
        dh, dl = daily_bars[d]["h"], daily_bars[d]["l"]
        remaining_h = [lvl for lvl in unswept_highs if dh <= lvl]
        if len(remaining_h) < len(unswept_highs):
            last_mss = 1
        unswept_highs = remaining_h
        remaining_l = [lvl for lvl in unswept_lows if dl >= lvl]
        if len(remaining_l) < len(unswept_lows):
            last_mss = -1
        unswept_lows = remaining_l
        if d >= 2:
            prev2, prev1 = daily_bars[d - 2], daily_bars[d - 1]
            if prev1["h"] > prev2["h"] and prev1["h"] > dh:
                unswept_highs.append(prev1["h"])
            if prev1["l"] < prev2["l"] and prev1["l"] < dl:
                unswept_lows.append(prev1["l"])
    iof = 0
    if n >= 2:
        prev, last = daily_bars[-2], daily_bars[-1]
        if last["h"] > prev["h"] and last["l"] >= prev["l"]:
            iof = 1
        elif last["l"] < prev["l"] and last["h"] <= prev["h"]:
            iof = -1
    if last_mss != 0 and iof != 0:
        bias = last_mss if last_mss == iof else 0
    else:
        bias = last_mss or iof
    up_pools = sorted(set(unswept_highs + [pdh]))
    dn_pools = sorted(set(unswept_lows + [pdl]), reverse=True)
    return bias, up_pools, dn_pools


def _seed_intraday_pools(prev_bars, side: int):
    """Collect unswept 3-bar swings and confirmed STHs from the prior session."""
    if not prev_bars:
        return [], [], []
    oprev = [b.oriented(side) for b in prev_bars]
    p_adv: list[int] = []
    p_opp: list[int] = []
    confirmed_sths: list[tuple[int, int]] = []
    for k in range(len(oprev)):
        p_adv = [p for p in p_adv if oprev[k].l >= p]
        p_opp = [p for p in p_opp if oprev[k].h <= p]
        if k >= 2:
            if oprev[k - 1].l < oprev[k - 2].l and oprev[k - 1].l < oprev[k].l:
                p_adv.append(oprev[k - 1].l)
            if oprev[k - 1].h > oprev[k - 2].h and oprev[k - 1].h > oprev[k].h:
                p_opp.append(oprev[k - 1].h)
                confirmed_sths.append((-len(oprev) + k - 1, oprev[k - 1].h))
    return p_adv, p_opp, confirmed_sths


def _exit_from_fill(
    side: int,
    filled_m: int,
    fill_o: int,
    limit_o: int,
    stop_o: int,
    target_o: int,
    tape,
    *,
    partial: bool,
    high_first: bool,
):
    """Simulate minute-by-minute exit after fill.

    Returns ``(exit_m, avg_exit_raw, reason)``. Under ``partial=True``
    (``partial-takes.md`` Conservative schedule), 50% closes at +1R and the
    stop moves to breakeven (``fill_o``), with the remaining 50% targeting
    ``target_o`` or the session close.
    """
    init_risk = limit_o - stop_o
    tp1_o = fill_o + init_risk
    guarded = stop_o
    stop_reason = "stop"
    legs: list[tuple[int, int, str]] = []
    for k in range(filled_m, len(tape)):
        op, hi, lo, cl = tape[k]
        op_o = side * op
        raw_path = (op, hi, lo, cl) if high_first else (op, lo, hi, cl)
        path_o = [side * p for p in raw_path]
        at_open = True
        if k == filled_m and op_o > limit_o:
            idx = next(j for j, x in enumerate(path_o) if x <= limit_o)
            path_o = path_o[idx:]
            at_open = False
        done = False
        for j, x in enumerate(path_o):
            opening = at_open and j == 0
            if x <= guarded:
                px = side * (op_o if opening else guarded)
                legs.append((k, px, stop_reason))
                done = True
                break
            if partial and not legs and x >= tp1_o:
                px1 = side * (op_o if opening else tp1_o)
                legs.append((k, px1, "partial_1r"))
                if fill_o > guarded:
                    guarded, stop_reason = fill_o, "breakeven"
            if x >= target_o:
                px = side * (op_o if opening else target_o)
                legs.append((k, px, "target"))
                done = True
                break
        if done:
            break
    if not legs or (partial and len(legs) == 1 and legs[0][2] == "partial_1r"):
        legs.append((len(tape) - 1, tape[-1][3], "session_close"))
    if len(legs) == 2:
        avg_exit = (legs[0][1] + legs[1][1]) / 2
    else:
        avg_exit = float(legs[0][1])
    return legs[-1][0], avg_exit, legs[-1][2]


def _simulate_day(
    bars,
    tape,
    times,
    bias: int,
    up_daily_pools: list[int],
    dn_daily_pools: list[int],
    prev_bars,
    variant: str,
    *,
    high_first: bool,
):
    """Single strictly chronological pass over a session."""
    if bias == 0:
        return [], []
    min_r, partial = _variant_spec(variant)
    side = bias
    o_bars = [b.oriented(side) for b in bars]
    adv_pools = list(dn_daily_pools) if side == 1 else [-p for p in up_daily_pools]
    opp_pools = list(up_daily_pools) if side == 1 else [-p for p in dn_daily_pools]
    p_adv, p_opp, confirmed_sths = _seed_intraday_pools(prev_bars, side)
    adv_pools.extend(p_adv)
    opp_pools.extend(p_opp)

    last_sweep_bar: int | None = None
    last_sweep_low: int | None = None
    swept_sth_target: int | None = None
    active_order: dict | None = None
    traded_today = False
    trades: list[dict] = []
    journal: list[dict] = []

    for i in range(len(bars)):
        # Step A: on bar i's minutes, manage any active resting limit order
        # placed after a completed bar <= i - 1.
        if active_order is not None and not traded_today:
            limit_o = active_order["entry_o"]
            stop_o = active_order["stop_o"]
            target_o = active_order["target_o"]
            filled_m = None
            fill_o = None
            cancelled = False
            for m in range(5 * i, 5 * (i + 1)):
                op, hi, lo, cl = tape[m]
                op_o = side * op
                if op_o >= target_o:
                    cancelled = True
                    break
                if op_o <= limit_o:
                    filled_m, fill_o = m, op_o
                    break
                raw_mid = (hi, lo, cl) if high_first else (lo, hi, cl)
                for x in (side * p for p in raw_mid):
                    if x >= target_o:
                        cancelled = True
                        break
                    if x <= limit_o:
                        filled_m, fill_o = m, limit_o
                        break
                if cancelled or filled_m is not None:
                    break
            if cancelled:
                journal.append(
                    dict(
                        side="long" if side == 1 else "short",
                        status="cancelled_dol_taken",
                        signal_bar=times[5 * active_order["sig"]],
                        valid_from=times[5 * (active_order["sig"] + 1)],
                        limit=(side * limit_o) / SCALE,
                        initial_stop=(side * stop_o) / SCALE,
                        target=(side * target_o) / SCALE,
                        target_r=(target_o - limit_o) / (limit_o - stop_o),
                        fraction=size((side * limit_o) / SCALE, (side * stop_o) / SCALE),
                        ambiguous=0,
                    )
                )
                active_order = None
            elif filled_m is not None:
                exit_m, avg_exit_raw, reason = _exit_from_fill(
                    side,
                    filled_m,
                    fill_o,
                    limit_o,
                    stop_o,
                    target_o,
                    tape,
                    partial=partial,
                    high_first=high_first,
                )
                entry_px = (side * fill_o) / SCALE
                exit_val = avg_exit_raw / SCALE
                frac = size((side * limit_o) / SCALE, (side * stop_o) / SCALE)
                gross = adverse_gross(entry_px, exit_val, side, 0)
                tick = adverse_gross(entry_px, exit_val, side, TICK_SIZE)
                rec = dict(
                    side="long" if side == 1 else "short",
                    status="filled",
                    signal_bar=times[5 * active_order["sig"]],
                    valid_from=times[5 * (active_order["sig"] + 1)],
                    entry_time=times[filled_m],
                    entry=entry_px,
                    exit_time=times[exit_m],
                    exit=exit_val,
                    reason=reason,
                    exit_model=variant.lower(),
                    limit=(side * limit_o) / SCALE,
                    initial_stop=(side * stop_o) / SCALE,
                    target=(side * target_o) / SCALE,
                    target_r=(target_o - limit_o) / (limit_o - stop_o),
                    fraction=frac,
                    ambiguous=0,
                    gross=gross * frac,
                    net=net_of_commission(gross) * frac,
                    net_tick=net_of_commission(tick) * frac,
                )
                trades.append(rec)
                journal.append(rec)
                traded_today = True
                active_order = None
                break

        # Step B: bar i has now closed. Update pools, confirmed 3-bar swings,
        # and session-scoped sweep state.
        if i == PM_START:
            # Start of NY PM session: do not pair an AM sweep across NY lunch
            # with a PM MSS (killzone-times-table.md).
            last_sweep_bar = None
            last_sweep_low = None
            swept_sth_target = None

        bi = o_bars[i]
        swept_any = any(bi.l < p for p in adv_pools)
        adv_pools = [p for p in adv_pools if bi.l >= p]
        opp_pools = [p for p in opp_pools if bi.h <= p]

        if i >= 2:
            if o_bars[i - 1].l < o_bars[i - 2].l and o_bars[i - 1].l < bi.l:
                adv_pools.append(o_bars[i - 1].l)
            if o_bars[i - 1].h > o_bars[i - 2].h and o_bars[i - 1].h > bi.h:
                confirmed_sths.append((i - 1, o_bars[i - 1].h))
                opp_pools.append(o_bars[i - 1].h)

        if swept_any:
            last_sweep_bar = i
            last_sweep_low = bi.l
            prior_sths = [h for idx_s, h in confirmed_sths if idx_s < i and h > bi.l]
            swept_sth_target = prior_sths[-1] if prior_sths else None
        elif last_sweep_bar is not None and bi.l < last_sweep_low:
            last_sweep_low = bi.l

        # Step C: check for MSS + Displacement + FVG in Discount/Premium
        # completing at bar i (c1 = i-2, displacement c2 = i-1, c3 = i).
        if (
            active_order is None
            and not traded_today
            and i in WINDOW
            and i >= 2
            and last_sweep_bar is not None
            and swept_sth_target is not None
            and (i - 1) > last_sweep_bar
        ):
            u = i - 1
            c1, c2, c3 = o_bars[u - 1], o_bars[u], o_bars[u + 1]
            disp_ok = (
                c2.c > c2.o
                and 2 * (c2.c - c2.o) >= (c2.h - c2.l)
                and c2.c > swept_sth_target
            )
            fvg_ok = c1.h < c3.l
            if disp_ok and fvg_ok:
                entry_o = c3.l
                stop_o = min(c1.l, c2.l) - 2 * CENT
                risk_o = entry_o - stop_o
                dr_hi = max(b.h for b in o_bars[last_sweep_bar : i + 1])
                dr_eq = (last_sweep_low + dr_hi) / 2
                valid_targets = [
                    p
                    for p in opp_pools
                    if p > entry_o and (p - entry_o) >= min_r * risk_o
                ]
                if risk_o > 0 and entry_o < dr_eq and valid_targets:
                    active_order = dict(
                        sig=i,
                        entry_o=entry_o,
                        stop_o=stop_o,
                        target_o=min(valid_targets),
                    )

    if active_order is not None and not traded_today:
        limit_o = active_order["entry_o"]
        stop_o = active_order["stop_o"]
        target_o = active_order["target_o"]
        journal.append(
            dict(
                side="long" if side == 1 else "short",
                status="expired",
                signal_bar=times[5 * active_order["sig"]],
                valid_from=times[5 * (active_order["sig"] + 1)],
                limit=(side * limit_o) / SCALE,
                initial_stop=(side * stop_o) / SCALE,
                target=(side * target_o) / SCALE,
                target_r=(target_o - limit_o) / (limit_o - stop_o),
                fraction=size((side * limit_o) / SCALE, (side * stop_o) / SCALE),
                ambiguous=0,
            )
        )
    return trades, journal


def run_day(
    rows,
    bias: int,
    up_daily_pools: list[int],
    dn_daily_pools: list[int],
    variant: str = VERSION,
    prev_bars=None,
):
    if bias == 0:
        return [], [], []
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    trades, journal = _simulate_day(
        bars,
        tape,
        times,
        bias,
        up_daily_pools,
        dn_daily_pools,
        prev_bars,
        variant,
        high_first=True,
    )
    alt_trades, _ = _simulate_day(
        bars,
        tape,
        times,
        bias,
        up_daily_pools,
        dn_daily_pools,
        prev_bars,
        variant,
        high_first=False,
    )
    if trades or alt_trades:
        sig_p = [
            (t["entry_time"], t["exit_time"], round(t["exit"], 6), t["reason"])
            for t in trades
        ]
        sig_a = [
            (t["entry_time"], t["exit_time"], round(t["exit"], 6), t["reason"])
            for t in alt_trades
        ]
        if sig_p != sig_a:
            for t in trades:
                t["ambiguous"] = 1
    return trades, alt_trades, journal


def run_panel(panel: str, cache: Path, out: Path, variants=VARIANTS):
    unknown = set(variants) - set(VARIANTS)
    if unknown:
        raise ValueError(f"Unknown variants: {sorted(unknown)}")
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    frames, calendar, manifest = load_panel(panel, cache)
    frames = list(frames)
    all_trades, all_summary, all_curves = [], [], []
    for variant in variants:
        trades, days, omitted, journal = [], [], [], []
        for symbol, frame in frames:
            daily_hist: list[dict] = []
            prev_bars = None
            valid = 0
            for day, rows, reason, reset in session_rows(frame, calendar):
                if reset:
                    daily_hist = []
                    prev_bars = None
                if reason:
                    daily_hist = []
                    prev_bars = None
                    omitted.append([symbol, day, reason])
                    continue
                rows = rows.assign(time=rows.index.strftime("%H:%M"))
                valid += 1
                bias, up_d, dn_d = daily_bias(daily_hist)
                day_trades, alt_trades, day_journal = run_day(
                    rows, bias, up_d, dn_d, variant, prev_bars=prev_bars
                )
                for r in day_trades:
                    trades.append(dict(r, version=variant, symbol=symbol, date=day))
                for r in day_journal:
                    journal.append(dict(r, symbol=symbol, date=day))
                days.append(
                    dict(
                        version=variant,
                        symbol=symbol,
                        date=day,
                        trades=len(day_trades),
                        gross=sum(t["gross"] for t in day_trades),
                        net=sum(t["net"] for t in day_trades),
                        one_tick=sum(t["net_tick"] for t in day_trades),
                        low_first=sum(t["net"] for t in alt_trades),
                        ambiguous=sum(t["ambiguous"] for t in day_trades),
                    )
                )
                bars_today, _ = aggregate(rows)
                daily_hist.append(
                    dict(
                        o=bars_today[0].o,
                        h=max(b.h for b in bars_today),
                        l=min(b.l for b in bars_today),
                        c=bars_today[-1].c,
                    )
                )
                prev_bars = bars_today
            if not valid or (panel != "extra" and valid < 0.9 * len(calendar)):
                raise ValueError(f"{symbol} coverage below 90% on {panel}")
        trades_df = as_table(trades, TRADE_FIELDS)
        daily_df = pd.DataFrame(days)
        summary, curves = summarize(trades_df, daily_df, calendar, (variant,))
        all_trades.append(trades_df)
        all_summary.append(summary)
        all_curves.append(curves)
        orders_df = as_table(journal, ORDER_FIELDS)
        if variant == VERSION:
            yearly = (1 + curves[["gross", "net", "one_tick"]]).groupby(
                [curves.version, curves.symbol, curves.date.str[:4].rename("year")]
            ).prod() - 1
            for name, table in [
                ("trades", trades_df),
                ("daily", daily_df),
                ("orders", orders_df),
                ("summary", summary),
                ("curves", curves),
                ("yearly", yearly.reset_index()),
            ]:
                table.to_csv(out / f"{panel}_{name}.csv", index=False)
    combined_summary = pd.concat(all_summary, ignore_index=True)
    combined_trades = pd.concat(all_trades, ignore_index=True)
    combined_curves = pd.concat(all_curves, ignore_index=True)
    combined_summary.to_csv(out / f"{panel}_variants_summary.csv", index=False)
    combined_trades.to_csv(out / f"{panel}_variants_trades.csv", index=False)
    combined_curves.to_csv(out / f"{panel}_variants_curves.csv", index=False)
    (out / f"{panel}_sha256.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True)
    )
    return combined_summary, combined_trades


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--panel",
        choices=[*PANEL_ORDER, "extra", "all"],
        default="history",
    )
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--variants", default=",".join(VARIANTS))
    args = parser.parse_args()
    panels = PANEL_ORDER if args.panel == "all" else (args.panel,)
    variants = tuple(v.strip() for v in args.variants.split(",") if v.strip())
    for panel in panels:
        out = args.out or Path("results") / "fft-ict-lib"
        summary, _ = run_panel(panel, args.cache, out, variants)
        for variant in variants:
            line = summary[
                (summary.symbol == "portfolio") & (summary.version == variant)
            ]
            print(
                panel,
                variant,
                line[["trades", "wins", "net", "drawdown", "one_tick"]]
                .to_string(index=False, float_format=lambda n: f"{n:.3%}"),
            )


if __name__ == "__main__":
    main()
