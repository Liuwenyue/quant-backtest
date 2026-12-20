"""Boundary and error-path tests for evaluate, stress, lookahead, breaker, orders, snapshot."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from engine.breaker import CircuitBreaker, DayState, blocks_entry, note_exit, resolve_breaker
from engine.evaluate import (
    FROZEN_V1,
    by_regime,
    chronological_split,
    describe_performance,
    trade_uncertainty,
    walk_forward,
)
from engine.lookahead import (
    abs_residual,
    assert_no_lookahead,
    grid_positions,
    lookahead_report,
    violations,
)
from engine.orders import order_arrays, portfolio_from_handwritten
from engine.snapshot import assert_snapshot_identity, tape_of
from engine.stress import ROLE as STRESS_ROLE, adverse_dollars, adverse_gross, stress_table


def _sample_bars(dates: list[str] | None = None) -> pd.DataFrame:
    dates = dates or ["2026-11-02", "2026-11-03"]
    rows = []
    for day in dates:
        for minute in range(3):
            rows.append(
                {
                    "ts": f"{day}T14:{30 + minute:02d}:00Z",
                    "date": day,
                    "time": f"09:{30 + minute:02d}",
                    "open": 100.0 + minute,
                    "high": 101.0 + minute,
                    "low": 99.5 + minute,
                    "close": 100.5 + minute,
                    "volume": 1000.0,
                    "vol_raw": 1000.0,
                    "feed": "yahoo",
                    "snapshot_sha256": "a" * 64,
                    "snapshot_source": "yahoo",
                    "snapshot_timestamp": f"{dates[-1]}T14:32:00Z",
                }
            )
    return pd.DataFrame(rows)


def test_orders_boundary_validation():
    bars = _sample_bars()
    empty_trades = pd.DataFrame(columns=["side", "entry_idx", "exit_idx", "entry_raw", "exit_raw"])
    size, price = order_arrays(bars, empty_trades)
    assert np.all(size == 0.0)
    assert np.array_equal(price, bars["close"].to_numpy(dtype=float))

    bad_side = pd.DataFrame(
        [{"side": "flat", "entry_idx": 0, "exit_idx": 1, "entry_raw": 100.0, "exit_raw": 101.0}]
    )
    with pytest.raises(ValueError, match="unknown trade side"):
        order_arrays(bars, bad_side)

    oob = pd.DataFrame(
        [{"side": "long", "entry_idx": 0, "exit_idx": len(bars), "entry_raw": 100.0, "exit_raw": 101.0}]
    )
    with pytest.raises(IndexError, match="out of range"):
        order_arrays(bars, oob)

    with pytest.raises(ValueError):
        portfolio_from_handwritten(bars, empty_trades, fees=-0.001)


def test_breaker_validation_and_exact_thresholds():
    with pytest.raises(ValueError, match="booleans"):
        resolve_breaker(CircuitBreaker(daily_loss_enabled="yes"))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="positive finite fraction"):
        resolve_breaker(CircuitBreaker(daily_loss_limit=0.0))
    with pytest.raises(ValueError, match="positive finite fraction"):
        resolve_breaker(CircuitBreaker(daily_loss_limit=float("nan")))
    with pytest.raises(ValueError, match="positive finite fraction"):
        resolve_breaker(CircuitBreaker(daily_loss_limit=True))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="positive integer"):
        resolve_breaker(CircuitBreaker(consecutive_stop_limit=0))
    with pytest.raises(ValueError, match="positive integer"):
        resolve_breaker(CircuitBreaker(consecutive_stop_limit=True))  # type: ignore[arg-type]

    breaker = resolve_breaker(
        CircuitBreaker(
            daily_loss_enabled=True,
            daily_loss_limit=0.01,
            consecutive_stop_enabled=True,
            consecutive_stop_limit=2,
        )
    )
    state = DayState()
    assert not blocks_entry(breaker, state)
    note_exit(state, "gap_stop", -0.004)
    assert state.consecutive_stops == 1
    assert not blocks_entry(breaker, state)
    note_exit(state, "target", 0.002)
    assert state.consecutive_stops == 0
    note_exit(state, "stop", -0.008)
    assert blocks_entry(breaker, state)


def test_snapshot_edge_cases():
    with pytest.raises(ValueError, match="unknown volume tape"):
        tape_of("unknown_vendor")
    assert tape_of("alpaca_iex") == "iex"
    assert tape_of("eastmoney") == "eastmoney"

    bars = _sample_bars()
    with pytest.raises(ValueError, match="empty snapshot"):
        assert_snapshot_identity(bars.iloc[:0])

    blank = bars.copy()
    blank["snapshot_sha256"] = "   "
    with pytest.raises(ValueError, match="blank snapshot"):
        assert_snapshot_identity(blank)

    no_feed = bars.drop(columns=["feed"])
    with pytest.raises(ValueError, match="single feed stamp"):
        assert_snapshot_identity(no_feed)

    em = bars.copy()
    em["snapshot_source"] = "eastmoney"
    em["feed"] = "eastmoney"
    with pytest.raises(ValueError, match="missing Eastmoney symbol"):
        assert_snapshot_identity(em)


def test_stress_edge_cases():
    with pytest.raises(ValueError, match="unknown stress kind"):
        adverse_dollars("bps", 1.0)
    with pytest.raises(ValueError, match="finite non-negative"):
        adverse_dollars("tick", -1.0)
    with pytest.raises(ValueError, match="side must be"):
        adverse_gross(100.0, 101.0, 0, 0.01)
    with pytest.raises(ValueError, match="through zero"):
        adverse_gross(1.0, 1.0, 1, 1.0)

    empty = pd.DataFrame(columns=["side", "entry", "exit_stop", "exit_close"])
    table = stress_table(empty)
    assert not table.empty
    assert (table["trades"] == 0).all()
    assert (table["sum_net"] == 0.0).all()
    assert (table["role"] == STRESS_ROLE).all()


def test_lookahead_edge_cases():
    assert abs_residual(np.nan, np.nan) == 0.0
    assert math.isinf(abs_residual(np.nan, 1.0))
    assert math.isinf(abs_residual(1.0, np.nan))
    assert grid_positions(pd.DataFrame(columns=["date"]), stride=5) == []

    empty_report = pd.DataFrame()
    assert violations(empty_report).empty
    assert_no_lookahead(empty_report)

    bars = _sample_bars()
    with pytest.raises(ValueError, match="outside the frame"):
        lookahead_report(bars, [len(bars)])


def test_evaluate_edge_cases():
    zero = trade_uncertainty(pd.Series(dtype=float))
    assert zero["trades"] == 0 and math.isnan(zero["expectancy"])
    one = trade_uncertainty(pd.Series([0.01]))
    assert one["trades"] == 1 and one["expectancy"] == 0.01 and math.isnan(one["std"])

    bars = _sample_bars()
    empty_trades = pd.DataFrame(columns=["date", "side", "net_stop"])
    assert by_regime(bars, empty_trades).empty
    split = chronological_split(bars, empty_trades)
    assert split["train_trades"] == 0 and split["test_trades"] == 0
    perf = describe_performance(bars, empty_trades)
    assert perf["trade_net_sum"] == 0.0
    assert perf["overall"]["trades"] == 0

    wf = walk_forward(bars, FROZEN_V1)
    assert wf["status"] == "insufficient_sessions"
    assert wf["folds"] == []

    unsorted = _sample_bars(["2026-11-03", "2026-11-02"])
    with pytest.raises(ValueError, match="chronological session dates"):
        walk_forward(unsorted, FROZEN_V1)
