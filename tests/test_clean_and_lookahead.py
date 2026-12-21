"""The same-day median cap looks ahead. The expanding cap does not."""

import numpy as np
import pandas as pd

from engine.backtest import add_features
from engine.fills import walk_exit
from engine.clean import causal_expanding_cap, flag_revert_spikes, prepare_prices, same_day_median_cap
from engine.data import BARS_V3, ROOT, TRADES_NO_BLACKOUT, load_bars


def test_stored_cap_is_the_full_session_median():
    bars = load_bars(BARS_V3)
    rebuilt = same_day_median_cap(bars["vol_raw"], bars["date"])
    assert np.allclose(rebuilt, bars["volume"])
    assert int((bars["vol_raw"] > bars["vol_cap"]).sum()) == 336


def test_same_day_cap_uses_bars_that_have_not_printed_yet():
    bars = load_bars(BARS_V3)
    day = bars[bars["date"] == bars["date"].iloc[0]].copy()
    morning = day[day["time"] < "11:00"]
    full = same_day_median_cap(day["vol_raw"], day["date"])
    prefix = same_day_median_cap(morning["vol_raw"], morning["date"])
    # The cap on the first morning bar changes once the afternoon is included.
    assert not np.isclose(full.iloc[0], prefix.iloc[0])
    causal_day = causal_expanding_cap(day["vol_raw"], day["date"])
    causal_morning = causal_expanding_cap(morning["vol_raw"], morning["date"])
    assert np.allclose(causal_day.iloc[: len(morning)].to_numpy(), causal_morning.to_numpy())


def test_official_signals_are_mostly_before_the_median_is_knowable():
    bars = load_bars(BARS_V3)
    trades = pd.read_csv(ROOT / TRADES_NO_BLACKOUT)
    morning = ((trades["signal_time"] >= "10:00") & (trades["signal_time"] < "11:00")).sum()
    assert (morning, len(trades)) == (39, 56)
    merged = trades.merge(bars, left_on=["date", "signal_time"], right_on=["date", "time"])
    full = bars.groupby("date")["vol_raw"].median()
    exp = bars.groupby("date")["vol_raw"].expanding().median().reset_index(level=0, drop=True)
    bars = bars.copy()
    bars["exp_med"] = exp
    merged = trades.merge(bars, left_on=["date", "signal_time"], right_on=["date", "time"])
    assert (merged["exp_med"] != merged["date"].map(full)).all()
    causal = np.minimum(merged["vol_raw"], 5 * merged["exp_med"])
    stored = np.minimum(merged["vol_raw"], merged["vol_cap"])
    assert int((causal != stored).sum()) == 18


def test_spike_on_2026_11_10_is_isolated_and_not_the_next_bar():
    bars = load_bars()
    flags = flag_revert_spikes(bars)
    hit = bars.loc[flags, ["date", "time", "close"]]
    assert list(zip(hit["date"], hit["time"])) == [("2026-11-10", "13:00")]
    # Slice retains nonzero index labels. A different following open changes
    # the retrospective audit but cannot change features or a standing stop.
    day = bars[bars["date"] == "2026-11-10"].copy()
    prefix = day[day["time"] <= "13:00"]
    day.loc[day["time"] == "13:01", "open"] = 178.0
    assert not flag_revert_spikes(day).any()
    for sample in (prefix, day):
        featured = add_features(sample)
        row = featured.iloc[len(prefix) - 1]
        assert row["isolated_spike"]
        assert row["typ"] == row["open"]
        assert row["exec_close"] == row["close"] > 178
        idx, _, reason = walk_exit(featured, len(prefix) - 1, -1, "2026-11-10", "stop")
        assert (idx, reason) == (len(prefix) - 1, "stop")


def test_mixed_feeds_are_refused():
    bars = load_bars().head(4).copy()
    bars.loc[bars.index[:2], "feed"] = "yahoo"
    bars.loc[bars.index[2:], "feed"] = "iex"
    try:
        prepare_prices(bars)
    except ValueError as exc:
        assert "mixed feeds" in str(exc)
    else:
        raise AssertionError("mixed Yahoo and IEX volume should be refused")
