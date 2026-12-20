"""Bit-exact parity tests for engine hot-path optimizations."""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.backtest import add_features, run
from engine.constants import COST_GRID
from engine.costs import net_of_commission
from engine.data import load_bars
from engine.lookahead import (
    PRICE_COLUMNS,
    VOLUME_COLUMNS,
    _column_gap,
    _peak,
    lookahead_report,
    signal_array,
)
from engine.session import session_ends
from engine.stress import ROLE, _tiers, adverse_gross, stress_table


def _reference_stress_table(trades: pd.DataFrame, rates: tuple[float, ...] = COST_GRID) -> pd.DataFrame:
    records: list[dict] = []
    for fill_name, exit_col in (("stop", "exit_stop"), ("close", "exit_close")):
        for label, kind, adverse in _tiers():
            grosses = [
                adverse_gross(
                    float(row.entry),
                    float(getattr(row, exit_col)),
                    1 if row.side == "long" else -1,
                    adverse,
                )
                for row in trades.itertuples(index=False)
            ]
            for rate in rates:
                records.append(
                    {
                        "fill": fill_name,
                        "tier": label,
                        "kind": kind,
                        "adverse_per_fill": adverse,
                        "commission_per_side": rate,
                        "trades": int(len(grosses)),
                        "sum_net": float(sum(net_of_commission(gross, rate) for gross in grosses)),
                        "role": ROLE,
                    }
                )
    return pd.DataFrame(records)


def _reference_lookahead_report(df: pd.DataFrame, positions: list[int]) -> pd.DataFrame:
    full = add_features(df)
    ends_full = session_ends(full["date"], full["time"])
    full_signal = signal_array(full, ends_full)
    rows: list[dict] = []
    for cut in positions:
        trunc = add_features(df.iloc[: cut + 1])
        ends_trunc = session_ends(trunc["date"], trunc["time"])
        shared = set(trunc["date"].astype(str))
        window_mismatch = int(any(ends_trunc[day] != ends_full[day] for day in shared))
        trunc_signal = signal_array(trunc, ends_trunc)
        signal_gap = full_signal[: len(trunc)] != trunc_signal
        last_pos = len(trunc) - 1
        record = {
            "cut": int(cut),
            "rows_compared": int(len(trunc)),
            "window_mismatch": window_mismatch,
            "interior_signal_mismatches": int(np.sum(signal_gap[:-1])) if last_pos else 0,
            "last_signal_mismatch": int(bool(signal_gap[-1])),
        }
        for name in PRICE_COLUMNS + VOLUME_COLUMNS:
            gap = _column_gap(full, trunc, name)
            record[f"interior_{name}"] = _peak(gap, last=False)
            record[f"last_{name}"] = _peak(gap, last=True)
        rows.append(record)
    return pd.DataFrame(rows)


def test_stress_table_bit_exact_parity():
    trades = run(load_bars())
    actual = stress_table(trades)
    expected = _reference_stress_table(trades)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)


def test_lookahead_report_bit_exact_parity():
    bars = load_bars().iloc[:800].reset_index(drop=True)
    positions = [0, 35, 250, 389, 390, 600, 799]
    actual = lookahead_report(bars, positions)
    expected = _reference_lookahead_report(bars, positions)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
