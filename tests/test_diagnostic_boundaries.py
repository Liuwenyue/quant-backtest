"""Boundary cases for cap diagnostics, startup counts and report formatting."""

import pandas as pd
import pytest

from engine import diagnostics, warmup
from engine.report import _pct


def test_prior_day_cap_uses_expanding_until_a_previous_session_exists(monkeypatch):
    bars = pd.DataFrame(
        {
            "date": ["2026-11-06"] * 3 + ["2026-11-09"] * 2,
            "volume": [10, 10, 1000, 1000, 7],
        },
        index=[30, 31, 32, 40, 41],
    )
    # Inspect the volume passed to the replay before it is reduced to trades.
    monkeypatch.setattr(diagnostics, "old_loop_with_cap", lambda df, volume: volume)
    caps = diagnostics.cap_diagnostics(bars)

    assert caps["prior_day"].index.equals(bars.index)
    assert caps["prior_day"].tolist() == [10, 10, 50, 50, 7]
    assert caps["expanding"].loc[40] == 1000


def test_cap_diagnostics_runs_each_variant_with_aligned_volume(monkeypatch):
    bars = pd.DataFrame(
        {
            "date": ["2026-11-06"] * 3 + ["2026-11-09"] * 2,
            "volume": [10, 10, 1000, 1000, 7],
        },
        index=[30, 31, 32, 40, 41],
    )
    seen = []

    def capture(frame, volume):
        seen.append((frame.index.copy(), volume.copy()))
        return volume

    monkeypatch.setattr(diagnostics, "old_loop_with_cap", capture)
    result = diagnostics.cap_diagnostics(bars)

    assert list(result) == ["fullday", "expanding", "uncapped", "prior_day"]
    assert len(seen) == 4
    for index, volume in seen:
        assert index.equals(bars.index)
        assert volume.index.equals(bars.index)
    assert result["fullday"].tolist() == [10, 10, 50, 1000, 7]
    assert result["expanding"].tolist() == [10, 10, 50, 1000, 7]
    assert result["uncapped"].tolist() == [10, 10, 1000, 1000, 7]
    assert result["prior_day"].tolist() == [10, 10, 50, 50, 7]


def test_startup_counts_exclude_the_first_fully_warmed_bar():
    start = warmup.warmup_start_index()
    signals = [(start - 1, -1), (start, 1), (start + 1, -1)]
    trades = pd.DataFrame({"signal_idx": [start - 1, start, start + 1]})

    assert warmup._signals_in_startup(signals, start) == 1
    assert warmup._trades_in_startup(trades, start) == 1


def test_startup_counts_without_signal_positions():
    start = warmup.warmup_start_index()
    assert warmup._signals_in_startup([], start) == 0
    assert warmup._trades_in_startup(pd.DataFrame(), start) == 0
    assert warmup._trades_in_startup(pd.DataFrame({"entry_idx": [0]}), start) == 0


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [(0.0, "0.0000%"), (-0.000001, "-0.0001%"), (0.009999999, "1.0000%")],
)
def test_report_rounds_fraction_to_four_percentage_decimals(fraction, expected):
    assert _pct(fraction) == expected
