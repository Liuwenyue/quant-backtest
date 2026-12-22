"""Recompute realized results independently of the export aggregations."""

import numpy as np
import pandas as pd

from engine.fangfangtu import DEFAULT_SYMBOLS


def check(actual, expected):
    np.testing.assert_allclose(
        np.asarray(actual, dtype=float),
        np.asarray(expected, dtype=float),
        rtol=0,
        atol=1e-12,
    )


def verify_metrics(stats, trades, daily, curves, calendar, versions, sessions):
    expected = {(v, s) for v in versions for s in (*DEFAULT_SYMBOLS, "portfolio")}
    assert set(zip(stats.version, stats.symbol, strict=True)) == expected and len(
        stats
    ) == len(expected)
    assert not daily.duplicated(["version", "symbol", "date"]).any()
    assert len(daily) == len(versions) * len(sessions)
    assert len(curves) == len(stats) * len(calendar)
    assert set(trades.version) <= set(versions) and set(trades.symbol) <= set(
        DEFAULT_SYMBOLS
    )
    assert set(zip(trades.symbol, trades.date, strict=True)) <= sessions
    groups = {k: g for k, g in curves.groupby(["version", "symbol"])}
    for v in versions:
        t = trades[trades.version == v]
        d = daily[daily.version == v]
        assert set(zip(d.symbol, d.date, strict=True)) == sessions
        realized = t.groupby(["symbol", "date"])
        index = pd.MultiIndex.from_frame(d[["symbol", "date"]])
        check(d.trades, realized.size().reindex(index, fill_value=0))
        for key, field in [
            ("gross", "gross"),
            ("net", "net"),
            ("one_tick", "net_tick"),
        ]:
            check(d[key], realized[field].sum().reindex(index, fill_value=0))
        for row in stats[stats.version == v].itertuples():
            portfolio = row.symbol == "portfolio"
            group = t if portfolio else t[t.symbol == row.symbol]
            days = d if portfolio else d[d.symbol == row.symbol]
            factor = len(DEFAULT_SYMBOLS) if portfolio else 1
            assert (row.trades, row.wins, row.active_days, row.trading_days) == (
                len(group),
                int(group.net.gt(0).sum()),
                days.date.nunique(),
                group.date.nunique(),
            )
            check(
                [row.win_rate, row.mean_trade, row.mean_size],
                [group.net.gt(0).mean(), group.net.mean(), group.fraction.mean()],
            )
            curve = groups[v, row.symbol]
            assert list(curve.date) == list(calendar)
            by_day = days.groupby("date")
            check(curve.active, by_day.size().reindex(calendar, fill_value=0))
            metrics = ["gross", "net", "one_tick", "low_first"]
            returns = (
                by_day[metrics].sum().reindex(calendar, fill_value=0).to_numpy()
                / factor
            )
            check(curve[metrics], returns)
            nav = np.cumprod(1 + returns, axis=0)
            check(curve[[k + "_nav" for k in metrics]], nav)
            check([getattr(row, k) for k in metrics], nav[-1] - 1)
            dd = 1 - nav[:, 1] / np.maximum.accumulate(np.r_[1, nav[:, 1]])[1:]
            check(curve.drawdown, dd)
            check(row.drawdown, dd.max())


def risk_table(trades):
    """Price distances in USD per share. Risk fractions use each stock's allocation."""
    table = (
        trades[
            [
                "date",
                "symbol",
                "version",
                "side",
                "valid_from",
                "entry_stop",
                "entry",
                "structure_stop",
                "initial_stop",
                "fraction",
            ]
        ]
        .rename(
            columns={
                "entry_stop": "planned_entry",
                "entry": "actual_entry",
                "initial_stop": "effective_stop",
            }
        )
        .copy()
    )
    planned_stop = np.where(
        table.version.eq("V15_wide"), table.effective_stop, table.structure_stop
    )
    planned = (table.planned_entry - planned_stop).abs()
    actual = (table.actual_entry - table.effective_stop).abs()
    table["planned_risk"] = planned
    table["actual_risk"] = actual
    table["planned_risk_fraction"] = table.fraction * (
        planned / table.planned_entry + 0.0006 + 0.02 / table.planned_entry
    )
    table["actual_risk_fraction"] = table.fraction * (
        actual / table.actual_entry + 0.0006 + 0.02 / table.actual_entry
    )
    table["realized_r"] = trades.net * table.actual_entry / table.fraction / actual
    return table
