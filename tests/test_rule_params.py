"""Optional rule parameters stay on the locked book unless the caller overrides them.

These tests do not search the bundled sample for a stop, take-profit, hold,
threshold, volume-cap multiple, or cap mode. The two cap modes are the ones
already in the engine: the official same-session median, and the causal
expanding median. The expanding result is not a new baseline.
"""

import numpy as np
import pandas as pd
import pytest

from engine.backtest import add_features, rerun_cap_modes as rerun_corrected
from engine.backtest import run
from engine.clean import capped_volume
from engine.constants import (
    CAP_MULTIPLE,
    HOLD_BARS,
    ORIGINAL_BLACKOUT,
    STOP,
    TARGET,
    THRESH_FLOOR,
)
from engine.data import BARS_V3, ROOT, TRADES_BLACKOUT, TRADES_NO_BLACKOUT, load_bars, load_trades
from engine.diagnostics import cap_diagnostics
from engine.legacy import rerun_cap_modes, run_close_stops
from engine.params import CAP_EXPANDING, CAP_SAME_SESSION, RuleParams

LOCKED = dict(
    stop=STOP,
    target=TARGET,
    hold=HOLD_BARS,
    threshold=THRESH_FLOOR,
    cap_multiple=CAP_MULTIPLE,
)


def _v3_bars() -> pd.DataFrame:
    bars = pd.read_csv(ROOT / BARS_V3)
    bars["date"] = bars["date"].astype(str)
    return bars


def _clocks(n: int, start: str = "10:00") -> list[str]:
    hour, minute = (int(part) for part in start.split(":"))
    base = hour * 60 + minute
    clocks = []
    for i in range(n):
        hh, mm = divmod(base + i, 60)
        clocks.append(f"{hh:02d}:{mm:02d}")
    return clocks


def _stored_signal_frame() -> pd.DataFrame:
    """One constructed long. Columns are already on the frame, so cap mode stays unset."""
    n = 50
    close = [100.0] * n
    open_ = [100.0] * n
    close[27] = 99.4
    open_[27] = 99.4
    close[28] = 101.2
    frame = pd.DataFrame(
        {
            "open": open_,
            "high": [101.2] * n,
            "low": [99.0] * n,
            "close": close,
            "date": ["2026-01-02"] * n,
            "time": _clocks(n),
            "volume": [10.0] * n,
            "mom15": [0.0] * n,
            "thresh": [0.01] * n,
            "vwap": [101.0] * n,
            "vol_sma20": [100.0] * n,
            "atr_pct": [0.002] * n,
        }
    )
    frame.loc[25, ["mom15", "vwap", "volume", "close"]] = [0.02, 99.0, 200.0, 100.0]
    return frame


def test_defaults_reproduce_the_locked_official_book():
    bars = _v3_bars()
    plain = run_close_stops(bars)
    blocked = run_close_stops(bars, set(ORIGINAL_BLACKOUT))
    plain_file = load_trades(TRADES_NO_BLACKOUT)
    blocked_file = load_trades(TRADES_BLACKOUT)
    assert len(plain) == 56
    assert plain["net_pct"].sum() == pytest.approx(0.034)
    assert round(float(plain["net_pct"].sum()), 2) == 0.03
    assert len(blocked) == 38
    assert blocked["net_pct"].sum() == pytest.approx(0.369)
    assert round(float(blocked["net_pct"].sum()), 2) == 0.37
    for got, ref in ((plain, plain_file), (blocked, blocked_file)):
        assert list(got["signal_time"]) == list(ref["signal_time"])
        assert list(got["side"]) == list(ref["side"])
        assert list(got["reason"]) == list(ref["reason"])
        assert list(got["net_pct"]) == list(ref["net_pct"])


def test_explicit_locked_values_match_the_no_argument_path():
    bars = _v3_bars()
    plain = run_close_stops(bars)
    blocked = run_close_stops(bars, set(ORIGINAL_BLACKOUT))
    explicit = run_close_stops(bars, **LOCKED, cap_mode=CAP_SAME_SESSION)
    explicit_blocked = run_close_stops(bars, set(ORIGINAL_BLACKOUT), **LOCKED, cap_mode=CAP_SAME_SESSION)
    omitted_mode = run_close_stops(bars, **LOCKED)
    via_rules = run_close_stops(bars, rules=RuleParams(**LOCKED, cap_mode=CAP_SAME_SESSION))
    for got in (explicit, omitted_mode, via_rules):
        assert list(got["signal_time"]) == list(plain["signal_time"])
        assert list(got["side"]) == list(plain["side"])
        assert list(got["reason"]) == list(plain["reason"])
        assert list(got["net_pct"]) == list(plain["net_pct"])
    assert list(explicit_blocked["net_pct"]) == list(blocked["net_pct"])
    assert explicit_blocked["net_pct"].sum() == pytest.approx(0.369)

    sample = load_bars()
    corrected = run(sample)
    again = run(sample, **LOCKED, cap_mode=CAP_EXPANDING)
    via_object = run(sample, rules=RuleParams())
    via_locked = run(sample, rules=RuleParams(**LOCKED, cap_mode=CAP_EXPANDING))
    for got in (again, via_object, via_locked):
        assert list(got["signal_time"]) == list(corrected["signal_time"])
        assert list(got["net_stop"]) == list(corrected["net_stop"])
        assert list(got["net_close"]) == list(corrected["net_close"])
    assert len(corrected) == 55
    assert round(100 * corrected["net_stop"].sum(), 4) == 3.1896


def test_two_cap_modes_rerun_the_same_bars_without_causal_lookahead():
    raw = load_bars("NVDA_v2_expanded_bars.csv")
    books = rerun_cap_modes(raw, **LOCKED)
    official = load_trades(TRADES_NO_BLACKOUT)
    same = books[CAP_SAME_SESSION]
    expanding = books[CAP_EXPANDING]
    assert set(books) == {CAP_SAME_SESSION, CAP_EXPANDING}
    assert len(same) == 56
    assert same["net_pct"].sum() == pytest.approx(0.034)
    assert round(float(same["net_pct"].sum()), 2) == 0.03
    assert list(same["signal_time"]) == list(official["signal_time"])
    assert list(same["side"]) == list(official["side"])
    assert list(same["reason"]) == list(official["reason"])
    assert list(same["net_pct"]) == list(official["net_pct"])

    diagnostic = cap_diagnostics(raw)["expanding"]
    assert list(expanding["signal_time"]) == list(diagnostic["signal_time"])
    assert list(expanding["net_pct"]) == list(diagnostic["net_pct"])
    # The causal rerun is the existing diagnostic. It does not replace +0.03%.
    assert round(float(expanding["net_pct"].sum()), 2) != 0.03
    assert len(expanding) != len(same) or list(expanding["signal_time"]) != list(same["signal_time"])

    first = str(raw["date"].iloc[0])
    morning_end = int(raw.index[(raw["date"] == first) & (raw["time"] < "11:00")].max())
    prefix = raw.iloc[: morning_end + 1]
    full_exp = capped_volume(raw["vol_raw"], raw["date"], CAP_MULTIPLE, CAP_EXPANDING)
    prefix_exp = capped_volume(prefix["vol_raw"], prefix["date"], CAP_MULTIPLE, CAP_EXPANDING)
    assert np.allclose(full_exp.iloc[: len(prefix)].to_numpy(), prefix_exp.to_numpy())
    full_same = capped_volume(raw["vol_raw"], raw["date"], CAP_MULTIPLE, CAP_SAME_SESSION)
    prefix_same = capped_volume(prefix["vol_raw"], prefix["date"], CAP_MULTIPLE, CAP_SAME_SESSION)
    assert not np.allclose(full_same.iloc[: len(prefix)].to_numpy(), prefix_same.to_numpy())

    full_features = add_features(raw, cap_mode=CAP_EXPANDING)
    prefix_features = add_features(prefix, cap_mode=CAP_EXPANDING)
    assert np.allclose(
        full_features["vol_signal"].iloc[: len(prefix)].to_numpy(),
        prefix_features["vol_signal"].to_numpy(),
    )
    full_session = add_features(raw, cap_mode=CAP_SAME_SESSION)
    prefix_session = add_features(prefix, cap_mode=CAP_SAME_SESSION)
    assert not np.allclose(
        full_session["vol_signal"].iloc[: len(prefix)].to_numpy(),
        prefix_session["vol_signal"].to_numpy(),
    )

    cut = int(expanding["exit_idx"].iloc[0])
    short = raw.iloc[: cut + 1]
    short_book = run_close_stops(short, cap_mode=CAP_EXPANDING, **LOCKED)
    assert list(short_book["signal_time"]) == [expanding["signal_time"].iloc[0]]
    assert list(short_book["side"]) == [expanding["side"].iloc[0]]
    assert list(short_book["net_pct"]) == [expanding["net_pct"].iloc[0]]

    sample = load_bars()
    corrected = rerun_corrected(sample, **LOCKED)
    base = run(sample)
    assert list(corrected[CAP_EXPANDING]["signal_time"]) == list(base["signal_time"])
    assert list(corrected[CAP_EXPANDING]["net_stop"]) == list(base["net_stop"])
    assert np.allclose(
        add_features(sample)["vol_signal"].to_numpy(),
        add_features(sample)["vol_causal"].to_numpy(),
    )


def test_stop_target_hold_and_threshold_change_a_constructed_trade_only():
    frame = _stored_signal_frame()
    base = run_close_stops(frame)
    assert list(base["reason"]) == ["stop"]
    assert list(base["exit"]) == [99.4]
    wide_stop = run_close_stops(frame, stop=0.02)
    assert list(wide_stop["reason"]) == ["target"]
    wider_target = run_close_stops(frame, stop=0.02, target=0.02)
    assert list(wider_target["reason"]) == ["time"]
    short_hold = run_close_stops(frame, stop=0.02, target=0.02, hold=2)
    assert int(short_hold["exit_idx"].iloc[0]) < int(wider_target["exit_idx"].iloc[0])
    # 1.5 × atr_pct is 0.003, so a 0.03 floor sits above the constructed 0.02 momentum.
    assert run_close_stops(frame, threshold=0.03).empty
    tight = capped_volume(pd.Series([1.0, 100.0, 1.0]), pd.Series(["d", "d", "d"]), 1.0, CAP_EXPANDING)
    wide = capped_volume(pd.Series([1.0, 100.0, 1.0]), pd.Series(["d", "d", "d"]), CAP_MULTIPLE, CAP_EXPANDING)
    assert tight.iloc[1] < wide.iloc[1]


def test_bad_rule_values_raise_and_borrow_stays_out():
    bars = _v3_bars()
    with pytest.raises(ValueError, match="cap_mode"):
        run_close_stops(bars, cap_mode="prior_day")
    with pytest.raises(ValueError, match="stop"):
        run_close_stops(bars, stop=0)
    with pytest.raises(ValueError, match="hold"):
        run_close_stops(bars, hold=0)
    with pytest.raises(ValueError, match="cap_multiple"):
        run(load_bars(), cap_multiple=-5)
    with pytest.raises(TypeError):
        run(load_bars(), borrow_annual=0.01)
