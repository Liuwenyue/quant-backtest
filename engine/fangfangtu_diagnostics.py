"""Paired week resampling and trade concentration for the V7–V14 comparisons."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_batch import stage

WEIGHT = len(DEFAULT_SYMBOLS)


def trade_tables(trades, versions, keys):
    return {
        v: trades[trades.version.eq(v)].set_index(keys, verify_integrity=True)
        for v in versions
    }


def concentration(group, symbol, *, include_net=True):
    if not group.net.gt(0).any():
        return {}
    best = group.net.idxmax()
    remaining = group.drop(best).groupby("date").net.sum() / (
        WEIGHT if symbol == "portfolio" else 1
    )
    values = {
        "best_date": group.at[best, "date"],
        "best_symbol": group.at[best, "symbol"],
    }
    if include_net:
        values["best_net"] = group.at[best, "net"]
    values["net_without_best"] = (1 + remaining).prod() - 1
    return values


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
        daily = shared.groupby("date")["net_" + v].sum() / WEIGHT
        nav = np.r_[1.0, (1 + daily).cumprod()]
        result[v + "_shared_net"] = nav[-1] - 1
        result[v + "_shared_dd"] = max(1 - nav / np.maximum.accumulate(nav))
    return result


def commission_sensitivity(trades):
    """Reprice fixed trades, preserving the original sizing and signals."""
    rows = []
    for symbol, group in [*trades.groupby("symbol"), ("portfolio", trades)]:
        for rate in (0, 0.0001, 0.0002, 0.0003):
            net = group.gross - 2 * rate * group.fraction
            daily = net.groupby(group.date).sum() / (
                WEIGHT if symbol == "portfolio" else 1
            )
            rows.append(
                {"symbol": symbol, "per_side": rate, "net": (1 + daily).prod() - 1}
            )
    return pd.DataFrame(rows)


def matched_daily(pool, selected, draws, seed, strata):
    """Draw fixed numbers without replacement within each stratum."""
    rng = np.random.default_rng(seed)
    dates = pd.Index(sorted(pool.date.unique()))
    daily = np.zeros((draws, len(dates)))
    if strata:
        groups = pool.groupby(strata[0] if len(strata) == 1 else list(strata))
        counts = selected.groupby(list(strata)).size()
        batches = ((group, int(counts.get(key, 0))) for key, group in groups)
    else:
        batches = [(pool, len(selected))]
    sampled = 0
    for group, n in batches:
        if not n:
            continue
        if n > len(group):
            raise ValueError("Not enough trades for fixed-count comparison")
        sampled += n
        order = rng.random((draws, len(group))).argsort(axis=1)[:, :n]
        cols = dates.get_indexer(group.date)[order]
        np.add.at(
            daily,
            (np.arange(draws)[:, None], cols),
            group.net.to_numpy()[order] / WEIGHT,
        )
    if sampled != len(selected):
        raise ValueError("Unmatched strata")
    return daily


def matched_draws(pool, selected, draws=10000, seed=7):
    """Diagnostic only. Random subsets of the unfiltered V9.4 list, no replacement."""
    daily = matched_daily(pool, selected, draws, seed, ("symbol",))
    return (1 + daily).prod(axis=1) - 1


def matched_second_entries(
    trades, *, strata=("symbol", "pattern"), draws=10000, seed=7
):
    """Measure the effect of thinning the same realized V14_both trades."""
    keys = ["date", "symbol", "valid_from", "side", "pattern"]
    tables = trade_tables(trades, ("V14_both", "V14"), keys)
    pool, selected = tables["V14_both"], tables["V14"]
    result = {
        "pool": len(pool),
        "selected": len(selected),
        "strata": "+".join(strata) or "count",
        "draws": draws,
        "seed": seed,
    }
    if selected.empty:
        return dict(result, draws=0)
    if not selected.index.isin(pool.index).all():
        raise ValueError("V14 fills are not a subset of V14_both")
    fields = ["entry_time", "entry", "fraction", "exit_time", "exit", "reason", "net"]
    pd.testing.assert_frame_equal(
        pool.loc[selected.index, fields], selected[fields], check_exact=True
    )
    pool, selected = pool.reset_index(), selected.reset_index()
    actual = (
        selected.groupby("date")
        .net.sum()
        .reindex(sorted(pool.date.unique()), fill_value=0)
        / WEIGHT
    )
    daily = matched_daily(pool, selected, draws, seed, strata)
    paths = np.vstack([actual.to_numpy(), daily])
    nav = np.column_stack([np.ones(draws + 1), np.cumprod(1 + paths, axis=1)])
    dd = (1 - nav / np.maximum.accumulate(nav, axis=1)).max(axis=1)
    net = nav[:, -1] - 1
    for metric, values in (("net", net), ("dd", dd)):
        result[metric] = values[0]
        for q, value in zip(
            ("p025", "median", "p975"),
            np.quantile(values[1:], [0.025, 0.5, 0.975]),
            strict=True,
        ):
            result[f"{metric}_{q}"] = value
    result["net_at_least_actual"] = np.mean(net[1:] >= net[0] - 1e-12)
    result["dd_at_most_actual"] = np.mean(dd[1:] <= dd[0] + 1e-12)
    return result


def dynamic_diagnostics(t, curves, keys, panel, out):
    def subset(version):
        return (
            t[t.version == version].set_index(keys, verify_integrity=True).sort_index()
        )

    base = subset("V8")
    v = subset("V9.5")
    cost = subset("V8_cost")
    pool = subset("V9.4")
    for other in (base, cost, pool):
        both = other.index.intersection(v.index)
        fields = ["entry_time", "entry", "fraction"]
        pd.testing.assert_frame_equal(
            v.loc[both, fields], other.loc[both, fields], check_exact=True
        )
    pairs = pd.concat(
        {
            version: subset(version)[
                [
                    "entry_time",
                    "entry",
                    "fraction",
                    "exit_time",
                    "exit",
                    "reason",
                    "net",
                ]
            ]
            for version in ("V8", "V8_cost", "V9.4", "V9.5")
        },
        axis=1,
    )
    pairs.columns = ["_".join(key) for key in pairs.columns]
    pairs["exit_delta"] = pairs["V9.5_net"] - pairs["V8_cost_net"]
    pairs.to_csv(out / f"{panel}_paired_trades.csv")
    result = []
    for symbol in [*sorted(t.symbol.unique()), "portfolio"]:
        group = v.reset_index()
        if symbol != "portfolio":
            group = group[group.symbol == symbol]
        weight = WEIGHT if symbol == "portfolio" else 1
        row = {"symbol": symbol, "trades": len(group)}
        if group.net.gt(0).any():
            best = group.net.idxmax()
            daily = group.drop(best).groupby("date").net.sum() / weight
            row.update(
                best_date=group.at[best, "date"],
                best_symbol=group.at[best, "symbol"],
                best_net=group.at[best, "net"],
                net_without_best=(1 + daily).prod() - 1,
            )
        result.append(row)
    if panel == "history":
        row = result[-1]
        for ref, label in [("V8", "all"), ("V8_cost", "exits"), ("V9.4", "filter")]:
            weeks, (lo, hi) = paired_weeks(curves, versions=(ref, "V9.5"))
            row["weeks"] = weeks
            row[label + "_low"] = lo
            row[label + "_high"] = hi
        if not v.index.isin(pool.index).all():
            raise ValueError("Cannot match the unfiltered opportunity set")
        pd.testing.assert_series_equal(
            pool.loc[v.index, "net"], v.net, check_exact=True
        )
        draws = matched_draws(pool.reset_index(), v.reset_index())
        actual = (1 + v.groupby(level="date").net.sum() / WEIGHT).prod() - 1
        row.update(
            random_p025=np.quantile(draws, 0.025),
            random_median=np.median(draws),
            random_p975=np.quantile(draws, 0.975),
            random_as_good=np.mean(draws >= actual - 1e-12),
        )
    pd.DataFrame(result).to_csv(out / f"{panel}_diagnostics.csv", index=False)
    commission_sensitivity(v.reset_index()).to_csv(
        out / f"{panel}_fees.csv", index=False
    )
    print(panel, result)


def multi_diagnostics(t, curves, decisions, keys, panel, out):
    versions = ["V9.5", "V10.1", "V10.2", "V10.3", "V10.4", "V10.5"]
    focus = t[t.version == "V10.5"]
    fields = ["entry_time", "entry", "fraction", "exit_time", "exit", "reason", "net"]
    tables = {v: f[fields] for v, f in trade_tables(t, versions, keys).items()}
    paired = pd.concat(tables, axis=1).sort_index()
    paired.columns = ["_".join(c) for c in paired.columns]
    for v in versions[:-1]:
        common = tables[v].index.intersection(tables["V10.5"].index)
        pd.testing.assert_frame_equal(
            tables[v].loc[common, fields[:3]],
            tables["V10.5"].loc[common, fields[:3]],
            check_exact=True,
        )
    paired["style_delta"] = paired["V10.5_net"] - paired["V10.4_net"]
    paired.to_csv(out / f"{panel}_paired_trades.csv")
    rows = []
    for symbol in [*sorted(curves.symbol.unique())]:
        group = focus if symbol == "portfolio" else focus[focus.symbol == symbol]
        row = {
            "symbol": symbol,
            "trades": len(group),
            "scalp": int(group["style"].eq("scalp").sum()),
            "swing": int(group["style"].eq("swing").sum()),
        }
        row.update(concentration(group, symbol, include_net=True))
        if symbol == "portfolio" and panel in ("history", "bridge"):
            for version, key in [("V9.5", "overall"), ("V10.4", "style")]:
                weeks, (low, high) = paired_weeks(curves, versions=(version, "V10.5"))
                row.update(weeks=weeks)
                row[key + "_low"], row[key + "_high"] = low, high
        rows.append(row)
    pd.DataFrame(rows).to_csv(out / f"{panel}_diagnostics.csv", index=False)
    commission_sensitivity(focus).to_csv(out / f"{panel}_fees.csv", index=False)
    stages = []
    eligible = decisions.cost_ok.eq(True)
    for version, gate in zip(
        versions,
        [None, "opening_ok", "higher_ok", "always_ok", "climax_ok", "style_cost_ok"],
        strict=True,
    ):
        before = int(eligible.sum())
        if gate:
            eligible &= decisions[gate].eq(True)
        status = decisions[version + "_status"]
        stages.append(
            {
                "version": version,
                "screened_out": before - int(eligible.sum()),
                "passed": int(eligible.sum()),
                "orders": int(status.notna().sum()),
                "trades": int((status == "filled").sum()),
            }
        )
    pd.DataFrame(stages).to_csv(out / f"{panel}_gates.csv", index=False)
    print(panel, rows[-1])


def quality_diagnostics(t, curves, decisions, keys, panel, out):
    """Separate gate rejections from position overlap and runner repricing."""
    versions = ["V10.4", *(f"V11.{i}" for i in range(1, 7))]
    gates = ["legs_ok", "edge_ok", "ema_ok", "pattern_ok", "trap_ok"]
    fields = ["entry_time", "entry", "fraction", "exit_time", "exit", "reason", "net"]
    tables = {v: f[fields] for v, f in trade_tables(t, versions, keys).items()}
    baseline = tables[versions[0]]
    paired = pd.concat(
        {v: df[["net"]] for v, df in tables.items()}, axis=1
    ).sort_index()
    paired.columns = versions
    paired = paired.join(decisions.set_index(keys, verify_integrity=True)[gates])
    paired["first_rejection"] = ""
    eligible = decisions["legs_ok"].notna()
    stages = []
    for v, gate in zip(versions, [None, *gates, None], strict=True):
        group = tables[v]
        common = baseline.index.intersection(group.index)
        cols = fields[:3] if v == "V11.6" else fields
        if len(common):
            pd.testing.assert_frame_equal(
                baseline.loc[common, cols], group.loc[common, cols], check_exact=True
            )
        before = int(eligible.sum())
        if gate:
            eligible &= decisions[gate].eq(True)
            paired.loc[
                paired.first_rejection.eq("") & paired[gate].eq(False),
                "first_rejection",
            ] = gate
        removed = (
            paired.loc[paired.first_rejection.eq(gate), "V10.4"]
            if gate
            else baseline.net.iloc[:0]
        )
        status = decisions[v + "_status"]
        stages.append(
            {
                "version": v,
                "gate": gate,
                "screened_out": before - int(eligible.sum()),
                "passed": int(eligible.sum()),
                "orders": int(status.notna().sum()),
                "trades": len(group),
                "blocked_winners": int(removed.gt(0).sum()),
                "blocked_losers": int(removed.lt(0).sum()),
                "new_vs_base": len(group) - len(common),
            }
        )
    paired["runner_delta"] = paired["V11.6"] - paired["V11.5"]
    paired.to_csv(out / f"{panel}_paired_trades.csv")
    pd.DataFrame(stages).to_csv(out / f"{panel}_gates.csv", index=False)
    rows = []
    for v in ("V10.4", "V11.6"):
        focus = t[t.version == v]
        for symbol in sorted(curves.symbol.unique()):
            group = focus if symbol == "portfolio" else focus[focus.symbol == symbol]
            row = {
                "version": v,
                "symbol": symbol,
                "trades": len(group),
                "best_date": None,
                "best_symbol": None,
                "best_net": None,
                "net_without_best": None,
            }
            row.update(concentration(group, symbol, include_net=True))
            if (
                v == "V11.6"
                and symbol == "portfolio"
                and panel in ("history", "bridge")
            ):
                weeks, (low, high) = paired_weeks(curves, versions=("V10.4", v))
                row.update(weeks=weeks, delta_low=low, delta_high=high)
            rows.append(row)
    pd.DataFrame(rows).to_csv(out / f"{panel}_diagnostics.csv", index=False)
    commission_sensitivity(t[t.version == "V11.6"]).to_csv(
        out / f"{panel}_fees.csv", index=False
    )
    print(panel, rows[-1])


def adaptive_diagnostics(t, curves, paths, keys, panel, out):
    """Pair entries by order window. Excursions are audit outputs only."""
    base = "V11_only4"
    versions = [base, "V12.1", "V12.2", "V12.3", "V12_1R", "V12_1R_cross"]
    tables = trade_tables(t, versions, keys)
    paired = pd.concat(
        {v: frame.net for v, frame in tables.items()}, axis=1
    ).sort_index()
    entry_fields = ["entry_time", "entry", "fraction", "initial_stop"]
    for frame in tables.values():
        common = tables[base].index.intersection(frame.index)
        if len(common):
            pd.testing.assert_frame_equal(
                tables[base].loc[common, entry_fields],
                frame.loc[common, entry_fields],
                check_exact=True,
            )
    for v in ("V12.3", "V12_1R", "V12_1R_cross"):
        paired[v + "_exit"] = tables[v].reason
    paired["exit_delta"] = paired["V12.3"] - paired["V12.2"]
    paired["target_delta"] = paired["V12_1R"] - paired["V12.3"]
    paired["queue_delta"] = paired["V12_1R_cross"] - paired["V12_1R"]
    paired.to_csv(out / f"{panel}_paired_trades.csv")
    rows = []
    for v in versions:
        subset = paths[paths.version.eq(v)]
        cols = [
            "entry_time",
            "entry",
            "initial_stop",
            "exit_time",
            "exit",
            "reason",
            "net",
            "setup_context",
        ]
        pd.testing.assert_frame_equal(
            subset.set_index(keys, verify_integrity=True)[cols].sort_index(),
            tables[v][cols].sort_index(),
            check_dtype=False,
            check_index_type=False,
            check_exact=True,
        )
        for symbol in sorted(curves.symbol.unique()):
            group = (
                subset if symbol == "portfolio" else subset[subset.symbol.eq(symbol)]
            )
            row = {
                "version": v,
                "symbol": symbol,
                "trades": len(group),
                "wins": int(group.net.gt(0).sum()),
                "reached_r": int(group.mfe_r.ge(1).sum()),
                "lost_after_r": int((group.mfe_r.ge(1) & group.net.lt(0)).sum()),
                "median_mfe_r": group.mfe_r.median() if len(group) else None,
                "median_mae_r": group.mae_r.median() if len(group) else None,
                "mean_net_r": group.net_r.mean() if len(group) else None,
                "best_date": None,
                "best_symbol": None,
                "net_without_best": None,
            }
            row.update(concentration(group, symbol, include_net=False))
            if (
                v == "V12.3"
                and symbol == "portfolio"
                and panel in ("history", "bridge")
            ):
                weeks, (low, high) = paired_weeks(curves, versions=(base, v))
                row.update(weeks=weeks, delta_low=low, delta_high=high)
            rows.append(row)
    pd.DataFrame(rows).to_csv(out / f"{panel}_diagnostics.csv", index=False)
    print(panel, "audited entries", len(paired))


def course_diagnostics(trades, curves, decisions, panel, out, version="V13"):
    main = trades[trades.version == version]
    weeks, (low, high) = paired_weeks(curves, versions=("V12.3", version))
    result = dict(
        panel=panel,
        trades=len(main),
        weeks=weeks,
        paired_low=low,
        paired_high=high,
        **concentration(main, "portfolio"),
    )
    if version == "V15":
        _, (v14_low, v14_high) = paired_weeks(curves, versions=("V14", "V15"))
        _, (bias_low, bias_high) = paired_weeks(
            curves, versions=("V14_bias", "V15_bias")
        )
        result.update(
            vs_v14_low=v14_low,
            vs_v14_high=v14_high,
            bias_low=bias_low,
            bias_high=bias_high,
        )
    pd.DataFrame([result]).to_csv(out / f"{panel}_diagnostics.csv", index=False)
    if version in ("V14", "V15"):
        decisions = decisions[decisions.pattern.isin(("strict_second", "pullback_2"))]
    counts = decisions.groupby("pattern").agg(
        candidates=("decision", "size"),
        eligible=("decision", lambda s: s.eq("eligible").sum()),
        submitted=(version + "_status", "count"),
        filled=(version + "_status", lambda s: s.eq("filled").sum()),
    )
    counts.to_csv(out / f"{panel}_patterns.csv")
    return result


def diagnostics(panel, out):
    with stage(out, panel, "diagnostics") as (folder, batch):
        return _diagnose(panel, out, folder, batch["versions"])


def _diagnose(panel, source, out, versions):
    def read(name):
        return pd.read_csv(source / f"{panel}_{name}.csv")

    t = read("trades")
    keys = ["date", "symbol", "side", "valid_from"]
    if "V15" in versions:
        return course_diagnostics(
            t, read("curves"), read("decisions"), panel, out, "V15"
        )
    if "V14" in versions:
        return course_diagnostics(
            t, read("curves"), read("decisions"), panel, out, "V14"
        )
    if "V13" in versions:
        return course_diagnostics(t, read("curves"), read("decisions"), panel, out)
    if "V12.3" in versions:
        return adaptive_diagnostics(
            t, read("curves"), read("excursions"), keys, panel, out
        )
    if "V11.6" in versions:
        return quality_diagnostics(
            t, read("curves"), read("decisions"), keys, panel, out
        )
    if "V10.5" in versions:
        return multi_diagnostics(t, read("curves"), read("decisions"), keys, panel, out)
    if "V9.5" in versions:
        return dynamic_diagnostics(t, read("curves"), keys, panel, out)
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
        daily = v.drop(best).groupby("date").net.sum() / WEIGHT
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
        "--panel",
        choices=[
            "history",
            "recent",
            "both",
            "validation",
            "extra",
            "bridge",
            "november",
            "early_nov",
            "july",
        ],
        default="history",
    )
    args = parser.parse_args()
    for panel in ("history", "recent") if args.panel == "both" else (args.panel,):
        diagnostics(panel, args.out)
