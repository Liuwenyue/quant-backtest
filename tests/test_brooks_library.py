"""Unit tests for the strict Al Brooks courseware-only engine."""

from __future__ import annotations

import pandas as pd
import pytest

from engine.brooks_library import (
    VARIANTS,
    CrossSessionState,
    run_day,
    run_panel,
)
from engine.fangfangtu_patterns import SCALE, Bar


def _bar(o, h, l, c):
    return Bar(round(o * SCALE), round(h * SCALE), round(l * SCALE), round(c * SCALE))


def _bars_to_rows(bars: list[Bar]) -> pd.DataFrame:
    idx = pd.date_range("2024-05-01 09:30", periods=5 * len(bars), freq="1min")
    rows = []
    for b in bars:
        rows.append((b.o / SCALE, b.o / SCALE, b.o / SCALE, b.o / SCALE))
        rows.append((b.o / SCALE, b.h / SCALE, b.o / SCALE, b.h / SCALE))
        rows.append((b.h / SCALE, b.h / SCALE, b.l / SCALE, b.l / SCALE))
        rows.append((b.l / SCALE, b.c / SCALE, b.l / SCALE, b.c / SCALE))
        rows.append((b.c / SCALE, b.c / SCALE, b.c / SCALE, b.c / SCALE))
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx).assign(
        time=idx.strftime("%H:%M")
    )


def _make_bullish_h2_session():
    """Synthetic session with bull Always In -> 2-leg H2 pullback touching EMA20 & >=50% -> fill -> 2R+ run."""
    state = CrossSessionState(
        ema5=100.80 * SCALE,
        ema60=99.00 * SCALE,
        h1_buf=[],
        ai_bias=0,
        contrary_ema=0,
        recent_bars=[
            _bar(99.80, 100.20, 99.70, 100.00),
            _bar(100.00, 100.60, 99.90, 100.30),  # confirmed STH = 100.60
            _bar(100.30, 100.40, 100.00, 100.20),
        ],
        last_sth=round(100.60 * SCALE),
        last_stl=round(99.70 * SCALE),
        pdh=round(110.00 * SCALE),
        pdl=round(95.00 * SCALE),
    )
    bars = [
        # Bars 0-1: 2 strong bull closes above STH 100.60 & EMA5 -> establishes Always In +1 (pb_origin=99.70)
        _bar(100.20, 101.40, 100.15, 101.35),  # 0
        _bar(101.35, 102.40, 101.30, 102.35),  # 1 -> ai_bias=+1
        # Bar 2: surges to 104.00 establishing wide session range [100.15, 104.00], pb_peak=104.00, mid_leg=101.85
        _bar(102.35, 104.00, 102.30, 103.80),  # 2
        # Bar 3: leg 1 down
        _bar(103.50, 103.50, 102.00, 102.10),  # 3 -> pb_legs=1
        # Bar 4: H1 attempt up (high 103.60 > prev high 103.50, < pb_peak 104.00)
        _bar(102.10, 103.60, 102.05, 102.40),  # 4 -> pb_falling=False
        # Bar 5: leg 2 down touching EMA5 (~101.2) & <= mid_leg (101.85), outside top third (<=102.7),
        # strong bull signal bar closing > EMA5! trig=101.81, stop=100.79, risk=1.02 -> 2R=103.85 <= 104.00
        _bar(101.20, 101.80, 100.80, 101.75),  # 5 -> H2 signal!
        # Bar 6: triggers buy stop at 101.81 and closes strongly
        _bar(101.75, 102.80, 101.70, 102.75),  # 6 -> fill at 101.81
        # Bar 7: second strong trend bar -> actual_risk tightens stop
        _bar(102.75, 103.60, 102.70, 103.55),  # 7
        # Bar 8: crosses 2R target (103.85) and keeps trending to 105.00
        _bar(103.55, 105.10, 103.50, 105.00),  # 8 -> 2R hit (103.85)
    ]
    while len(bars) < 78:
        bars.append(_bar(105.00, 105.05, 104.95, 105.00))
    return bars, state


def test_long_and_short_mirror_symmetry():
    bars_l, st_l = _make_bullish_h2_session()
    pivot = 200 * SCALE
    df_l = _bars_to_rows(bars_l)
    df_s = pd.DataFrame(
        {
            "open": 200.0 - df_l["open"],
            "high": 200.0 - df_l["low"],
            "low": 200.0 - df_l["high"],
            "close": 200.0 - df_l["close"],
            "time": df_l["time"],
        },
        index=df_l.index,
    )
    st_s = CrossSessionState(
        ema5=pivot - st_l.ema5,
        ema60=pivot - st_l.ema60,
        h1_buf=[],
        ai_bias=0,
        contrary_ema=0,
        recent_bars=[
            Bar(pivot - b.o, pivot - b.l, pivot - b.h, pivot - b.c)
            for b in st_l.recent_bars
        ],
        last_sth=pivot - st_l.last_stl,
        last_stl=pivot - st_l.last_sth,
        pdh=pivot - st_l.pdl,
        pdl=pivot - st_l.pdh,
    )

    for variant in VARIANTS:
        tr_l, _, _, _ = run_day(df_l, st_l, variant)
        _, tr_s, _, _ = run_day(df_s, st_s, variant)  # high_first=False mirrors high_first=True
        assert len(tr_l) == 1 and len(tr_s) == 1
        assert tr_l[0]["side"] == "long" and tr_s[0]["side"] == "short"
        assert tr_l[0]["signal_bar"] == tr_s[0]["signal_bar"]
        assert tr_l[0]["reason"] == tr_s[0]["reason"]
        assert tr_l[0]["trigger"] + tr_s[0]["trigger"] == pytest.approx(200.0)
        assert tr_l[0]["initial_stop"] + tr_s[0]["initial_stop"] == pytest.approx(200.0)
        assert tr_l[0]["entry"] + tr_s[0]["entry"] == pytest.approx(200.0)
        assert tr_l[0]["exit"] + tr_s[0]["exit"] == pytest.approx(200.0)


def test_continuous_ema_carries_across_sessions():
    bars, state = _make_bullish_h2_session()
    df = _bars_to_rows(bars)
    _, _, _, next_state = run_day(df, state, "BROOKS_RUNNER")
    assert next_state.ema5 is not None and next_state.ema5 > state.ema5
    assert next_state.ema60 is not None and next_state.ema60 > state.ema60
    assert next_state.pdh == max(b.h for b in bars)
    assert next_state.pdl == min(b.l for b in bars)


def test_runner_beats_2r_cap_on_trend_and_exits_on_premise_invalidation():
    bars, state = _make_bullish_h2_session()
    # Push price higher on bars 8-10 so EMA5 rises above ~103.0, then print 2 strong bear bars
    # closing below EMA5 while staying strictly above actual_risk (101.69) -> triggers premise_invalid at bar 13 open
    bars[8] = _bar(103.55, 106.00, 103.50, 105.90)
    bars[9] = _bar(105.90, 106.80, 105.80, 106.70)
    bars[10] = _bar(106.70, 107.20, 106.60, 107.10)
    bars[11] = _bar(107.00, 107.05, 102.30, 102.40)
    bars[12] = _bar(102.40, 102.45, 101.85, 101.90)
    bars[13] = _bar(101.95, 102.00, 101.90, 101.95)
    for k in range(14, 78):
        bars[k] = _bar(101.95, 102.00, 101.90, 101.95)
    df = _bars_to_rows(bars)

    tr_2r, _, _, _ = run_day(df, state, "BROOKS_2R_PURE")
    tr_run, _, _, _ = run_day(df, state, "BROOKS_RUNNER")
    assert tr_2r[0]["reason"] == "target_2r"
    assert tr_run[0]["reason"] == "premise_invalid"
    assert tr_run[0]["exit_time"] == "10:35"  # bar 13 open


def test_obstacle_room_rejects_blocked_2r():
    bars, state = _make_bullish_h2_session()
    # Put PDH right overhead at 102.00 (< 2R room from trigger 101.61) -> must reject
    state.pdh = round(102.00 * SCALE)
    df = _bars_to_rows(bars)
    tr, _, journal, _ = run_day(df, state, "BROOKS_RUNNER")
    assert len(tr) == 0 and len(journal) == 0


@pytest.mark.parametrize("variant", VARIANTS)
def test_strict_causality_under_future_shock(variant):
    bars, state = _make_bullish_h2_session()
    # Force early stop exit on bar 7 so exit_m < end of session
    bars[7] = _bar(102.20, 102.20, 100.50, 100.60)
    df = _bars_to_rows(bars)
    base, _, _, _ = run_day(df, state, variant)
    assert len(base) == 1 and base[0]["reason"] == "stop"
    exit_m = df.time.tolist().index(base[0]["exit_time"])
    for shock in (150.0, 50.0):
        df_s = df.copy()
        for col in ("open", "high", "low", "close"):
            df_s.iloc[exit_m + 1 :, df_s.columns.get_loc(col)] = shock
        res, _, _, _ = run_day(df_s, state, variant)
        assert res == base


def test_run_panel_fresh_dir_and_empty_trades(tmp_path, monkeypatch):
    idx = pd.date_range("2024-05-01 09:30", periods=390, freq="1min", tz="America/New_York")
    flat = pd.DataFrame(
        {"open": 100.0, "high": 100.1, "low": 99.9, "close": 100.0, "volume": 1000},
        index=idx,
    )
    cal = {"2024-05-01": idx}
    monkeypatch.setattr(
        "engine.brooks_library.load_panel",
        lambda p, c: (iter([(s, flat) for s in ("NVDA", "AAPL", "GOOGL")]), cal, {"mock": "sha"}),
    )
    out = tmp_path / "fresh_brooks"
    summary, trades = run_panel("july", tmp_path, out, variants=("BROOKS_RUNNER",))
    assert len(trades) == 0
    assert (out / "july_variants_summary.csv").exists()
    assert (out / "july_sha256.json").exists()
