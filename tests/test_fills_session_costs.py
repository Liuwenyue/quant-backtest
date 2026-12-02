"""Stops, early closes, and the commission grid."""

import pandas as pd
import pytest

from engine.backtest import run
from engine.constants import SESSION_BLACKOUT
from engine.costs import commission_grid, net_of_commission
from engine.data import load_bars
from engine.fills import walk_exit
from engine.session import in_signal_window, signal_end


def _frame(rows):
    df = pd.DataFrame(rows)
    df["date"] = "2026-01-02"
    return df


def test_entry_bar_stop_and_adverse_gap():
    # Entry at 100. Low on the entry bar trades through 99.5. Close is 99.6.
    entry_bar = {
        "exec_open": 100.0,
        "exec_high": 100.2,
        "exec_low": 99.4,
        "exec_close": 99.6,
    }
    later = {
        "exec_open": 99.6,
        "exec_high": 99.7,
        "exec_low": 99.5,
        "exec_close": 99.6,
    }
    frame = _frame([entry_bar, later])
    stop = walk_exit(frame, 0, 1, "2026-01-02", "stop")
    close = walk_exit(frame, 0, 1, "2026-01-02", "close")
    assert stop[:3] == (0, 99.5, "stop")
    assert close[0] == 0 and close[2] == "stop"
    assert close[1] == pytest.approx(99.6)

    # Next bar opens through the stop that was set at 100. Fill is the open, not 99.5.
    quiet = {"exec_open": 100.0, "exec_high": 100.2, "exec_low": 99.6, "exec_close": 99.9}
    gap = {"exec_open": 99.2, "exec_high": 99.3, "exec_low": 99.0, "exec_close": 99.1}
    gapped = _frame([quiet, gap])
    gap_stop = walk_exit(gapped, 0, 1, "2026-01-02", "stop")
    gap_close = walk_exit(gapped, 0, 1, "2026-01-02", "close")
    assert gap_stop == (1, 99.2, "gap_stop")
    assert gap_close == (1, 99.2, "gap_stop")
    assert 99.2 < 99.5


def test_both_levels_in_one_bar_take_the_stop():
    frame = _frame(
        [
            {"exec_open": 100.0, "exec_high": 101.5, "exec_low": 99.2, "exec_close": 101.0},
        ]
    )
    stop = walk_exit(frame, 0, 1, "2026-01-02", "stop")
    close = walk_exit(frame, 0, 1, "2026-01-02", "close")
    assert stop[2] == "stop" and stop[1] == pytest.approx(99.5)
    assert close[2] == "stop" and close[1] == pytest.approx(101.0)


def test_early_close_window_ends_before_15_30():
    assert signal_end("15:59") == "15:30"
    assert signal_end("13:00") == "12:30"
    assert in_signal_window("11:06", "12:30")
    assert not in_signal_window("12:31", "12:30")
    bars = load_bars()
    trades = run(bars)
    late = trades[(trades["date"] == "2026-11-27") & (trades["signal_time"] > "12:30")]
    assert late.empty
    # The bundled session really ends at 13:00, so the shortened window is the one in force.
    assert bars.loc[bars["date"] == "2026-11-27", "time"].max() == "13:00"


def test_commission_grid_does_not_change_the_trade_list_and_borrow_is_off():
    gross = [0.01, -0.004, 0.002]
    grid = commission_grid(gross)
    assert list(grid) == [0.0003, 0.0005, 0.0010]
    assert grid[0.0003] == pytest.approx(sum(g - 0.0006 for g in gross))
    assert grid[0.0010] == pytest.approx(sum(g - 0.0020 for g in gross))
    assert net_of_commission(0.01) == pytest.approx(0.01 - 0.0006)
    with pytest.raises(ValueError):
        net_of_commission(0.01, borrow_annual=0.01)
    bars = load_bars()
    base = run(bars, cost_per_side=0.0003)
    wider = run(bars, cost_per_side=0.0010)
    assert list(base["signal_time"]) == list(wider["signal_time"])
    assert len(base) == len(wider)
    # No financing term: the gap between the two nets is exactly two commissions times the trade count.
    gap = base["net_stop"].sum() - wider["net_stop"].sum()
    assert gap == pytest.approx(len(base) * 2 * (0.0010 - 0.0003))
    assert "2026-11-17" not in SESSION_BLACKOUT
