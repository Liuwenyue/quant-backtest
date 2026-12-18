"""Paired week resampling and trade concentration for the V7 comparison."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd


def paired_weeks(curves, draws=10000, seed=7):
    daily = curves[curves.symbol == "portfolio"].pivot(
        index="date", columns="version", values="net"
    )[["V6_good", "V7"]]
    if daily.isna().any().any():
        raise ValueError("Unpaired dates")
    weekly = (
        np.log1p(daily)
        .groupby(pd.to_datetime(daily.index).to_period("W-FRI"))
        .sum()
        .to_numpy()
    )
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(weekly), size=(draws, len(weekly)))
    paths = np.expm1(weekly[idx].sum(axis=1))
    return len(weekly), np.quantile(paths[:, 1] - paths[:, 0], [0.025, 0.975])


def diagnostics(panel, out):
    def read(name):
        return pd.read_csv(out / f"{panel}_{name}.csv")

    t = read("trades")
    signals = read("decisions")
    keys = ["date", "symbol", "side", "valid_from"]
    v = t[t.version == "V7"]
    baseline = t[t.version == "V6_good"].merge(signals, on=keys, validate="one_to_one")
    rejected = baseline.groupby("decision").net.agg(["size", "mean", "sum", "max"])
    rejected.to_csv(out / f"{panel}_baseline_by_decision.csv")
    result = {
        "trades": len(v),
        "shared": len(v.merge(baseline[keys], on=keys, validate="one_to_one")),
    }
    if len(v):
        best = v.net.idxmax()
        daily = v.drop(best).groupby("date").net.sum() / 3
        result.update(
            best_date=v.at[best, "date"],
            best_symbol=v.at[best, "symbol"],
            best_net=v.at[best, "net"],
            net_without_best=(1 + daily).prod() - 1,
        )
    if panel == "history":
        weeks, (low, high) = paired_weeks(read("curves"))
        result.update(weeks=weeks, paired_low=low, paired_high=high)
    pd.DataFrame([result]).to_csv(out / f"{panel}_diagnostics.csv", index=False)
    print(panel, result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("results/fft-context"))
    parser.add_argument(
        "--panel", choices=["history", "recent", "both"], default="history"
    )
    args = parser.parse_args()
    for panel in ("history", "recent") if args.panel == "both" else (args.panel,):
        diagnostics(panel, args.out)
