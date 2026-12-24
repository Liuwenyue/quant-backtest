"""Standalone replay of frozen V15 on the history research subpanel.

Note: the history panel (2022-08-02 to 2024-08-19, 515 sessions) is the
largest segment *within* the seven research panels (60% of the 852 days,
14 of the 34 V15 trades), NOT a disjoint out-of-sample panel outside the
V1-V15 development loop. This script replays the frozen V15 engine on
history alone to verify archive alignment and inspect that two-year
subperiod directly. True post-freeze out-of-sample tracking lives in
``paper/fangfangtu_forward.py`` (dates after 2026-12-17).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_compare import evaluate, summarize
from engine.fangfangtu_expand import NY, PRICE, grid, historical, restore_snapshot
from engine.fangfangtu_registry import SUITES

CACHE = Path("results/fft-cache")
OUT = Path("results/fft-oos")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)

    # Load the frozen history panel exactly as engine.fangfangtu_compare does.
    frames = []
    for symbol, frame in historical(CACHE):
        frames.append((symbol, frame.sort_index()))

    calendar = grid("2022-08-02", "2024-08-19")
    print(f"panel: {calendar and min(calendar)} .. {calendar and max(calendar)}")
    print(f"sessions: {len(calendar)}")
    for symbol, frame in frames:
        covered = frame.index.isin(
            pd.DatetimeIndex([stamp for idx in calendar.values() for stamp in idx])
        ).sum()
        print(f"  {symbol}: {covered} minutes on panel dates")

    versions = SUITES["v15"]
    trades, daily, omitted = evaluate(
        frames,
        calendar,
        journal=[],
        decisions=[],
        low_trades=[],
        course=True,
        second=True,
        manage_exits=True,
    )
    print(f"trades: {len(trades)}  omitted sessions: {len(omitted)}")

    summary, curves = summarize(trades, daily, calendar, versions)
    summary.to_csv(OUT / "oos_summary.csv", index=False)
    curves.to_csv(OUT / "oos_curves.csv", index=False)
    trades.to_csv(OUT / "oos_trades.csv", index=False)
    daily.to_csv(OUT / "oos_daily.csv", index=False)
    if len(omitted):
        omitted.to_csv(OUT / "oos_omitted.csv", index=False)

    port = summary[summary.symbol == "portfolio"].set_index("version")
    print("\n=== portfolio (frozen V15 engine, history panel) ===")
    for v in ("V14", "V15", "V15_cross", "V15_bias"):
        if v in port.index:
            r = port.loc[v]
            print(
                f"{v:10s} trades={int(r['trades']):3d} wins={int(r['wins']):2d} "
                f"gross={float(r['gross'])*100:+.3f}% net={float(r['net'])*100:+.3f}% "
                f"dd={float(r['drawdown'])*100:.3f}% 1tick={float(r['one_tick'])*100:+.3f}%"
            )
    print("\n=== per-symbol V15 ===")
    for s in DEFAULT_SYMBOLS:
        sub = summary[(summary.version == "V15") & (summary.symbol == s)]
        if len(sub):
            r = sub.iloc[0]
            print(
                f"{s:6s} trades={int(r['trades']):3d} wins={int(r['wins']):2d} "
                f"net={float(r['net'])*100:+.3f}% dd={float(r['drawdown'])*100:.3f}%"
            )
    print(f"\nwrote {OUT}/oos_*.csv")


if __name__ == "__main__":
    main()
