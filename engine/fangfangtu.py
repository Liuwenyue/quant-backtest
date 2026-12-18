"""Louie's ten-bar stop-and-reverse illustration, replayed on minute OHLC."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from engine.calendar import session_close_hhmm
from engine.clean import flag_revert_spikes
from engine.constants import COST_PER_SIDE, TICK_SIZE, TRAIN_SESSIONS
from engine.costs import net_of_commission
from engine.data import BARS_V3, load_bars
from engine.snapshot import assert_snapshot_identity
from engine.stress import adverse_gross

DEFAULT_SYMBOLS = ("NVDA", "AAPL", "GOOGL")
# Keep archived data accessible to the original snapshot regression tests.
SOURCES = {"NVDA": BARS_V3, "AAOI": "AAOI_1m_bars.csv"}
BUNDLED_SYMBOLS = tuple(s for s in DEFAULT_SYMBOLS if s in SOURCES)
WINDOW = 10 * 5
FIELDS = [
    "date",
    "side",
    "entry_time",
    "entry",
    "entry_stop",
    "exit_time",
    "exit",
    "reason",
    "gross",
    "net",
    "net_tick",
]


def regular_minutes(frame):
    """Require a complete opening-to-close grid per observed day. Exclude closing prints."""
    if frame.empty:
        raise ValueError("empty snapshot")
    assert_snapshot_identity(frame)
    ts = pd.to_datetime(frame.ts, utc=True).dt.tz_convert("America/New_York")
    if not ts.is_monotonic_increasing or ts.duplicated().any():
        raise ValueError("duplicate or unsorted timestamps")
    if not ((ts.dt.strftime("%Y-%m-%d") == frame.date) & (ts.dt.strftime("%H:%M") == frame.time)).all():
        raise ValueError("date/time mismatch with New York timestamps")
    for date, rows in frame.assign(local=ts).groupby("date", sort=False):
        end = session_close_hhmm(date)
        if end is None:
            raise ValueError(f"closed session {date}")
        expected = pd.date_range(f"{date} 09:30", f"{date} {end}", tz=ts.dt.tz, freq="min", inclusive="left")
        rows = rows.loc[(rows.time >= "09:30") & (rows.time < end)]
        if not expected.equals(pd.DatetimeIndex(rows.local)):
            raise ValueError(f"incomplete minute grid on {date}")
        prices = rows[["open", "high", "low", "close"]].to_numpy(dtype=float)
        op, high, low, close = prices.T
        if not (
            np.isfinite(prices).all()
            and (low > 0).all()
            and (low <= np.minimum(op, close)).all()
            and (high >= np.maximum(op, close)).all()
        ):
            raise ValueError(f"invalid OHLC on {date}")
        yield date, rows.reset_index(drop=True)


def triggers(rows):
    """Freeze levels at each 5m boundary using only its preceding 50 minutes."""
    # Remove Yahoo binary float noise before comparing integer ten-thousandths.
    high, low = (np.rint(rows[k].to_numpy(dtype=float) * 10000).astype("int64") for k in ("high", "low"))
    tick = round(TICK_SIZE * 10000)
    for i in range(WINDOW, len(rows), 5):
        upper = (high[i - WINDOW : i].max() // tick + 1) * tick
        lower = ((low[i - WINDOW : i].min() - 1) // tick) * tick
        for m in range(i, min(len(rows), i + 5)):
            yield m, upper, lower, high[m] >= upper, low[m] <= lower


def replay_day(day, rows, *, high_first=True):
    """A reversal closes the old trade and starts the opposite trade at the same fill."""
    trades = []
    side = ambiguous = 0
    entry = entry_stop = entry_time = None

    def close_trade(time, price, reason):
        gross = adverse_gross(entry, price, side, 0.0)
        stressed = adverse_gross(entry, price, side, TICK_SIZE)
        trades.append(
            (
                day,
                "long" if side == 1 else "short",
                entry_time,
                entry,
                entry_stop,
                time,
                price,
                reason,
                gross,
                net_of_commission(gross),
                net_of_commission(stressed),
            )
        )

    for m, upper, lower, up, down in triggers(rows):
        if not (up or down):
            continue
        op = round(rows.open.iat[m] * 10000)
        if up and down:
            # The open resolves a gap. Otherwise report both possible first touches.
            ambiguous += int(lower < op < upper)
            first_up = op >= upper or (op > lower and high_first)
            hits = (1, -1) if first_up else (-1, 1)
        else:
            hits = (1,) if up else (-1,)
        for direction in hits:
            if side == direction:
                continue
            stop = upper if direction == 1 else lower
            fill = (max(op, stop) if direction == 1 else min(op, stop)) / 10000
            time = rows.time.iat[m]
            if side:
                close_trade(time, fill, "reverse")
            side, entry_time, entry, entry_stop = direction, time, fill, stop / 10000
    if side:
        close_trade(rows.time.iat[-1], float(rows.close.iat[-1]), "session_close")
    return trades, ambiguous


def run(frame, *, high_first=True):
    records, sessions = [], []
    for day, rows in regular_minutes(frame):
        deals, ambiguous = replay_day(day, rows, high_first=high_first)
        records.extend(deals)
        # This check uses the following open. Only attach the diagnostic after replay.
        sessions.append(
            {
                "date": day,
                "trades": len(deals),
                "ambiguous": ambiguous,
                "spike": bool(flag_revert_spikes(rows).any()),
                "net": sum(r[FIELDS.index("net")] for r in deals),
            }
        )
    return pd.DataFrame(records, columns=FIELDS), pd.DataFrame(sessions)


def metrics(trades):
    """Simple returns in decimal units. Drawdown measured at closed trades only."""
    net = trades.net.to_numpy(float)
    cumulative = np.r_[0.0, net.cumsum()]
    return {
        "trades": len(net),
        "wins": int((net > 0).sum()),
        "win_rate": float((net > 0).mean()) if net.size else None,
        "gross": trades.gross.sum(),
        "net": net.sum(),
        "mean": net.mean() if net.size else None,
        "drawdown": (np.maximum.accumulate(cumulative) - cumulative).max(),
        "one_tick": trades.net_tick.sum(),
        "without_best": net.sum() - net.max() if net.size else None,
        "tick_without_best": trades.net_tick.sum() - trades.net_tick.max() if net.size else None,
    }


def report(symbol, directory):
    frame = load_bars(SOURCES[symbol])
    trades, days = run(frame)
    parts = {"all": trades, "long": trades[trades.side == "long"], "short": trades[trades.side == "short"]}
    if len(days) > TRAIN_SESSIONS:
        early = trades.date.isin(days.date.iloc[:TRAIN_SESSIONS])
        parts.update(first_10=trades[early], later=trades[~early])
    if days.spike.any():
        parts["exclude_spike_days"] = trades[~trades.date.isin(days.loc[days.spike, "date"])]
    if days.ambiguous.sum():
        parts["low_first"] = run(frame, high_first=False)[0]
    summary = pd.DataFrame.from_dict({k: metrics(v) for k, v in parts.items()}, orient="index")
    summary[["trades", "wins"]] = summary[["trades", "wins"]].astype(int)
    print(
        symbol,
        days.date.iloc[0],
        days.date.iloc[-1],
        "sessions",
        len(days),
        "ambiguous minutes",
        days.ambiguous.sum(),
        "cost per side",
        COST_PER_SIDE,
    )
    print("snapshot", frame.snapshot_sha256.iat[0])
    print(summary.to_string(float_format=lambda x: f"{x:.4%}"))
    if directory:
        directory.mkdir(parents=True, exist_ok=True)
        for label, table in [("trades", trades), ("days", days), ("summary", summary)]:
            table.to_csv(directory / f"{symbol}_{label}.csv", index=label == "summary", index_label="sample")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="write summary, daily and trade CSVs (returns in decimals)")
    args = parser.parse_args()
    for ticker in BUNDLED_SYMBOLS:
        report(ticker, args.out)
