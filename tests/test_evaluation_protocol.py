"""Precommitted holdout boundaries for the corrected minute replay."""

import ast
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from engine.backtest import run
from engine.calendar import nyse
from engine.data import load_bars
from engine.evaluate import CONFIRMATION_NOTE, FROZEN_V1, format_walk_forward, purge_trades, walk_forward
from engine.report import main as report_main


def test_purge_requires_the_record_even_for_an_empty_book():
    with pytest.raises(ValueError, match="precommitted"):
        purge_trades(pd.DataFrame(), 100)
    with pytest.raises(ValueError, match="at least 20"):
        purge_trades(pd.DataFrame(), 100, replace(FROZEN_V1, embargo_bars=19))
    with pytest.raises(ValueError, match="frozen-rules-v1"):
        purge_trades(pd.DataFrame(), 100, replace(FROZEN_V1, step_sessions=1))


def test_purge_respects_half_open_embargo_and_crossing_labels():
    # Split at 100. Embargo spans [80, 120). A signal at 119 still looks
    # back into train. An exit at 101 carries a train label into test.
    trades = pd.DataFrame({
        "signal_idx": [70, 75, 95, 100, 119, 120],
        "exit_idx":   [79, 80, 101, 110, 123, 130],
    })
    train, test = purge_trades(trades, 100, FROZEN_V1)
    assert train.signal_idx.tolist() == [70]
    assert test.signal_idx.tolist() == [120]


def _minute_bars():
    dates = nyse().sessions_in_range("2026-01-02", "2026-02-27")[:28].strftime("%Y-%m-%d")
    times = pd.date_range("09:30", periods=32, freq="min").strftime("%H:%M")
    bars = pd.MultiIndex.from_product([dates, times], names=["date", "time"]).to_frame(index=False)
    bars[["open", "high", "low", "close"]] = 100.0
    bars["vol_raw"] = 100
    bars["feed"] = bars["snapshot_source"] = "yahoo"
    bars["snapshot_sha256"] = "synthetic"
    bars["snapshot_timestamp"] = dates[-1]
    # A long signal at 10:00, then a target on the entry bar each day.
    bars.loc[bars.time == "10:00", ["high", "close", "vol_raw"]] = [101, 101, 400]
    bars.loc[bars.time == "10:01", ["open", "high", "low", "close"]] = [101, 103, 101, 102]
    bars.index += 500
    return bars, dates.tolist()


def test_walk_forward_precommit_and_window_guards():
    bars, _ = _minute_bars()
    with pytest.raises(ValueError, match="precommitted"):
        walk_forward(bars)
    with pytest.raises(ValueError, match="at least 20"):
        walk_forward(bars, replace(FROZEN_V1, embargo_bars=19))
    with pytest.raises(ValueError, match="1m"):
        walk_forward(bars.assign(interval="5m"), FROZEN_V1)
    short = walk_forward(bars.iloc[:18 * 32], FROZEN_V1)
    assert short["status"] == "insufficient_sessions"
    assert short["folds"] == []


@pytest.mark.parametrize("position", [0, -1])
def test_replay_and_walk_forward_reject_missing_interval_stamps(position):
    bars, _ = _minute_bars()
    bars["interval"] = pd.Series("1m", index=bars.index, dtype="string")
    bars.loc[bars.index[position], "interval"] = pd.NA
    with pytest.raises(ValueError, match="interval"):
        run(bars)
    with pytest.raises(ValueError, match="requires 1m"):
        walk_forward(bars, FROZEN_V1)


def test_walk_forward_scores_whole_sessions_and_steps_by_the_test_length():
    bars, dates = _minute_bars()
    result = walk_forward(bars, FROZEN_V1)
    assert result["status"] == "complete"
    assert result["confirmation"] is False
    first, second = result["folds"]
    assert first["excluded_dates"] == dates[9:11]
    assert first["train"]["dates"] == dates[:9]
    assert first["test"]["dates"] == dates[11:19]
    assert second["train"]["dates"] == dates[9:18]
    assert second["test"]["dates"] == dates[20:28]
    for fold in result["folds"]:
        assert fold["role"] == "evaluation protocol, not a PnL baseline"
        assert fold["embargo_bars"] == 20
        for part in (fold["train"], fold["test"]):
            count = len(part["dates"])
            assert part["overall"]["trades"] == count
            assert part["by_regime"]["sessions"].sum() == count
            assert part["by_side"]["trades"].tolist() == [count, 0]


def test_reversal_stops_before_replaying_the_next_fold():
    bars, dates = _minute_bars()
    losses = bars.date.isin(dates[11:19]) & bars.time.eq("10:01")
    bars.loc[losses, ["high", "low", "close"]] = [101, 100, 100]
    # A gap in the second fold would raise if evaluation continued.
    bars = bars.loc[~(bars.date.eq(dates[-1]) & bars.time.eq("09:45"))]
    result = walk_forward(bars, FROZEN_V1)
    assert result["status"] == "stop"
    fold, = result["folds"]
    assert fold["train"]["trade_net_sum"] > 0
    assert fold["test"]["trade_net_sum"] < 0


def test_quiet_sessions_count_even_when_the_replay_has_no_trades():
    bars, _ = _minute_bars()
    result = walk_forward(bars.assign(vol_raw=100), FROZEN_V1)
    test = result["folds"][0]["test"]
    assert test["by_regime"]["sessions"].sum() == 8
    assert test["overall"]["trades"] == 0
    assert pd.isna(test["overall"]["expectancy"])
    assert test["trade_net_sum"] == 0.0


def test_bundled_v3_walk_forward_reports_sessions_and_refuses_confirmation():
    bars = load_bars()
    result = walk_forward(bars, FROZEN_V1)
    assert result["protocol_id"] == "frozen-rules-v1"
    assert result["role"] == "evaluation protocol, not a PnL baseline"
    assert result["confirmation"] is False
    assert result["confirmation_note"] == CONFIRMATION_NOTE
    assert result["sessions"] == 19
    assert len(result["folds"]) == 1
    fold = result["folds"][0]
    assert fold["role"] == "evaluation protocol, not a PnL baseline"
    assert fold["embargo_bars"] == 20
    assert not (set(fold["train"]["dates"]) & set(fold["test"]["dates"]))
    assert not (set(fold["excluded_dates"]) & set(fold["train"]["dates"]))
    assert not (set(fold["excluded_dates"]) & set(fold["test"]["dates"]))
    summary = format_walk_forward(result)
    assert "sessions=19" in summary
    assert "This window alone is not out-of-sample confirmation." in summary
    assert "confirmation=False" in summary


def test_evaluate_module_has_no_forbidden_imports():
    source = Path("engine/evaluate.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = {"mlfinlab", "vectorbt", "finrl", "stable_baselines3", "gym", "gymnasium", "ray"}
    assert not (imported & forbidden)


def test_report_includes_evaluation_protocol_and_keeps_locked_baseline(capsys):
    report_main()
    output = capsys.readouterr().out
    assert "Locked baseline, v3 close-stop, no blackout: 56 trades, sum of stored net_pct 0.034" in output
    assert "Locked baseline, v3 close-stop, handover blackout: 38 trades, sum of stored net_pct 0.369" in output
    assert "evaluation protocol, not a PnL baseline" in output
    assert "sessions=19" in output
    assert "This window alone is not out-of-sample confirmation." in output


def test_walk_forward_accepts_date_objects_in_date_column():
    bars, _ = _minute_bars()
    bars_with_date_objects = bars.copy()
    bars_with_date_objects["date"] = pd.to_datetime(bars["date"]).dt.date
    expected = walk_forward(bars, FROZEN_V1)
    actual = walk_forward(bars_with_date_objects, FROZEN_V1)
    assert actual["status"] == expected["status"]
    assert len(actual["folds"]) == len(expected["folds"])
    assert actual["folds"][0]["train"]["dates"] == expected["folds"][0]["train"]["dates"]
    assert actual["folds"][0]["test"]["dates"] == expected["folds"][0]["test"]["dates"]
