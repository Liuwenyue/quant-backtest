"""Tests for higher-timeframe swing Brooks & ICT library: symmetry, gaps, causality."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from engine.swing_library import (
    simulate_brooks_swing,
    simulate_ict_swing,
    summarize_swing_portfolio,
)


def _make_daily_df(ohlc: list[tuple[float, float, float, float]], start="2020-01-02") -> pd.DataFrame:
    idx = pd.bdate_range(start, periods=len(ohlc))
    return pd.DataFrame(ohlc, index=idx, columns=["open", "high", "low", "close"])


def _mirror_df(df: pd.DataFrame, pivot: float = 300.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": pivot - df["open"],
            "high": pivot - df["low"],
            "low": pivot - df["high"],
            "close": pivot - df["close"],
        },
        index=df.index,
    )


def _synthetic_trend_pullback(n_bars: int = 160, seed: int = 7) -> pd.DataFrame:
    """Deterministic multi-month noisy trend with swings, pullbacks, and FVGs."""
    rng = np.random.default_rng(seed)
    price = 100.0
    rows = []
    for i in range(n_bars):
        drift = 0.35 if (i // 25) % 2 == 0 else -0.20
        o = price + rng.normal(0, 0.3)
        body = drift + rng.normal(0, 1.2)
        c = max(20.0, o + body)
        hi = max(o, c) + abs(rng.normal(0.5, 0.5))
        lo = max(10.0, min(o, c) - abs(rng.normal(0.5, 0.5)))
        rows.append((round(o, 2), round(hi, 2), round(lo, 2), round(c, 2)))
        price = c
    return _make_daily_df(rows)


def test_brooks_and_ict_swing_exact_mirror_symmetry():
    df = _synthetic_trend_pullback(220, seed=42)
    mir = _mirror_df(df, pivot=500.0)

    for variant in ("BROOKS_SWING_2R", "BROOKS_SWING_RUNNER"):
        t_orig = simulate_brooks_swing(df, "SYM", "1d", variant, cost_per_side=0.0)
        t_mir = simulate_brooks_swing(mir, "SYM", "1d", variant, cost_per_side=0.0)
        assert len(t_orig) == len(t_mir), f"mirror count mismatch for {variant}"
        for a, b in zip(t_orig, t_mir):
            assert a["side"] != b["side"]
            assert a["entry_time"] == b["entry_time"]
            assert a["exit_time"] == b["exit_time"]
            assert a["reason"] == b["reason"]
            assert pytest.approx(a["r_mult"], abs=1e-4) == b["r_mult"]

    for variant in ("ICT_SWING_1R", "ICT_SWING_2R", "ICT_SWING_RUNNER"):
        t_orig = simulate_ict_swing(df, "SYM", "1d", variant, cost_per_side=0.0)
        t_mir = simulate_ict_swing(mir, "SYM", "1d", variant, cost_per_side=0.0)
        assert len(t_orig) == len(t_mir), f"mirror count mismatch for {variant}"
        for a, b in zip(t_orig, t_mir):
            assert a["side"] != b["side"]
            assert a["entry_time"] == b["entry_time"]
            assert a["exit_time"] == b["exit_time"]
            assert a["reason"] == b["reason"]
            assert pytest.approx(a["r_mult"], abs=1e-4) == b["r_mult"]


def test_swing_engines_future_shock_causality():
    df = _synthetic_trend_pullback(200, seed=13)
    cut = 120
    shocked = df.copy()
    # Violently shock every bar strictly after index `cut`
    shocked.iloc[cut + 1 :, :] = shocked.iloc[cut + 1 :, :] * 1.4 + 25.0
    cut_ts = str(df.index[cut])

    for fn, variant in (
        (simulate_brooks_swing, "BROOKS_SWING_RUNNER"),
        (simulate_brooks_swing, "BROOKS_SWING_2R"),
        (simulate_ict_swing, "ICT_SWING_1R"),
        (simulate_ict_swing, "ICT_SWING_RUNNER"),
    ):
        base = fn(df, "SYM", "1d", variant)
        alt = fn(shocked, "SYM", "1d", variant)
        base_before = [t for t in base if t["exit_time"] <= cut_ts]
        alt_before = [t for t in alt if t["exit_time"] <= cut_ts]
        assert base_before == alt_before, f"future leak in {variant}"
        # Also verify entries before cut match identically
        base_entries = [(t["entry_time"], t["side"], t["entry"], t["initial_stop"]) for t in base if t["entry_time"] <= cut_ts]
        alt_entries = [(t["entry_time"], t["side"], t["entry"], t["initial_stop"]) for t in alt if t["entry_time"] <= cut_ts]
        assert base_entries == alt_entries, f"entry future leak in {variant}"


def test_swing_portfolio_respects_slots_and_no_leverage():
    trades = pd.DataFrame(
        [
            dict(
                version="BROOKS_SWING_RUNNER", symbol="SPY",
                entry_time="2023-01-05 00:00:00", exit_time="2023-01-20 00:00:00",
                entry_date="2023-01-05", exit_date="2023-01-20",
                entry=100.0, initial_stop=95.0, raw_gross=0.10, r_mult=2.0,
                ambiguous=0, bars_held=10,
            ),
            dict(
                version="BROOKS_SWING_RUNNER", symbol="QQQ",
                entry_time="2023-01-10 00:00:00", exit_time="2023-01-25 00:00:00",
                entry_date="2023-01-10", exit_date="2023-01-25",
                entry=100.0, initial_stop=95.0, raw_gross=0.05, r_mult=1.0,
                ambiguous=0, bars_held=10,
            ),
            dict(
                version="BROOKS_SWING_RUNNER", symbol="IWM",
                entry_time="2023-01-21 00:00:00", exit_time="2023-01-30 00:00:00",
                entry_date="2023-01-21", exit_date="2023-01-30",
                entry=100.0, initial_stop=95.0, raw_gross=-0.05, r_mult=-1.0,
                ambiguous=0, bars_held=6,
            ),
        ]
    )
    # max_slots=1 -> SPY taken (Jan 5..20), QQQ skipped (Jan 10 overlaps SPY), IWM taken (Jan 21 > Jan 20)
    res = summarize_swing_portfolio(
        trades, "2023-01-02", "2023-02-01",
        max_slots=1, risk_per_trade=0.01, max_gross=1.0, cost_per_side=0.0003,
    )
    assert res["taken"] == 2
    assert res["skipped"] == 1
    assert res["wins"] == 1
    # Each trade stop_pct = 5%, risk = 1% -> notional = 0.01 / 0.05 = 0.20 (<= 1.0)
    r1 = (0.10 - 0.0006) * 0.20
    r2 = (-0.05 - 0.0006) * 0.20
    expected = (1 + r1) * (1 + r2) - 1
    assert pytest.approx(res["total_net"], abs=1e-12) == expected


def test_swing_gap_open_and_split_reset():
    # Build a synthetic series with a 10:1 overnight split drop (100 -> 10)
    # and verify no bogus short profit or corrupted prices appear.
    rows = [(100.0 + i * 0.5, 101.0 + i * 0.5, 99.5 + i * 0.5, 100.4 + i * 0.5) for i in range(40)]
    rows += [(12.0 + i * 0.1, 12.2 + i * 0.1, 11.8 + i * 0.1, 12.1 + i * 0.1) for i in range(40)]
    df = _make_daily_df(rows)
    for fn, v in (
        (simulate_brooks_swing, "BROOKS_SWING_RUNNER"),
        (simulate_ict_swing, "ICT_SWING_1R"),
    ):
        tr = fn(df, "SPLIT", "1d", v)
        for t in tr:
            assert abs(t["raw_gross"]) < 0.5, f"unhandled split jump in {v}: {t}"

