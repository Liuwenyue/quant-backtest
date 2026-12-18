"""Cross-check timed order exports against raw minutes, without calling the matcher."""

from __future__ import annotations

import argparse
from math import ceil, isclose
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu_compare import load_panel
from engine.fangfangtu_expand import PRICE, valid_days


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
    if r.version.startswith("V6") or r.version == "V4":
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
    if r.version.startswith("V6"):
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


def audit(panel, cache, out):
    frames, calendar, _ = load_panel(panel, cache)
    orders = pd.read_csv(out / f"{panel}_orders.csv")
    trades = pd.read_csv(out / f"{panel}_trades.csv")
    stats = pd.read_csv(out / f"{panel}_summary.csv")
    grouped = orders.groupby(["symbol", "date"]).indices
    timed = trades[~trades.version.isin(["V1", "V2"])]
    exits = timed.groupby(["symbol", "date"]).indices
    checked = 0
    closed = 0
    for symbol, frame in frames:
        for day, rows, reason in valid_days(frame, calendar):
            if reason or (symbol, day) not in grouped:
                continue
            tape = np.rint(rows[PRICE].to_numpy() * 10000).astype("int64")
            clock = {t: i for i, t in enumerate(rows.index.strftime("%H:%M"))}
            for r in orders.iloc[grouped[symbol, day]].itertuples():
                verify_order(r, tape, clock)
                checked += 1
            for r in timed.iloc[exits.get((symbol, day), [])].itertuples():
                verify_exit(r, tape, clock)
                closed += 1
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
    pd.testing.assert_frame_equal(
        filled[keys].reset_index(drop=True), timed[keys].reset_index(drop=True)
    )
    sides = np.where(trades.side == "long", 1, -1)
    net = ((trades.exit / trades.entry - 1) * sides - 0.0006) * trades.fraction
    np.testing.assert_allclose(net, trades.net, rtol=0, atol=1e-12)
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
        "--panel", choices=["history", "recent", "both"], default="history"
    )
    args = parser.parse_args()
    for panel in ("history", "recent") if args.panel == "both" else (args.panel,):
        audit(panel, args.cache, args.out)
