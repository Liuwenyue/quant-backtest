"""ICT 2022 Model as its own strategy on the frozen panels.

Skeleton (ict-workspace concepts/31-models/ict-2022-model.md, all eight
steps required):

    HTF bias -> New York window -> liquidity sweep -> MSS with displacement
    -> FVG inside the displacement leg -> limit entry at the FVG near edge
    -> stop beyond the displacement candle -> target at the next pool.

The fangfangtu pipeline stays untouched. This module reuses only shared
pieces: bar aggregation, the minute tape, sizing, costs and curves.

Project choices where ICT gives no number, each documented in
docs/fangfangtu-ict.md:

- New York windows clipped to the session: the placement signal closes by
  bar 17 (09:30-11:00, the AM window 08:30-11:00 clipped at the open) or
  bars 48-76 (13:30-15:55, the PM window with at least one bar left before
  the 16:00 close).
- HTF bias proxy: the prior complete session's close versus its open.
- Lookback prefix: the prior complete session's final twelve five-minute
  bars seed the liquidity-pool lookback at the open with zero lookahead.
- FVG near edge: the third candle's facing extreme (candle 3 low for a
  bullish FVG, candle 3 high for a bearish FVG).
- Stop: two cents beyond the far extreme of candle 1 and candle 2 of the
  three-bar FVG ("one tick two ticks above that", EP25 43:39; mirrored
  below for longs).
- Target: the far extreme of the twelve bars before the signal when it
  sits beyond entry in the trade direction, otherwise hold to the stop
  or the session close.
- The limit order lives twelve bars, then cancels.
- A twenty-cent minimum risk floor (RISK_FLOOR) so round-trip fees
  cannot dominate the risk budget.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from engine.constants import TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu_compare import load_panel, session_rows, summarize
from engine.fangfangtu_management import fee_breakeven
from engine.fangfangtu_patterns import CENT, SCALE, aggregate, outside, size
from engine.fangfangtu_schema import as_table
from engine.fangfangtu_timing import good_signal
from engine.fangfangtu_v10 import session_ema
from engine.fangfangtu_v12 import lost_ema
from engine.stress import adverse_gross

VERSION = "ICT"
# Management variants. ``ICT`` is the frozen pure model (exit on the
# stop, the twelve-bar target or the session close). Each variant keeps
# the same entries and adds one management layer borrowed from the Abu
# pipeline, to test whether position management lets the pure model
# catch up with V15. See docs/fangfangtu-ict.md.
#
# - ICT_RUN: V15 full_runner + fee_be + lost_ema. Touching the Step 8
#   target (or closing a five-minute bar at >= +1R when target is None)
#   arms the runner, raises the stop to fee_breakeven (V15.4), and holds
#   until the raised stop, an EMA20 trend break (lost_ema at five-minute
#   boundaries), or the session close.
# - ICT_RUN_EMA: ICT_RUN plus V15.1 actual_risk stop tightening. After
#   two consecutive strong trend bars closing further beyond entry,
#   tighten the protective stop to one cent beyond the extreme since entry.
VARIANTS = ("ICT", "ICT_RUN", "ICT_RUN_EMA")
PANEL_ORDER = (
    "july",
    "history",
    "bridge",
    "november",
    "early_nov",
    "recent",
    "validation",
)
# Order placement windows in five-minute bar indices from the 09:30 open.
# ICT indices AM 08:30-11:00 clips to bars 0-17 at the session open,
# indices PM 13:30-16:00 runs bars 48-76 (bar 77 closes at the 16:00 bell).
WINDOW_AM = frozenset(range(18))
WINDOW_PM = frozenset(range(48, 77))
WINDOW = WINDOW_AM | WINDOW_PM
ORDER_LIFE = 12  # bars the limit order stays alive after the signal close
RISK_FLOOR = 20 * CENT  # project floor so fees cannot exceed the risk budget
LOOKBACK = 12  # bars for prior liquidity pool and target extreme
SWEEP_SPAN = 4  # maximum bars from sweep to displacement candle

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
    "fraction",
    "ambiguous",
    "gross",
    "net",
    "net_tick",
]


def find_setup(bars, bias, offset=0):
    """One 2022-model setup ending at the last completed bar (the signal).

    The canonical sequence (EP06 15:14, EP24 33:30, EP12 37:16):

    - Step 3: the sweep bar ``t`` (in the current session, ``t >= offset``)
      wicks through the preceding twelve-bar liquidity pool against the
      trade direction (SSL for longs, BSL for shorts).
    - Step 4: the displacement candle ``u = n - 2`` (within four bars of
      ``t``) is an energetic trend bar closing through the short-term
      extreme formed from ``t`` through ``u - 1`` (MSS).
    - Step 5: strict three-candle FVG between candle 1 (``u - 1``) and
      candle 3 (``u + 1 = n - 1``, the signal bar just closed).
    - Step 6: limit order at the FVG near edge (oriented ``c3.l``: raw
      ``c3.l`` for longs, raw ``c3.h`` for shorts).
    - Step 7: stop two cents beyond the far extreme of candle 1 and
      candle 2 (oriented ``min(c1.l, c2.l) - 2*CENT``), strictly on the
      adverse side of entry and at least ``RISK_FLOOR`` away.
    - Step 8: target at the highest oriented high of the twelve bars
      preceding the signal when it sits strictly beyond entry.

    All price comparisons run in ``Bar.oriented(bias)`` coordinates so
    long and short setups are exact mathematical mirrors.
    """
    if bias == 0:
        return None
    side = bias
    n = len(bars)
    u = n - 2
    first_sweep = max(LOOKBACK, offset, u - SWEEP_SPAN)
    if u <= first_sweep or n < LOOKBACK + 1:
        return None
    # Step 4 (part 1): energetic displacement candle in the trade direction.
    if not good_signal(bars[u], side):
        return None
    o_bars = [b.oriented(side) for b in bars]
    # Step 5: strict three-candle FVG (candle 1 high < candle 3 low, oriented).
    if not (o_bars[u - 1].h < o_bars[u + 1].l):
        return None
    # Step 6 & 7: limit entry at FVG near edge, stop 2 cents beyond candle 1/2.
    entry_o = o_bars[u + 1].l
    stop_o = min(o_bars[u - 1].l, o_bars[u].l) - 2 * CENT
    if entry_o - stop_o < RISK_FLOOR:
        return None
    # Step 3 & Step 4 (part 2): find the most recent qualifying sweep bar t
    # within SWEEP_SPAN bars before u whose short-term extreme u closed beyond.
    sweep = None
    for t in range(u - 1, first_sweep - 1, -1):
        pool = min(b.l for b in o_bars[t - LOOKBACK : t])
        if o_bars[t].l >= pool:
            continue
        short_term_extreme = max(b.h for b in o_bars[t:u])
        if o_bars[u].c <= short_term_extreme:
            continue
        sweep = t
        break
    if sweep is None:
        return None
    # Step 8: next liquidity pool from the twelve bars before the signal.
    prior_high = max(b.h for b in o_bars[n - 1 - LOOKBACK : n - 1])
    target_o = prior_high if prior_high > entry_o else None
    return dict(
        side=side,
        entry=side * entry_o,
        stop=side * stop_o,
        target=side * target_o if target_o is not None else None,
        signal=n - 1 - offset,
        displacement=u - offset,
        sweep=sweep - offset,
    )


def execute(setup, tape, times, bars, means, variant=VERSION, *, high_first=True):
    """Match the limit order on the minute tape, then manage to exit.

    ``ICT`` exits on the initial stop, the target or the close. The
    management variants keep running after the target: the position
    survives as a runner whose stop only ever moves towards the trade,
    and the session close still ends everything. ``bars`` and ``means``
    are the full session's five-minute bars and their session-seeded
    EMA20, passed by the caller so the trend break reads the same
    series the Abu pipeline uses.
    """
    side = setup["side"]
    entry = setup["entry"]
    stop = setup["stop"]
    target = setup["target"]
    limit_o = side * entry
    stop_o = side * stop
    target_o = side * target if target is not None else None
    signal_time = times[5 * setup["signal"]]
    start = 5 * (setup["signal"] + 1)
    fraction = size(entry / SCALE, stop / SCALE)
    init_risk = limit_o - stop_o
    fill = None
    for m in range(start, min(start + 5 * ORDER_LIFE, len(tape))):
        op, high, low, _ = tape[m]
        op_o = side * op
        adverse_o = min(side * high, side * low)
        if op_o <= limit_o:
            fill = (m, op_o)
            break
        if adverse_o <= limit_o:
            fill = (m, limit_o)
            break
    if fill is None:
        return dict(
            side="long" if side == 1 else "short",
            status="expired",
            signal_bar=signal_time,
            valid_from=times[start],
            limit=entry / SCALE,
            initial_stop=stop / SCALE,
            target=target / SCALE if target is not None else None,
            fraction=fraction,
            ambiguous=0,
        )
    first, price_o = fill
    price = side * price_o
    be_o = fee_breakeven(price_o)
    runner = variant != VERSION
    ar_stop = variant == "ICT_RUN_EMA"
    guarded = stop_o
    stop_reason = "stop"
    ar_level = None
    armed = False
    initial = first // 5
    exit_m, exit_px, reason = len(tape) - 1, tape[-1][3], "session_close"
    for k in range(first, len(tape)):
        op, high, low, close = tape[k]
        op_o = side * op
        bar_i = k // 5
        if runner and k % 5 == 0 and bar_i > initial:
            # Five-minute boundary: evaluate management gates on closed
            # bars, matching fangfangtu_management.py.
            if ar_stop and ar_level is None and bar_i >= initial + 2:
                a, b = (bar.oriented(side) for bar in bars[bar_i - 2 : bar_i])
                if b.c > a.c > price_o and good_signal(a, 1) and good_signal(b, 1):
                    floor = min(bar.oriented(side).l for bar in bars[initial:bar_i])
                    ar_level = outside(floor, -1)
            if ar_level is not None and ar_level > guarded:
                guarded, stop_reason = ar_level, "actual_risk"
            if (
                not armed
                and target_o is None
                and bars[bar_i - 1].oriented(side).c >= price_o + init_risk
            ):
                armed = True
                if be_o > guarded:
                    guarded, stop_reason = be_o, "breakeven"
            if armed and bar_i >= initial + 2 and lost_ema(bars[:bar_i], side, means):
                exit_m = k
                exit_px = op
                reason = stop_reason if op_o <= guarded else "lost_ema"
                break
        raw_path = (op, high, low, close) if high_first else (op, low, high, close)
        path = [side * p for p in raw_path]
        at_open = True
        if k == first and op_o > limit_o:
            # Trim pre-fill price movement on the entry minute.
            idx = next(j for j, x in enumerate(path) if x <= limit_o)
            path = path[idx:]
            at_open = False
        exited = False
        for j, x in enumerate(path):
            opening = at_open and j == 0
            if x <= guarded:
                exit_m = k
                exit_px = side * (op_o if opening else guarded)
                reason = stop_reason
                exited = True
                break
            if target_o is not None and x >= target_o:
                if runner:
                    if not armed:
                        armed = True
                        if be_o > guarded:
                            guarded, stop_reason = be_o, "breakeven"
                else:
                    exit_m = k
                    exit_px = side * (op_o if opening else target_o)
                    reason = "target"
                    exited = True
                    break
        if exited:
            break
    entry_px = price / SCALE
    exit_val = exit_px / SCALE
    gross = adverse_gross(entry_px, exit_val, side, 0)
    tick = adverse_gross(entry_px, exit_val, side, TICK_SIZE)
    return dict(
        side="long" if side == 1 else "short",
        status="filled",
        valid_from=times[start],
        signal_bar=signal_time,
        entry_time=times[first],
        entry=entry_px,
        exit_time=times[exit_m],
        exit=exit_val,
        reason=reason,
        exit_model="ict_2022_model" if not runner else f"ict_2022_model_{variant.lower()}",
        limit=entry / SCALE,
        initial_stop=stop / SCALE,
        target=target / SCALE if target is not None else None,
        fraction=fraction,
        ambiguous=0,
        gross=gross * fraction,
        net=net_of_commission(gross) * fraction,
        net_tick=net_of_commission(tick) * fraction,
    )


def _simulate_day(orders, tape, times, bars, means, variant, *, high_first):
    trades, journal = [], []
    busy_through = -1
    traded_today = False
    for i in sorted(orders):
        if i <= busy_through or traded_today:
            continue
        record = execute(
            orders[i], tape, times, bars, means, variant, high_first=high_first
        )
        journal.append(record)
        if record["status"] != "filled":
            # One resting limit order at a time: bars i .. i + ORDER_LIFE - 1
            # are occupied until expiry, preventing stacked orders or clock rewinds.
            busy_through = i + ORDER_LIFE - 1
            continue
        trades.append(record)
        # One shot per session: the model is a daily decision, not a
        # repeatable intraday pattern.
        traded_today = True
        busy_through = record_exit_bar(record, times)
    return trades, journal


def run_day(rows, bias, variant=VERSION, prev_bars=None):
    if bias == 0:
        return [], [], []
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    means = session_ema(bars)
    prefix = list(prev_bars[-LOOKBACK:]) if prev_bars else []
    offset = len(prefix)
    full_bars = prefix + bars
    orders = {}
    for i in range(1, len(bars)):
        s = i - 1
        if s not in WINDOW:
            continue
        setup = find_setup(full_bars[: offset + i], bias, offset=offset)
        if setup is None:
            continue
        orders[i] = setup
    if not orders:
        return [], [], []
    trades, journal = _simulate_day(
        orders, tape, times, bars, means, variant, high_first=True
    )
    alt_trades, _ = _simulate_day(
        orders, tape, times, bars, means, variant, high_first=False
    )
    if trades:
        sig_primary = [
            (t["entry_time"], t["exit_time"], t["exit"], t["reason"]) for t in trades
        ]
        sig_alt = [
            (t["entry_time"], t["exit_time"], t["exit"], t["reason"])
            for t in alt_trades
        ]
        if sig_primary != sig_alt:
            for t in trades:
                t["ambiguous"] = 1
    return trades, alt_trades, journal


def record_exit_bar(record, times):
    return times.index(record["exit_time"]) // 5


def run_panel(panel, cache, out, variants=VARIANTS):
    unknown = set(variants) - set(VARIANTS)
    if unknown:
        raise ValueError(f"Unknown variants: {sorted(unknown)}")
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    frames, calendar, manifest = load_panel(panel, cache)
    # load_panel yields a generator; every variant needs its own pass,
    # so materialise the frames once.
    frames = list(frames)
    all_trades, all_summary, all_curves = [], [], []
    for variant in variants:
        trades, days, omitted, journal = [], [], [], []
        for symbol, frame in frames:
            previous = None
            prev_bars = None
            valid = 0
            for day, rows, reason, reset in session_rows(frame, calendar):
                if reset:
                    previous = None
                    prev_bars = None
                if reason:
                    previous = None
                    prev_bars = None
                    omitted.append([symbol, day, reason])
                    continue
                rows = rows.assign(time=rows.index.strftime("%H:%M"))
                valid += 1
                bias = 0
                if previous is not None:
                    prev_open = previous.open.iloc[0]
                    prev_close = previous.close.iloc[-1]
                    bias = (
                        1
                        if prev_close > prev_open
                        else -1
                        if prev_close < prev_open
                        else 0
                    )
                day_trades, alt_trades, day_journal = run_day(
                    rows, bias, variant, prev_bars=prev_bars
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
                previous = rows
                prev_bars, _ = aggregate(rows)
            if not valid or valid < 0.9 * len(calendar):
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
        choices=[*PANEL_ORDER, "all"],
        default="history",
    )
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--variants", default=",".join(VARIANTS))
    args = parser.parse_args()
    panels = PANEL_ORDER if args.panel == "all" else (args.panel,)
    variants = tuple(v.strip() for v in args.variants.split(",") if v.strip())
    for panel in panels:
        out = args.out or Path("results") / "fft-ict"
        summary, trades = run_panel(panel, args.cache, out, variants)
        for variant in variants:
            line = summary[(summary.symbol == "portfolio") & (summary.version == variant)]
            print(
                panel,
                variant,
                line[["trades", "wins", "net", "drawdown", "one_tick"]]
                .to_string(index=False, float_format=lambda n: f"{n:.3%}"),
            )


if __name__ == "__main__":
    main()
