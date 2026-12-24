"""Unit tests for the strict distilled-library ICT 2022 engine."""

from __future__ import annotations

import pandas as pd
import pytest

from engine.fangfangtu_patterns import CENT, SCALE, Bar
from engine.ict_2022_library import (
    VARIANTS,
    daily_bias,
    run_day,
    run_panel,
)


def _bar(o, h, l, c):
    return Bar(round(o * SCALE), round(h * SCALE), round(l * SCALE), round(c * SCALE))


def _mirror_bar(b: Bar, pivot: int = 200 * SCALE) -> Bar:
    return Bar(pivot - b.o, pivot - b.l, pivot - b.h, pivot - b.c)


def _bars_to_rows(bars: list[Bar]) -> pd.DataFrame:
    """Expand 5m Bars into a 390-minute regular-session DataFrame."""
    idx = pd.date_range("2024-05-01 09:30", periods=5 * len(bars), freq="1min")
    rows = []
    for b in bars:
        rows.append((b.o / SCALE, b.o / SCALE, b.o / SCALE, b.o / SCALE))
        rows.append((b.o / SCALE, b.h / SCALE, b.o / SCALE, b.h / SCALE))
        rows.append((b.h / SCALE, b.h / SCALE, b.l / SCALE, b.l / SCALE))
        rows.append((b.l / SCALE, b.c / SCALE, b.l / SCALE, b.c / SCALE))
        rows.append((b.c / SCALE, b.c / SCALE, b.c / SCALE, b.c / SCALE))
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)
    return df.assign(time=idx.strftime("%H:%M"))


def _make_bullish_session():
    """Synthetic session with PDL sweep -> confirmed 3-bar STH MSS -> FVG in discount -> fill -> 2R DOL."""
    # Bars 0..2 form confirmed STH at bar 1 (h=100.80)
    # Bar 3 sweeps PDL (100.00) down to 99.70
    # Bar 4 is c1 (h=100.20, l=99.80)
    # Bar 5 is displacement c2 closing strictly above STH 100.80 with body >= 50% (o=100.00, l=99.95, h=101.00, c=100.95)
    # Bar 6 is c3 with strict FVG (l=100.40 > c1.h=100.20) AND pushing dr_hi to 101.60
    #   dealing range = [99.70, 101.60], EQ = 100.65 -> entry 100.40 < 100.65 (discount!)
    #   stop = min(99.80, 99.95) - 0.02 = 99.78, risk = 0.62
    #   DOL target = PDH 102.00 -> (102.00 - 100.40) / 0.62 = 2.58R >= 2R!
    bars = [
        _bar(100.40, 100.60, 100.20, 100.50),  # 0
        _bar(100.50, 100.80, 100.40, 100.60),  # 1 -> confirmed STH = 100.80 at bar 2 close
        _bar(100.60, 100.70, 100.10, 100.20),  # 2
        _bar(100.20, 100.30, 99.70, 100.00),   # 3 -> sweeps PDL 100.00 (low 99.70)
        _bar(100.00, 100.20, 99.80, 100.05),   # 4 -> c1
        _bar(100.00, 101.00, 99.95, 100.95),   # 5 -> displacement c2 breaks STH 100.80
        _bar(100.95, 101.60, 100.40, 101.50),  # 6 -> c3 FVG [100.20, 100.40] in discount (< 100.65)
        # Bar 7 retraces to fill limit at 100.40 without hitting stop 99.78
        _bar(101.40, 101.45, 100.30, 100.80),  # 7 -> fill at 100.40
        # Bar 8 hits +1R (101.02) and stays below DOL 102.00
        _bar(100.80, 101.20, 100.70, 101.15),  # 8 -> partial_1r at 101.02
        # Bar 9 hits DOL 102.00
        _bar(101.15, 102.20, 101.10, 102.10),  # 9 -> target at 102.00
    ]
    while len(bars) < 78:
        bars.append(_bar(102.10, 102.15, 102.05, 102.10))
    return bars, [102 * SCALE], [100 * SCALE]


def test_daily_bias_neutral_on_conflict_and_directional_on_agreement():
    # Day 0..2 form daily swing high at day 1 (105), day 3 breaks above 105 with higher low -> +1
    bull_days = [
        dict(o=100 * SCALE, h=103 * SCALE, l=99 * SCALE, c=102 * SCALE),
        dict(o=102 * SCALE, h=105 * SCALE, l=101 * SCALE, c=104 * SCALE),
        dict(o=104 * SCALE, h=104 * SCALE, l=102 * SCALE, c=103 * SCALE),
        dict(o=103 * SCALE, h=107 * SCALE, l=102 * SCALE, c=106 * SCALE),
    ]
    bias, up_p, dn_p = daily_bias(bull_days)
    assert bias == 1
    assert 107 * SCALE in up_p and 102 * SCALE in dn_p

    # Day 4 breaks below day 3 low without breaking high -> daily IOF = -1 conflicts with MSS = +1 -> neutral 0
    conflict_days = bull_days + [
        dict(o=105 * SCALE, h=106 * SCALE, l=101 * SCALE, c=101 * SCALE),
    ]
    bias_c, _, _ = daily_bias(conflict_days)
    assert bias_c == 0


def test_strict_long_and_short_mirror_symmetry():
    bars_l, up_l, dn_l = _make_bullish_session()
    pivot = 200 * SCALE
    up_s = [pivot - x for x in dn_l]
    dn_s = [pivot - x for x in up_l]

    df_l = _bars_to_rows(bars_l)
    # Mirror the exact 1-minute tape around 200.0 so short high_first=False mirrors long high_first=True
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

    for variant in VARIANTS:
        tr_l, _, _ = run_day(df_l, 1, up_l, dn_l, variant)
        _, tr_s, _ = run_day(df_s, -1, up_s, dn_s, variant)  # alt_trades uses high_first=False
        assert len(tr_l) == 1 and len(tr_s) == 1
        assert tr_l[0]["side"] == "long" and tr_s[0]["side"] == "short"
        assert tr_l[0]["signal_bar"] == tr_s[0]["signal_bar"] == "10:00"
        assert tr_l[0]["reason"] == tr_s[0]["reason"] == "target"
        assert tr_l[0]["limit"] + tr_s[0]["limit"] == pytest.approx(200.0)
        assert tr_l[0]["initial_stop"] + tr_s[0]["initial_stop"] == pytest.approx(200.0)
        assert tr_l[0]["target"] + tr_s[0]["target"] == pytest.approx(200.0)
        assert tr_l[0]["entry"] + tr_s[0]["entry"] == pytest.approx(200.0)
        assert tr_l[0]["exit"] + tr_s[0]["exit"] == pytest.approx(200.0)
        assert tr_l[0]["target_r"] == pytest.approx(tr_s[0]["target_r"])


def test_partial_takes_moves_stop_to_breakeven_after_1r():
    bars, up_p, dn_p = _make_bullish_session()
    # Replace bar 9 so price drops back through entry 100.40 (above initial stop 99.78)
    bars[9] = _bar(101.10, 101.15, 100.10, 100.20)
    for k in range(10, 78):
        bars[k] = _bar(100.20, 100.25, 100.15, 100.20)
    df = _bars_to_rows(bars)

    tr_2r, _, _ = run_day(df, 1, up_p, dn_p, "ICT_LIB_2R")
    tr_part, _, _ = run_day(df, 1, up_p, dn_p, "ICT_LIB_PARTIAL")
    assert tr_2r[0]["reason"] == "session_close"
    assert tr_part[0]["reason"] == "breakeven"
    # Average exit of 50% at 1R (101.02) and 50% at BE (100.40) = 100.71
    assert tr_part[0]["exit"] == pytest.approx(100.71)


def test_order_cancelled_if_dol_taken_before_fill():
    bars, up_p, dn_p = _make_bullish_session()
    # Bar 7 rallies straight to DOL 102.00 without pulling back to 100.40, then bar 8 dips to 100.40
    bars[7] = _bar(101.50, 102.20, 101.40, 102.10)
    bars[8] = _bar(102.10, 102.10, 100.20, 100.50)
    df = _bars_to_rows(bars)

    tr, _, journal = run_day(df, 1, up_p, dn_p, "ICT_LIB_2R")
    assert len(tr) == 0
    assert len(journal) == 1 and journal[0]["status"] == "cancelled_dol_taken"


def test_am_sweep_does_not_pair_with_pm_mss():
    bars, up_p, dn_p = _make_bullish_session()
    # Keep sweep at bar 3 (AM), keep flat bars through bar 50, put MSS+FVG at bars 51..53 (PM)
    flat = [_bar(100.30, 100.50, 100.10, 100.30) for _ in range(47)]
    session = bars[:4] + flat + bars[4:7]
    while len(session) < 78:
        session.append(_bar(100.30, 100.50, 100.10, 100.30))
    df = _bars_to_rows(session)

    tr, _, journal = run_day(df, 1, up_p, dn_p, "ICT_LIB_1R")
    assert len(tr) == 0 and len(journal) == 0


@pytest.mark.parametrize("variant", VARIANTS)
def test_strict_causality_under_future_shock(variant):
    bars, up_p, dn_p = _make_bullish_session()
    df = _bars_to_rows(bars)
    base, _, _ = run_day(df, 1, up_p, dn_p, variant)
    assert len(base) == 1
    exit_m = df.time.tolist().index(base[0]["exit_time"])
    for shock in (140.0, 60.0):
        df_s = df.copy()
        for col in ("open", "high", "low", "close"):
            df_s.iloc[exit_m + 1 :, df_s.columns.get_loc(col)] = shock
        res, _, _ = run_day(df_s, 1, up_p, dn_p, variant)
        assert res == base


def test_run_panel_empty_and_single_variant(tmp_path, monkeypatch):
    idx = pd.date_range("2024-05-01 09:30", periods=390, freq="1min", tz="America/New_York")
    flat = pd.DataFrame(
        {"open": 100.0, "high": 100.1, "low": 99.9, "close": 100.0, "volume": 1000},
        index=idx,
    )
    cal = {"2024-05-01": idx}
    monkeypatch.setattr(
        "engine.ict_2022_library.load_panel",
        lambda p, c: (iter([(s, flat) for s in ("NVDA", "AAPL", "GOOGL")]), cal, {"mock": "sha"}),
    )
    out = tmp_path / "fresh_lib"
    summary, trades = run_panel("july", tmp_path, out, variants=("ICT_LIB_1R",))
    assert len(trades) == 0
    assert (out / "july_variants_summary.csv").exists()
    assert (out / "july_sha256.json").exists()
