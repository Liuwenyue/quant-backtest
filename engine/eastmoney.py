"""Replay a local Eastmoney snapshot or inspect a coarser series."""

from __future__ import annotations

import argparse
import json

from engine.backtest import run
from engine.constants import COST_GRID
from engine.costs import commission_grid
from engine.data import EASTMONEY_ROOT, INTERVALS, load_eastmoney


def report(bars) -> dict:
    first = bars.iloc[0]
    result = {
        "feed": first.feed,
        "symbol": first.symbol,
        "interval": first.interval,
        "sha256": first.snapshot_sha256,
        "last_close_utc": first.snapshot_timestamp,
        "start": first.date,
        "end": bars.date.iloc[-1],
        "sessions": bars.date.nunique(),
        "bars": len(bars),
    }
    if first.interval in ("60m", "1d"):
        result["mode"] = "inspect"
        return result

    trades = run(bars)
    result["mode"] = "intraday"
    result["trades"] = len(trades)
    for fill in ("stop", "close"):
        gross = trades[f"gross_{fill}"].tolist() if len(trades) else []
        result[f"{fill}_net_sum_pct_by_one_way_rate"] = {
            f"{rate:.2%}": round(total * 100, 4)
            for rate, total in commission_grid(gross, COST_GRID).items()
        }
    return result


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("--interval", choices=INTERVALS, default="1m")
    parser.add_argument("--root", default=EASTMONEY_ROOT)
    parser.add_argument("--start", help="first session, YYYY-MM-DD inclusive")
    parser.add_argument("--end", help="last session, YYYY-MM-DD inclusive")
    args = parser.parse_args(argv)
    try:
        result = report(load_eastmoney(**vars(args)))
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
