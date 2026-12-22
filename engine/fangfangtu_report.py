"""Combine seven audited panels. Keep the sparse V14 diagnostic separate."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_batch import digest, source
from engine.fangfangtu_compare import summarize
from engine.fangfangtu_diagnostics import (
    commission_sensitivity,
    concentration,
    matched_second_entries,
    paired_weeks,
)
from engine.fangfangtu_registry import SUITES

PANELS = ("july", "history", "bridge", "validation", "early_nov", "november", "recent")


def load_verified(folder, panel, *, mode="v13"):
    versions = SUITES[mode]
    manifest = json.loads((folder / f"{panel}_run.json").read_text())
    if (
        manifest["panel"] != panel
        or manifest["mode"] != mode
        or tuple(manifest["versions"]) != versions
        or tuple(manifest["symbols"]) != DEFAULT_SYMBOLS
        or manifest["source"] != source()
    ):
        raise ValueError(f"Incompatible run for {panel}")
    files = {}
    for phase in ("compare", "audit", "diagnostics"):
        if not manifest.get(phase):
            raise ValueError(f"Missing {phase} for {panel}")
        files.update(manifest[phase])
    result = {}
    names = [
        "summary",
        "daily",
        "curves",
        "trades",
        "patterns",
        "diagnostics",
        "risk",
        "decisions",
        "orders",
    ]
    if mode == "v15":
        names.append("excursions")
    for name in names:
        path = folder / f"{panel}_{name}.csv"
        if digest(path) != files.get(path.name):
            raise ValueError(f"Stale or modified result: {path.name}")
        result[name] = pd.read_csv(path, float_precision="round_trip").assign(
            panel=panel
        )
    return result


def paired_management(trades, excursions, sample):
    """Pair identical V14 entries across all V15 stop/exit arms."""
    arms = (
        "V14",
        "V15_wide",
        "V15_be1r",
        "V15.1",
        "V15.2",
        "V15.3",
        "V15.4",
        "V15",
        "V15_cross",
    )
    keys = ["panel", "date", "symbol", "side", "valid_from"]
    base = trades[trades.version == "V14"].set_index(keys, verify_integrity=True)
    if base.empty:
        return pd.DataFrame(columns=[*keys, "sample", "pattern", "regime"])
    out = base[
        ["pattern", "regime", "entry_time", "entry", "fraction", "initial_stop"]
    ].copy()
    out.insert(0, "sample", sample)
    exc_cols = ["mfe_r", "mae_r", "gross_r", "net_r", "giveback_r"]
    for v in arms:
        sub = trades[trades.version == v].set_index(keys, verify_integrity=True)
        if not sub.index.equals(base.index):
            raise ValueError(f"{v} entries differ from V14 in {sample}")
        check_fields = ["entry_time", "entry"]
        if v != "V15_wide":
            check_fields.extend(["fraction", "initial_stop"])
        pd.testing.assert_frame_equal(
            base[check_fields], sub[check_fields], check_exact=True
        )
        out[f"{v}_net"] = sub["net"]
        out[f"{v}_exit_time"] = sub["exit_time"]
        out[f"{v}_reason"] = sub["reason"]
        if v in ("V14", "V15.4", "V15"):
            ev = excursions[excursions.version == v].set_index(
                keys, verify_integrity=True
            )
            for c in exc_cols:
                out[f"{v}_{c}"] = ev.loc[base.index, c]
    out["delta_v15_v14"] = out["V15_net"] - out["V14_net"]
    out["delta_half_v14"] = out["V15.4_net"] - out["V14_net"]
    return out.reset_index().sort_values(["sample", "date", "entry_time", "symbol"])


def reason_breakdown(
    trades, excursions, versions=("V14", "V15.4", "V15", "V14_bias", "V15_bias")
):
    keys = ["panel", "date", "symbol", "version", "side", "valid_from"]
    merged = trades[trades.version.isin(versions)].merge(
        excursions[[*keys, "mfe_r", "mae_r", "gross_r", "net_r", "giveback_r"]],
        on=keys,
        validate="one_to_one",
    )
    if merged.empty:
        return pd.DataFrame(
            columns=[
                "version",
                "reason",
                "trades",
                "wins",
                "sum_net",
                "mean_net",
                "mean_mfe_r",
                "mean_mae_r",
                "mean_giveback_r",
                "mean_net_r",
            ]
        )
    return (
        merged.groupby(["version", "reason"])
        .agg(
            trades=("net", "size"),
            wins=("net", lambda s: int(s.gt(0).sum())),
            sum_net=("net", "sum"),
            mean_net=("net", "mean"),
            mean_mfe_r=("mfe_r", "mean"),
            mean_mae_r=("mae_r", "mean"),
            mean_giveback_r=("giveback_r", "mean"),
            mean_net_r=("net_r", "mean"),
        )
        .reset_index()
    )


def signal_log(screens, orders):
    """Show the first failed gate and actual order clock for every second-entry candidate."""
    keys = ["panel", "date", "symbol", "valid_from", "side"]
    fields = [
        "sample",
        "pattern",
        "signal_bar",
        "regime",
        "always_in",
        "dir15",
        "dir60",
        "entry_stop",
        "initial_stop",
        "structure_stop",
        "decision",
        "base",
        "aligned",
        "clear",
        "V14_status",
    ]
    submitted = orders.loc[
        orders.version.eq("V14"),
        [*keys, "valid_through", "fraction", "status", "event_time", "fill"],
    ]
    records = screens[[*keys, *fields]].merge(
        submitted, on=keys, how="outer", validate="one_to_one"
    )
    if not records.status.fillna("").eq(records.V14_status.fillna("")).all():
        raise ValueError("V14 orders and screening statuses differ")
    records["outcome"] = np.select(
        [~records.base, ~records.aligned, ~records.clear],
        [records.decision, "always_in_filter", "higher_filter"],
        default=records.status.fillna("in_position"),
    )
    return records.drop(columns=["status", "V14_status"]).sort_values(
        ["sample", "date", "valid_from", "symbol"]
    )


def report(folder, out, *, mode="v13"):
    panels = PANELS
    versions = SUITES[mode]
    main_version = {"v13": "V13", "v14": "V14", "v15": "V15"}[mode]
    groups = [load_verified(folder, p, mode=mode) for p in panels]

    def combine(name):
        return pd.concat([g[name] for g in groups], ignore_index=True)

    curves = combine("curves")
    dates = curves.loc[
        (curves.symbol == "portfolio") & (curves.version == main_version), "date"
    ]
    if dates.duplicated().any() or not dates.is_monotonic_increasing:
        raise ValueError("Overlapping or unordered dates")
    daily = combine("daily")
    trades = combine("trades")
    totals, _ = summarize(trades, daily, dates.tolist(), versions)
    summary = pd.concat(
        [combine("summary"), totals.assign(panel="all")], ignore_index=True
    )
    limits = curves.groupby("panel").date.agg(["min", "max", "nunique"])
    limits.loc["all"] = [dates.min(), dates.max(), len(dates)]
    summary = summary.join(
        limits.rename(columns={"min": "start", "max": "end", "nunique": "days"}),
        on="panel",
    )
    main = trades[trades.version == main_version].copy()
    keys = ["date", "symbol", "version", "valid_from", "side"]
    risk = combine("risk")
    main = main.merge(
        risk[keys + ["planned_risk_fraction", "initial_fill_risk_fraction"]],
        on=keys,
        validate="one_to_one",
    ).sort_values(["date", "entry_time", "symbol"])
    if mode == "v15":
        excursions = combine("excursions")
        exc_cols = ["mfe_r", "mae_r", "gross_r", "net_r", "giveback_r"]
        main = main.merge(
            excursions[[*keys, *exc_cols]],
            on=keys,
            validate="one_to_one",
        ).sort_values(["date", "entry_time", "symbol"])
    portfolio = curves[
        (curves.version == main_version) & (curves.symbol == "portfolio")
    ]
    nav = (1 + portfolio.set_index("date").net).cumprod().shift(fill_value=1)
    main["net_contribution"] = main.net * main.date.map(nav) / len(DEFAULT_SYMBOLS)
    net = totals.loc[
        (totals.version == main_version) & (totals.symbol == "portfolio"), "net"
    ].item()
    np.testing.assert_allclose(main.net_contribution.sum(), net, rtol=0, atol=1e-12)
    counts = (
        combine("patterns")
        .groupby("pattern")[["candidates", "eligible", "submitted", "filled"]]
        .sum()
    )
    stats = main.groupby("pattern").agg(
        wins=("net", lambda x: x.gt(0).sum()),
        mean_net=("net", "mean"),
        net_contribution=("net_contribution", "sum"),
    )
    patterns = counts.join(stats).reset_index()
    patterns["wins"] = patterns.wins.fillna(0).astype(int)
    np.testing.assert_array_equal(
        counts.filled,
        main.groupby("pattern").size().reindex(counts.index, fill_value=0),
    )
    weeks, (lo, hi) = paired_weeks(curves, versions=("V12.3", main_version))
    diagnostic = dict(
        panel="all",
        trades=len(main),
        weeks=weeks,
        paired_low=lo,
        paired_high=hi,
        **concentration(main, "portfolio"),
    )
    if mode == "v15":
        _, (v14_lo, v14_hi) = paired_weeks(curves, versions=("V14", "V15"))
        _, (bias_lo, bias_hi) = paired_weeks(curves, versions=("V14_bias", "V15_bias"))
        diagnostic.update(
            vs_v14_low=v14_lo,
            vs_v14_high=v14_hi,
            bias_low=bias_lo,
            bias_high=bias_hi,
        )
    diagnostics = pd.concat(
        [combine("diagnostics"), pd.DataFrame([diagnostic])], ignore_index=True
    )
    files = {
        "summary": summary,
        "trades": main,
        "patterns": patterns,
        "diagnostics": diagnostics,
    }
    if mode == "v15":
        extra = load_verified(folder, "extra", mode=mode)
        extra_dates = extra["curves"].date.unique()
        if dates.isin(extra_dates).any():
            raise ValueError("Overlapping extra dates")
        extra_summary = extra["summary"].assign(
            start=extra_dates.min(), end=extra_dates.max(), days=len(extra_dates)
        )
        files["summary"] = pd.concat([summary, extra_summary], ignore_index=True)
        files["diagnostics"] = pd.concat(
            [diagnostics, extra["diagnostics"]], ignore_index=True
        )
        files["fees"] = commission_sensitivity(main)
        extra_main = extra["trades"].query("version == 'V15'").copy()
        if not extra_main.empty:
            extra_main = (
                extra_main.merge(
                    extra["risk"][
                        keys + ["planned_risk_fraction", "initial_fill_risk_fraction"]
                    ],
                    on=keys,
                    validate="one_to_one",
                )
                .merge(
                    extra["excursions"][[*keys, *exc_cols]],
                    on=keys,
                    validate="one_to_one",
                )
                .sort_values(["date", "entry_time", "symbol"])
            )
        files["extra_trades"] = extra_main
        paired_all = paired_management(trades, excursions, "all")
        paired_extra = paired_management(extra["trades"], extra["excursions"], "extra")
        files["paired"] = pd.concat([paired_all, paired_extra], ignore_index=True)
        files["reasons"] = reason_breakdown(trades, excursions)
        files["patterns"].rename(columns={"eligible": "base_eligible"}, inplace=True)
    elif mode == "v14":
        extra = load_verified(folder, "extra", mode=mode)
        extra_dates = extra["curves"].date.unique()
        if dates.isin(extra_dates).any():
            raise ValueError("Overlapping extra dates")
        extra_summary = extra["summary"].assign(
            start=extra_dates.min(), end=extra_dates.max(), days=len(extra_dates)
        )
        files["summary"] = pd.concat([summary, extra_summary], ignore_index=True)
        files["diagnostics"] = pd.concat(
            [diagnostics, extra["diagnostics"]], ignore_index=True
        )
        files["matched"] = pd.DataFrame(
            [
                dict(sample=label, **matched_second_entries(t, strata=strata))
                for label, t in (("all", trades), ("extra", extra["trades"]))
                for strata in ((), ("symbol", "pattern"))
            ]
        )
        files["fees"] = commission_sensitivity(main)
        files["extra_trades"] = (
            extra["trades"]
            .query("version == 'V14'")
            .sort_values(["date", "entry_time", "symbol"])
        )
        screens = pd.concat(
            [combine("decisions"), extra["decisions"]], ignore_index=True
        )
        screens = screens[screens.pattern.isin(("strict_second", "pullback_2"))].copy()
        sign = screens.side.map({"long": 1, "short": -1})
        screens["base"] = screens.decision.eq("eligible")
        screens["aligned"] = screens.base & screens.always_in.eq(sign)
        screens["clear"] = (
            screens.aligned
            & (screens.dir15.eq(0) | screens.dir15.eq(sign))
            & (screens.dir60.eq(0) | screens.dir60.eq(sign))
        )
        screens["sample"] = np.where(screens.panel.eq("extra"), "extra", "all")
        orders = pd.concat([combine("orders"), extra["orders"]], ignore_index=True)
        files["signals"] = signal_log(screens, orders)
        files["background"] = (
            screens.groupby(["sample", "pattern"])
            .agg(
                candidates=("valid_from", "size"),
                base=("base", "sum"),
                always_aligned=("aligned", "sum"),
                higher_clear=("clear", "sum"),
                submitted=("V14_status", "count"),
                filled=("V14_status", lambda x: x.eq("filled").sum()),
            )
            .reset_index()
        )
        files["patterns"].rename(columns={"eligible": "base_eligible"}, inplace=True)
    else:
        filtered = trades[trades.version == "V13_no_follow"].copy()
        identity = ["date", "symbol", "valid_from", "side", "pattern"]
        filtered["new_entry"] = ~pd.MultiIndex.from_frame(filtered[identity]).isin(
            pd.MultiIndex.from_frame(main[identity])
        )
        filtered = filtered.sort_values(["date", "entry_time", "symbol"])
        files["no_follow_trades"] = filtered
    out.mkdir(exist_ok=True, parents=True)
    for name, frame in files.items():
        frame.to_csv(out / f"{mode}_{name}.csv", index=False)
    print(totals.to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--out", type=Path, default=Path("docs/fangfangtu-results"))
    parser.add_argument("--mode", choices=("v13", "v14", "v15"), default="v13")
    args = parser.parse_args()
    folder = args.folder or Path(f"results/fft-{args.mode}-verified")
    report(folder, args.out, mode=args.mode)
