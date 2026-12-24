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
  bars 48-77 (13:30-16:00, the PM window).
- HTF bias proxy: the prior complete session's close versus its open.
- FVG near edge: the third candle's facing extreme.
- Stop: one cent beyond the displacement candle's extreme.
- Target: the highest high of the twelve bars before the signal when it
  sits above entry, otherwise hold to the stop or the session close.
- The limit order lives twelve bars, then cancels.
- A four-cent minimum risk to cover round-trip fees.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from engine.constants import TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_compare import load_panel, session_rows, summarize
from engine.fangfangtu_management import fee_breakeven
from engine.fangfangtu_patterns import CENT, SCALE, aggregate, size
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
# - ICT_RUN: after the target fills, instead of exiting, raise the stop
#   to the fee-breakeven level (V15.4 fee_be) and hold the runner. The
#   exit is the raised stop, an EMA20 trend break (lost_ema) or the
#   session close.
# - ICT_RUN_EMA: ICT_RUN plus a 1R trailing guard. Once the trade is a
#   full initial risk in favour, the stop follows the closer of the
#   fee-breakeven level and the last closed bar's extreme minus one
#   cent (V15.1 actual_risk semantics).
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
# indices PM 13:30-16:00 is bars 48-77.
WINDOW_AM = frozenset(range(18))
WINDOW_PM = frozenset(range(48, 78))
WINDOW = WINDOW_AM | WINDOW_PM
ORDER_LIFE = 12  # bars the limit order stays alive after the signal close
RISK_FLOOR = 20 * CENT  # project floor so fees cannot exceed the risk budget


def find_setup(bars, bias):
    """One 2022-model setup ending at the last completed bar (the signal).

    The canonical sequence (EP06 15:14, EP24 33:30, EP12 37:16):

    - the sweep bar wicks through a known pool,
    - the MSS displaces through the short-term extreme created by the
      sweep, leaving a three-candle FVG inside that leg,
    - the limit order rests at the FVG near edge for the pullback back
      into the imbalance,
    - the stop sits one cent beyond the displacement candle's far
      extreme ("above the high of candle number two", EP06 36:06),
    - the target is the next pool beyond the displacement leg.

    Raw coordinates with explicit sides, no oriented magic. A long setup
    sweeps lows and breaks down first, then buys the pullback into the
    bearish FVG with the stop above the displacement candle's high.
    A short setup mirrors it.
    """
    if bias == 0 or len(bars) < 13:
        return None
    side = bias
    n = len(bars)
    for t in range(max(13, n - 15), n - 3):
        # Step 3: the sweep bar wicks through the preceding twelve-bar
        # pool against the trade direction.
        if side == 1:
            pool = min(b.l for b in bars[t - 12 : t])
            if bars[t].l >= pool:
                continue
        else:
            pool = max(b.h for b in bars[t - 12 : t])
            if bars[t].h <= pool:
                continue
        # Step 4: MSS within four bars, an energetic candle closing
        # through the short-term extreme made by the sweep.
        for u in range(t + 1, min(t + 5, n - 1)):
            if side == 1:
                if not good_signal(bars[u], -1) or bars[u].c >= bars[t].l:
                    continue
                # Step 5: bearish FVG, gap between candle one's high and
                # candle three's low inside the downward leg.
                if bars[u - 1].h <= bars[u + 1].l:
                    continue
                # Step 6: limit buy at the third candle's low, the near
                # edge of the gap zone.
                entry = bars[u + 1].l
                # Step 7: two ticks above the swing-high candle that
                # creates the FVG ("one tick two ticks above that",
                # EP25 43:39). The displacement candle is the tighter
                # alternative ICT also allows.
                stop = bars[u - 1].h + 2 * CENT
                if stop - entry < RISK_FLOOR:
                    continue
                # Step 8: the next old-high pool above entry.
                highs = [b.h for b in bars[n - 12 : n]]
                target = max(highs) if max(highs) > entry else None
            else:
                if not good_signal(bars[u], 1) or bars[u].c <= bars[t].h:
                    continue
                # Step 5: bullish FVG, gap between candle one's low and
                # candle three's high inside the upward leg.
                if bars[u - 1].l >= bars[u + 1].h:
                    continue
                # Step 6: limit sell at the third candle's high.
                entry = bars[u + 1].h
                # Step 7: two ticks above the swing-high candle that
                # creates the FVG (EP25 43:39).
                stop = bars[u - 1].h + 2 * CENT
                if stop - entry < RISK_FLOOR:
                    continue
                # Step 8: the next old-low pool below entry.
                lows = [b.l for b in bars[n - 12 : n]]
                target = min(lows) if min(lows) < entry else None
            return dict(
                side=side,
                entry=entry,
                stop=stop,
                target=target,
                signal=n - 1,
                displacement=u,
                sweep=t,
            )
    return None


def execute(setup, tape, times, bars, means, variant=VERSION):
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
    start = 5 * (setup["signal"] + 1)
    fill = None
    for m in range(start, min(start + 5 * ORDER_LIFE, len(tape))):
        op, high, low, _ = tape[m]
        if side * (op - entry) <= 0:
            fill = (m, op)
            break
        touched = (low <= entry) if side == 1 else (high >= entry)
        if touched:
            fill = (m, entry)
            break
    if fill is None:
        return dict(status="expired", valid_from=times[start])
    m, price = fill
    risk = abs(price - stop)
    # fee_breakeven works in trade-oriented space (entry * side), the
    # tape stays raw. Convert back with the same orientation factor.
    be = fee_breakeven(price * side) * side
    runner = variant != VERSION
    trail = variant == "ICT_RUN_EMA"
    exit_m, exit_px, reason = len(tape) - 1, tape[-1][3], "session_close"
    if runner:
        guarded = stop
        ar_level = None
        initial = m // 5
        for k in range(m, len(tape)):
            op, high, low, close = tape[k]
            if (low <= guarded) if side == 1 else (high >= guarded):
                exit_px = min(op, guarded) if side == 1 else max(op, guarded)
                reason = "runner_stop"
                exit_m = k
                break
            bar_i = k // 5
            if k % 5 == 0 and bar_i > initial:
                # Five-minute boundary: evaluate the management gates on
                # closed bars, exactly like the Abu pipeline does.
                if trail and ar_level is None and bar_i >= initial + 2:
                    a = bars[bar_i - 2]
                    b = bars[bar_i - 1]
                    # a and b must close beyond the entry in the trade
                    # direction, b further than a, and both must be
                    # strong signal candles (V15.1 actual_risk).
                    if (
                        side * (b.c - b.o) > 0
                        and side * (b.c - a.c) > 0
                        and side * (a.c - price) > 0
                        and good_signal(a, side)
                        and good_signal(b, side)
                    ):
                        floor = min(
                            bb.h if side == -1 else bb.l
                            for bb in bars[initial:bar_i]
                        )
                        ar_level = floor - CENT if side == 1 else floor + CENT
                if ar_level is not None and side * (ar_level - guarded) > 0:
                    guarded = ar_level
                if guarded < be and side * (close - price) >= risk:
                    # A full initial risk in favour arms the runner: the
                    # stop lifts to the fee-breakeven level (V15.4 fee_be).
                    guarded = be
            if side * (close - price) >= risk and bar_i >= 2 and lost_ema(bars[:bar_i], side, means):
                # Two contrary bodies closing across the live EMA20
                # end the trend leg (lost_ema).
                exit_px = close
                reason = "lost_ema"
                exit_m = k
                break
            if k == len(tape) - 1:
                exit_px, reason = close, "session_close"
    else:
        for k in range(m, len(tape)):
            op, high, low, close = tape[k]
            if (low <= stop) if side == 1 else (high >= stop):
                exit_px = min(op, stop) if side == 1 else max(op, stop)
                reason = "stop"
                exit_m = k
                break
            if target is not None and (
                (high >= target) if side == 1 else (low <= target)
            ):
                exit_px = max(op, target) if side == 1 else min(op, target)
                reason = "target"
                exit_m = k
                break
            if k == len(tape) - 1:
                exit_px, reason = close, "session_close"
    gross = adverse_gross(price, exit_px, side, 0)
    tick = adverse_gross(price, exit_px, side, TICK_SIZE)
    fraction = size(price / SCALE, stop / SCALE)
    return dict(
        status="filled",
        valid_from=times[start],
        signal_bar=times[setup["signal"]],
        entry_time=times[m],
        entry=price / SCALE,
        exit_time=times[exit_m],
        exit=exit_px / SCALE,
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


def run_day(rows, bias, variant=VERSION):
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    means = session_ema(bars)
    orders, seen = {}, set()
    for i in range(13, len(bars)):
        s = i - 1
        if s not in WINDOW:
            continue
        setup = find_setup(bars[:i], bias)
        if setup is None:
            continue
        # One displacement leg yields one setup, even when several sweep
        # bars qualify the same FVG.
        key = setup["displacement"]
        if key in seen:
            continue
        seen.add(key)
        orders[i] = setup
    trades, journal = [], []
    busy_through = -1
    traded_today = False
    for i in sorted(orders):
        if i <= busy_through or traded_today:
            continue
        record = execute(orders[i], tape, times, bars, means, variant)
        journal.append(
            dict(record, signal_bar=times[i - 1], valid_from=times[i])
        )
        if record["status"] != "filled":
            continue
        trades.append(record)
        # One shot per session: the model is a daily decision, not a
        # repeatable intraday pattern.
        traded_today = True
        busy_through = record_exit_bar(record, times)
    return trades, journal


def record_exit_bar(record, times):
    return times.index(record["exit_time"]) // 5


def run_panel(panel, cache, out, variants=VARIANTS):
    frames, calendar, manifest = load_panel(panel, cache)
    # load_panel yields a generator; every variant needs its own pass,
    # so materialise the frames once.
    frames = list(frames)
    all_trades, all_summary = [], []
    for variant in variants:
        trades, days, omitted, journal = [], [], [], []
        for symbol, frame in frames:
            previous = None
            valid = 0
            for day, rows, reason, reset in session_rows(frame, calendar):
                if reset:
                    previous = None
                if reason:
                    previous = None
                    omitted.append([symbol, day, reason])
                    continue
                rows = rows.assign(time=rows.index.strftime("%H:%M"))
                valid += 1
                bias = 0
                if previous is not None:
                    bias = (
                        1
                        if previous.close.iloc[-1] > previous.close.iloc[0]
                        else -1
                        if previous.close.iloc[-1] < previous.close.iloc[0]
                        else 0
                    )
                day_trades, day_journal = run_day(rows, bias, variant)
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
                        low_first=sum(t["net"] for t in day_trades),
                        ambiguous=0,
                    )
                )
                previous = rows
            if not valid or valid < 0.9 * len(calendar):
                raise ValueError(f"{symbol} coverage below 90% on {panel}")
        trades_df = pd.DataFrame(trades)
        daily_df = pd.DataFrame(days)
        summary, curves = summarize(trades_df, daily_df, calendar, (variant,))
        all_trades.append(trades_df)
        all_summary.append(summary)
        if variant == VERSION:
            yearly = (1 + curves[["gross", "net", "one_tick"]]).groupby(
                [curves.version, curves.symbol, curves.date.str[:4].rename("year")]
            ).prod() - 1
            out.mkdir(exist_ok=True, parents=True)
            for name, table in [
                ("trades", trades_df),
                ("daily", daily_df),
                ("orders", pd.DataFrame(journal)),
                ("summary", summary),
                ("curves", curves),
                ("yearly", yearly.reset_index()),
            ]:
                table.to_csv(out / f"{panel}_{name}.csv", index=False)
    (out / f"{panel}_sha256.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True)
    )
    return (
        pd.concat(all_summary, ignore_index=True),
        pd.concat(all_trades, ignore_index=True),
    )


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
    variants = tuple(args.variants.split(","))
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
