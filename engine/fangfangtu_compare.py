"""Compare price action rules on the same two frozen tech panels."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_expand import (
    HISTORY_SHA,
    grid,
    historical,
    portfolio_curve,
    valid_days,
    yahoo,
)
from engine.fangfangtu_patterns import VERSIONS, replay


def evaluate(frames, calendar):
    days = []
    records = []
    omitted = []
    seen = set()
    for symbol, frame in frames:
        if symbol in seen or symbol not in DEFAULT_SYMBOLS:
            raise ValueError("unexpected or duplicate symbol")
        seen.add(symbol)
        count = 0
        for day, rows, reason in valid_days(frame, calendar):
            if reason:
                omitted.append([symbol, day, reason])
                continue
            count += 1
            deals, alternative, ambiguous = replay(
                day, rows.assign(time=rows.index.strftime("%H:%M"))
            )
            for v in VERSIONS:
                trades = deals[v]
                for r in trades:
                    records.append(dict(r, version=v, symbol=symbol, date=day))
                days.append(
                    {
                        "version": v,
                        "symbol": symbol,
                        "date": day,
                        "trades": len(trades),
                        "gross": sum(t["gross"] for t in trades),
                        "net": sum(t["net"] for t in trades),
                        "one_tick": sum(t["net_tick"] for t in trades),
                        "low_first": sum(t["net"] for t in alternative.get(v, trades)),
                        "ambiguous": ambiguous if v in alternative else 0,
                    }
                )
        if count < 0.9 * len(calendar):
            raise ValueError(f"{symbol} coverage below 90%")
    if seen != set(DEFAULT_SYMBOLS):
        raise ValueError("missing symbol")
    return (
        pd.DataFrame(records),
        pd.DataFrame(days),
        pd.DataFrame(omitted, columns=["symbol", "date", "reason"]),
    )


def summarize(trades, daily, calendar):
    stats = []
    curves = []
    for v in VERSIONS:
        for s in (*DEFAULT_SYMBOLS, "portfolio"):
            d = daily[daily.version == v]
            t = trades[trades.version == v]
            weights = len(DEFAULT_SYMBOLS)
            if s != "portfolio":
                d = d[d.symbol == s]
                t = t[t.symbol == s]
                weights = 1
            curve = portfolio_curve(d, calendar, weights)
            curves.append(curve.assign(version=v, symbol=s))
            stats.append(
                {
                    "version": v,
                    "symbol": s,
                    "trades": len(t),
                    "wins": int(t.net.gt(0).sum()),
                    "win_rate": t.net.gt(0).mean(),
                    "mean_trade": t.net.mean(),
                    "mean_size": t.fraction.mean(),
                    "gross": curve.gross_nav.iat[-1] - 1,
                    "net": curve.net_nav.iat[-1] - 1,
                    "drawdown": curve.drawdown.max(),
                    "one_tick": curve.one_tick_nav.iat[-1] - 1,
                    "low_first": curve.low_first_nav.iat[-1] - 1,
                    "active_days": int(curve.active.gt(0).sum()),
                    "trading_days": d.loc[d.trades > 0, "date"].nunique(),
                }
            )
    return pd.DataFrame(stats), pd.concat(curves, ignore_index=True)


def run(panel, cache, out):
    if panel == "history":
        calendar = grid("2022-08-02", "2024-08-19")
        frames = historical(cache)
        manifest = {"history.parquet": HISTORY_SHA}
    else:
        calendar = grid("2026-11-30", "2026-12-17")
        manifest = {}
        frames = [(s, yahoo(cache, s, manifest)) for s in DEFAULT_SYMBOLS]
        pinned = (
            Path(__file__).resolve().parents[1]
            / "docs/fangfangtu-results/recent_sha256.json"
        )
        checks = json.loads(pinned.read_text())
        if any(checks.get(key) != val for key, val in manifest.items()):
            raise ValueError("Yahoo snapshot differs from archived panel")
    trades, daily, omitted = evaluate(frames, calendar)
    summary, curves = summarize(trades, daily, calendar)
    yearly = (1 + curves[["gross", "net", "one_tick"]]).groupby(
        [curves.version, curves.symbol, curves.date.str[:4].rename("year")]
    ).prod() - 1
    out.mkdir(exist_ok=True, parents=True)
    for name, table in [
        ("trades", trades),
        ("daily", daily),
        ("omitted", omitted),
        ("summary", summary),
        ("curves", curves),
        ("yearly", yearly.reset_index()),
    ]:
        table.to_csv(out / f"{panel}_{name}.csv", index=False)
    (out / f"{panel}_sha256.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True)
    )
    print(
        panel,
        summary[summary.symbol == "portfolio"].to_string(
            index=False, float_format=lambda n: f"{n:.3%}"
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--panel", choices=["history", "recent", "both"], default="history"
    )
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path, default=Path("results/fft-versions"))
    args = parser.parse_args()
    args.cache.mkdir(exist_ok=True, parents=True)
    for panel in ("history", "recent") if args.panel == "both" else (args.panel,):
        run(panel, args.cache, args.out)
