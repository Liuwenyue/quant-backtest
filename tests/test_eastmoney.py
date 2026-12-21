"""Offline Eastmoney fixtures use the server collector's UTC end stamps."""

import json

import pandas as pd
import pytest

from engine.backtest import add_features, raw_signals, run
from engine.data import load_bars, load_eastmoney, sha256
from engine.eastmoney import main, report
from engine.lookahead import assert_no_lookahead, lookahead_report
from engine.snapshot import assert_snapshot_identity


def snapshot(root, interval, stamps):
    path = root / f"ABC_{interval}.csv"
    data = pd.DataFrame(dict(time_utc=stamps, open=100, close=100, high=100, low=100, volume=100))
    data.to_csv(path, index=False)
    return path


@pytest.mark.parametrize("column", ["symbol", "interval"])
def test_normalized_source_requires_eastmoney_identity(tmp_path, column):
    snapshot(tmp_path, "1m", ["2026-11-25T14:31Z", "2026-11-25T14:32Z"])
    bars = load_eastmoney("ABC", root=tmp_path).assign(snapshot_source=" EastMoney ")
    assert_snapshot_identity(bars)
    with pytest.raises(ValueError, match=column):
        run(bars.drop(columns=column))
    bars.loc[1, column] = "other"
    with pytest.raises(ValueError, match=column):
        assert_snapshot_identity(bars)


def test_snapshot_dst_and_inclusive_session_dates(tmp_path):
    path = snapshot(tmp_path, "1m", ["2026-10-30T13:31:00Z", "2026-11-02T14:31:00Z"])
    df = load_eastmoney("abc", root=tmp_path)
    assert_snapshot_identity(df)
    assert df.time.tolist() == ["09:30", "09:30"]
    assert df.vol_raw.equals(df.volume)
    assert df.snapshot_sha256.unique().tolist() == [sha256(path)]
    assert df.feed.unique().tolist() == ["eastmoney"]
    day = load_eastmoney("ABC", root=tmp_path, start="2026-11-02", end="2026-11-02")
    pd.testing.assert_frame_equal(day, df.tail(1).reset_index(drop=True))
    with pytest.raises(ValueError, match="no Eastmoney"):
        load_eastmoney("ABC", root=tmp_path, end="2026-10-29")
    with pytest.raises(ValueError, match="mixed snapshots"):
        run(pd.concat([df, load_bars().head(1)], ignore_index=True))
    for column in ("symbol", "interval"):
        mixed = df.copy()
        mixed.loc[1, column] = "other"
        with pytest.raises(ValueError, match=column):
            run(mixed)


@pytest.mark.parametrize("interval,stamp,date,clock,end", [
    ("60m", "2026-11-27T18:00Z", "2026-11-27", "12:30", "18:00"),
    ("60m", "2026-11-25T21:00Z", "2026-11-25", "15:30", "21:00"),
    ("1d", "1999-01-21T16:00Z", "1999-01-22", "09:30", "21:00"),
    ("1d", "2026-11-26T16:00Z", "2026-11-27", "09:30", "18:00"),
])
def test_short_hour_and_daily_midnight_labels(tmp_path, interval, stamp, date, clock, end):
    snapshot(tmp_path, interval, [stamp])
    df = load_eastmoney("ABC", interval, root=tmp_path)
    assert (df.date[0], df.time[0], df.session_last[0]) == (date, clock, True)
    assert df.snapshot_timestamp[0] == f"{date}T{end}:00+00:00"
    with pytest.raises(ValueError, match="15-minute"):
        run(df)


@pytest.mark.parametrize("stamps", [
    ["2026-11-26T14:35Z"], ["2026-11-27T18:05Z"], ["2026-11-25T14:34Z"],
    ["2026-11-25T14:30Z"], ["2026-11-25T14:35Z"] * 2,
    ["2026-11-25T14:40Z", "2026-11-25T14:35Z"],
])
def test_holidays_session_bounds_grid_and_order(tmp_path, stamps):
    snapshot(tmp_path, "5m", stamps)
    with pytest.raises(ValueError, match="XNYS|increasing"):
        load_eastmoney("ABC", "5m", root=tmp_path)


@pytest.mark.parametrize("column,value", [("volume", -1), ("high", float("inf")), ("low", 0),
                                          ("close", 102), ("volume", None)])
def test_invalid_ohlcv_is_rejected(tmp_path, column, value):
    path = snapshot(tmp_path, "1m", ["2026-11-25T14:31Z"])
    pd.read_csv(path).assign(**{column: value}).to_csv(path, index=False)
    with pytest.raises(ValueError, match="OHLCV"):
        load_eastmoney("ABC", root=tmp_path)


@pytest.mark.parametrize("minutes", [1, 5, 15])
def test_clock_horizons_and_next_open_execution(tmp_path, minutes):
    interval = f"{minutes}m"
    horizon = 15 // minutes
    signal = max(30 // minutes, 19)
    stamps = pd.date_range("2026-11-25T14:30Z", periods=signal + horizon + 2, freq=f"{minutes}min")[1:]
    path = snapshot(tmp_path, interval, stamps)
    data = pd.read_csv(path)
    data.loc[signal, ["close", "high", "volume"]] = [101, 101, 200]
    data.loc[signal + 1:, ["open", "high", "low", "close"]] = 102
    data.to_csv(path, index=False)
    bars = load_eastmoney("ABC", interval, root=tmp_path)
    assert_no_lookahead(lookahead_report(bars, [signal, signal + 1]))
    features = add_features(bars)
    assert features.mom15.first_valid_index() == horizon
    assert raw_signals(bars.iloc[:signal + 1]) == [(signal, 1)]
    book = run(bars)
    assert len(book) == 1
    trade = book.iloc[0]
    assert (trade.entry, trade.entry_idx, trade.exit_idx) == (102, signal + 1, signal + horizon)
    assert trade.reason_stop == "time"
    assert trade.net_stop == pytest.approx(-0.0006)
    assert report(bars)["stop_net_sum_pct_by_one_way_rate"] == {
        "0.03%": -0.06, "0.05%": -0.10, "0.10%": -0.20,
    }
    with pytest.raises(ValueError, match="contiguous"):
        run(bars.drop(index=2))
    if minutes > 1:
        with pytest.raises(ValueError, match="divisible"):
            run(bars, hold=14)


def test_cli_distinguishes_zero_trades_from_inspection(tmp_path, capsys):
    path = snapshot(tmp_path, "1m", ["2026-11-25T14:31Z"])
    main(["ABC", "--root", str(tmp_path)])
    result = json.loads(capsys.readouterr().out)
    assert result["sha256"] == sha256(path)
    assert result["trades"] == 0
    assert result["stop_net_sum_pct_by_one_way_rate"]["0.03%"] == 0
    snapshot(tmp_path, "1d", ["2026-11-24T16:00Z"])
    main(["ABC", "--root", str(tmp_path), "--interval", "1d"])
    daily = json.loads(capsys.readouterr().out)
    assert daily["mode"] == "inspect"
    assert "trades" not in daily
