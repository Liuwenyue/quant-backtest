"""Paired week resampling and trade concentration for the V7 and V8 comparisons."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd


def paired_weeks(curves, draws=10000, seed=7, versions=("V6_good", "V7")):
    daily = curves[curves.symbol == "portfolio"].pivot(
        index="date", columns="version", values="net"
    )[list(versions)]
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


def compare_exits(t, keys, panel, out):
    old = t[t.version == "V7"]
    new = t[t.version == "V8"]
    fields = [*keys, "entry_time", "entry", "fraction", "net", "exit_time", "reason"]
    pairs = old[fields].merge(
        new[[*fields, "exit_model"]],
        on=keys,
        how="outer",
        suffixes=("_v7", "_v8"),
        indicator="match",
        validate="one_to_one",
    )
    common = pairs["match"] == "both"
    for field in ("entry_time", "entry", "fraction"):
        if not (
            pairs.loc[common, field + "_v7"] == pairs.loc[common, field + "_v8"]
        ).all():
            raise ValueError(f"Different {field} for matched entries")
    pairs["delta"] = pairs.net_v8 - pairs.net_v7
    pairs.to_csv(out / f"{panel}_paired_trades.csv", index=False)
    shared = pairs[common]
    shared.groupby("exit_model").agg(
        trades=("delta", "size"),
        mean_v7=("net_v7", "mean"),
        mean_v8=("net_v8", "mean"),
        mean_delta=("delta", "mean"),
    ).to_csv(out / f"{panel}_paired_models.csv")
    result = {
        "shared": len(shared),
        "v7_only": len(old) - len(shared),
        "v8_only": len(new) - len(shared),
    }
    for v in ("v7", "v8"):
        daily = shared.groupby("date")["net_" + v].sum() / 3
        nav = np.r_[1.0, (1 + daily).cumprod()]
        result[v + "_shared_net"] = nav[-1] - 1
        result[v + "_shared_dd"] = max(1 - nav / np.maximum.accumulate(nav))
    return result


def commission_sensitivity(trades):
    """Reprice fixed V8 trades, preserving the original sizing and signals."""
    rows = []
    for symbol, group in [*trades.groupby("symbol"), ("portfolio", trades)]:
        for rate in (0, 0.0001, 0.0002, 0.0003):
            net = group.gross - 2 * rate * group.fraction
            daily = net.groupby(group.date).sum() / (3 if symbol == "portfolio" else 1)
            rows.append(
                {"symbol": symbol, "per_side": rate, "net": (1 + daily).prod() - 1}
            )
    return pd.DataFrame(rows)


def diagnostics(panel, out):
    def read(name):
        return pd.read_csv(out / f"{panel}_{name}.csv")

    t = read("trades")
    keys = ["date", "symbol", "side", "valid_from"]
    exits = "V8" in set(t.version)
    versions = ("V7", "V8") if exits else ("V6_good", "V7")
    v = t[t.version == versions[1]]
    result = {"trades": len(v)}
    if exits:
        result.update(compare_exits(t, keys, panel, out))
        commission_sensitivity(v).to_csv(out / f"{panel}_fees.csv", index=False)
    else:
        baseline = t[t.version == "V6_good"].merge(
            read("decisions"), on=keys, validate="one_to_one"
        )
        rejected = baseline.groupby("decision").net.agg(["size", "mean", "sum", "max"])
        rejected.to_csv(out / f"{panel}_baseline_by_decision.csv")
        result["shared"] = len(v.merge(baseline[keys], on=keys, validate="one_to_one"))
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
        weeks, (low, high) = paired_weeks(read("curves"), versions=versions)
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
