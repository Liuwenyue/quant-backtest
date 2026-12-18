"""Evidence from the first acceptance pass. Assertions are not loosened."""

import pandas as pd
import pytest

from engine.clean import flag_revert_spikes
from engine.costs import sensitivity_from_gross_percent
from engine.data import ROOT, load_bars, load_trades
from engine.diagnostics import cap_diagnostics
from engine.fills import walk_exit
from engine.session import signal_end


def _exec_bars():
    bars = pd.read_csv(ROOT / "NVDA_v3_clean_bars.csv")
    bars["date"] = bars["date"].astype(str)
    bars["exec_open"] = bars["open"]
    bars["exec_high"] = bars["high"]
    bars["exec_low"] = bars["low"]
    bars["exec_close"] = bars["close"]
    return bars


def _exit(bars, day, signal_time, side, mode):
    i = bars.index[(bars["date"] == day) & (bars["time"] == signal_time)][0]
    entry_idx = i + 1
    idx, price, reason = walk_exit(bars, entry_idx, side, day, mode)
    return bars.loc[entry_idx, "time"], bars.loc[idx, "time"], price, reason


def test_aaoi_v2_file_is_not_a_replay_of_the_bundled_bars():
    """The trade file stays -5.901%. The bundled bars do not reproduce it."""
    from engine.diagnostics import old_loop_with_cap

    bars = load_bars("AAOI_1m_bars.csv")
    exp = load_trades("AAOI_v2_trades.csv")
    got = old_loop_with_cap(bars, bars["volume"])
    merged = got.merge(exp, on=["date", "signal_time", "side"], how="outer", suffixes=("_g", "_e"), indicator=True)
    both = merged[merged["_merge"] == "both"]
    assert float(f"{exp['net_pct'].sum():.3f}") == -5.901
    assert float(f"{got['net_pct'].sum():.3f}") == -2.733
    assert int((merged["_merge"] == "both").sum()) == 21
    assert int((merged["_merge"] == "left_only").sum()) == 3
    assert int((merged["_merge"] == "right_only").sum()) == 3
    assert int((both["net_pct_g"] != both["net_pct_e"]).sum()) == 3


def test_expanding_cap_diagnostic_is_not_used_as_the_baseline():
    raw = load_bars("NVDA_v2_expanded_bars.csv")
    diag = cap_diagnostics(raw)
    assert len(diag["fullday"]) == 56
    assert float(f"{diag['fullday']['net_pct'].sum():.2f}") == 0.03
    assert len(diag["expanding"]) == 55
    assert float(f"{diag['expanding']['net_pct'].sum():.2f}") == 2.25
    assert len(diag["uncapped"]) == 55
    assert float(f"{diag['uncapped']['net_pct'].sum():.2f}") == -1.26
    assert len(diag["prior_day"]) == 56
    assert float(f"{diag['prior_day']['net_pct'].sum():.2f}") == 0.05
    # Both causal diagnostics disagree with the locked +0.03% book. Neither replaces it.
    assert float(f"{diag['expanding']['net_pct'].sum():.2f}") != 0.03
    assert float(f"{diag['prior_day']['net_pct'].sum():.2f}") != 0.03


def test_entry_bar_and_high_low_stops_on_the_evidence_trades():
    bars = _exec_bars()
    entry_time, exit_time, _, reason = _exit(bars, "2026-11-05", "10:27", -1, "stop")
    assert (entry_time, exit_time, reason) == ("10:28", "10:28", "stop")
    entry_time, exit_time, _, reason = _exit(bars, "2026-11-24", "10:44", -1, "stop")
    assert (entry_time, exit_time, reason) == ("10:45", "10:45", "stop")
    # 10:55 through 11:09 are the 15 held bars. 11:10 is already flat.
    _, exit_time, _, reason = _exit(bars, "2026-11-11", "10:54", 1, "stop")
    assert (exit_time, reason) == ("11:09", "time")
    entry = bars.index[(bars["date"] == "2026-11-11") & (bars["time"] == "10:55")][0]
    assert walk_exit(bars, entry, 1, "2026-11-11", "stop", hold=16)[::2] == (entry + 15, "stop")
    _, exit_time, _, reason = _exit(bars, "2026-11-12", "11:07", 1, "stop")
    assert (exit_time, reason) == ("11:17", "stop")
    # 11-24 close did not cross the stop; both fills are still reported.
    _, _, close_px, close_reason = _exit(bars, "2026-11-24", "10:44", -1, "close")
    assert close_reason == "stop"
    assert close_px == pytest.approx(151.86, abs=0.01)


def test_spike_is_not_removed_by_a_volume_cap():
    bars = load_bars()
    row = bars[(bars["date"] == "2026-11-10") & (bars["time"] == "13:00")].iloc[0]
    nxt = bars[(bars["date"] == "2026-11-10") & (bars["time"] == "13:01")].iloc[0]
    assert row["vol_raw"] == pytest.approx(555183)
    assert row["vol_raw"] == row["volume"]
    assert nxt["open"] == pytest.approx(167.545, abs=0.01)
    flagged = bars.loc[flag_revert_spikes(bars), ["date", "time"]]
    assert list(zip(flagged["date"], flagged["time"])) == [("2026-11-10", "13:00")]


def test_early_close_window_and_locked_cost_table():
    assert signal_end("13:00") == "12:30"
    locked = load_trades("NVDA_v3_clean_noblackout_trades.csv")
    grid = sensitivity_from_gross_percent(float(locked["gross_pct"].sum()), len(locked))
    assert grid[0.0003] == pytest.approx(0.034)
    assert grid[0.0005] == pytest.approx(-2.206)
    assert grid[0.0010] == pytest.approx(-7.806)
    aaoi = load_trades("AAOI_v2_trades.csv")
    aaoi_grid = sensitivity_from_gross_percent(float(aaoi["gross_pct"].sum()), len(aaoi))
    assert aaoi_grid[0.0003] == pytest.approx(-5.901)
    assert aaoi_grid[0.0005] == pytest.approx(-6.861)
    assert aaoi_grid[0.0010] == pytest.approx(-9.261)
