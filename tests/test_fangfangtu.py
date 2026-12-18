"""Causal levels, fills, session boundaries and frozen-sample checks."""

import pandas as pd
import pytest

from engine.data import load_bars
from engine.fangfangtu import FIELDS, SOURCES, metrics, replay_day, run, triggers


def flat_day(n=60):
    times = pd.date_range("2026-11-02 09:30", periods=n, freq="min")
    return pd.DataFrame(
        {"time": times.strftime("%H:%M"), "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0}
    )


def test_completed_window_stays_frozen_and_future_bars_do_not_change_signals():
    bars = flat_day()
    bars.loc[50, "high"] = 12.003
    events = list(triggers(bars))
    assert events[0] == (50, 110100, 89900, True, False)
    assert events[4][1] == 110100
    assert events[5][1] == 120100
    for cut in range(50, 61):
        assert list(triggers(bars.iloc[:cut])) == events[: cut - 50]
    assert replay_day("sample", flat_day()) == ([], 0)


def test_gap_skip_same_side_reverse_and_pay_two_round_trips():
    bars = flat_day()
    bars.loc[50, ["open", "high", "low"]] = [11.5, 12.0, 10.0]
    bars.loc[51, "high"] = 11.8
    bars.loc[52, ["open", "low"]] = [8.5, 8.0]
    records, ambiguous = replay_day("sample", bars)
    trades = pd.DataFrame(records, columns=FIELDS)
    assert not ambiguous
    assert trades.side.tolist() == ["long", "short"]
    assert trades.entry_stop.tolist() == [11.01, 8.99]
    assert trades.entry.tolist() == [11.5, 8.5]
    assert trades.exit.tolist() == [8.5, 10.0]
    assert trades.reason.tolist() == ["reverse", "session_close"]
    assert trades.exit_time.iat[0] == trades.entry_time.iat[1] == "10:22"
    assert (trades.gross - trades.net).sum() == pytest.approx(4 * 0.0003)
    assert (trades.net_tick < trades.net).all()


def test_two_sided_minute_replays_both_orders_and_respects_open():
    bars = flat_day(51)
    bars.loc[50, ["high", "low"]] = [12.0, 8.0]
    for flag, first in [(True, "long"), (False, "short")]:
        deals, count = replay_day("sample", bars, high_first=flag)
        assert count == 1 and len(deals) == 2 and deals[0][1] == first
    bars.loc[50, "open"] = 8.2
    deals, count = replay_day("sample", bars, high_first=True)
    assert count == 0 and deals[0][1] == "short" and deals[0][3] == 8.2


def test_grid_and_identity():
    bars = load_bars().iloc[:390].copy()
    with pytest.raises(ValueError, match="incomplete"):
        run(bars.drop(index=9))
    with pytest.raises(ValueError, match="duplicate"):
        run(pd.concat([bars.iloc[:1], bars]))
    bars.loc[1, "snapshot_sha256"] = "wrong"
    with pytest.raises(ValueError, match="mixed"):
        run(bars)


@pytest.mark.parametrize(
    "symbol,count,wins,total,days",
    [
        ("NVDA", 81, 33, 0.06862859252408, 19),
        ("AAOI", 33, 14, 0.02246556905961, 8),
    ],
)
def test_bundled_replay(symbol, count, wins, total, days):
    trades, sessions = run(load_bars(SOURCES[symbol]))
    stats = metrics(trades)
    assert len(sessions) == days and sessions.ambiguous.sum() == 0
    assert len(trades) == count and stats["wins"] == wins
    assert stats["net"] == pytest.approx(total)
    assert sessions.net.sum() == pytest.approx(total)
    assert stats["tick_without_best"] < 0
    assert trades.entry_time.min() >= "10:20"
    assert trades.exit_time.iat[-1] == "12:59"
    assert (trades.reason == "session_close").sum() == days
