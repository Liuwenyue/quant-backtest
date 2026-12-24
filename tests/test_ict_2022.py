"""Unit tests for the standalone ICT 2022 Model engine (engine/ict_2022.py)."""

from __future__ import annotations

import pandas as pd
import pytest

from engine.fangfangtu_management import fee_breakeven
from engine.fangfangtu_patterns import CENT, SCALE, Bar, outside
from engine.fangfangtu_v10 import session_ema
from engine.ict_2022 import (
    RISK_FLOOR,
    execute,
    find_setup,
    run_day,
    run_panel,
)


def _bar(o, h, l, c):
    return Bar(round(o * SCALE), round(h * SCALE), round(l * SCALE), round(c * SCALE))


def _mirror_bar(b: Bar, pivot: int = 200 * SCALE) -> Bar:
    return Bar(pivot - b.o, pivot - b.l, pivot - b.h, pivot - b.c)


def _session_times(n_bars: int = 78) -> list[str]:
    idx = pd.date_range("2024-05-01 09:30", periods=5 * n_bars, freq="1min")
    return idx.strftime("%H:%M").tolist()


def _bars_to_tape(bars: list[Bar]) -> list[list[int]]:
    """Expand each 5-min Bar into five 1-min [o, h, l, c] tuples."""
    tape = []
    for b in bars:
        tape.append([b.o, b.o, b.o, b.o])
        tape.append([b.o, b.h, b.o, b.h])
        tape.append([b.h, b.h, b.l, b.l])
        tape.append([b.l, b.c, b.l, b.c])
        tape.append([b.c, b.c, b.c, b.c])
    return tape


def _make_bullish_bars():
    """12 prior bars (range 100.50..101.20), sweep bar, bullish MSS, FVG candle 3."""
    prior = [_bar(100.80, 101.20, 100.50, 100.90) for _ in range(12)]
    # t=12: sweep below 100.50 pool (low 100.20, high 100.70)
    sweep = _bar(100.60, 100.70, 100.20, 100.55)
    # u=13: energetic bullish MSS closing above 100.70 (o=100.55, h=101.40, l=100.50, c=101.35)
    disp = _bar(100.55, 101.40, 100.50, 101.35)
    # u+1=14: candle 3 with strict bullish FVG above candle 1 high (100.70 < 101.00)
    c3 = _bar(101.35, 101.60, 101.00, 101.45)
    return prior + [sweep, disp, c3]


def test_long_and_short_mirror_symmetry():
    long_bars = _make_bullish_bars()
    pivot = 200 * SCALE
    short_bars = [_mirror_bar(b, pivot) for b in long_bars]

    setup_l = find_setup(long_bars, bias=1, offset=12)
    setup_s = find_setup(short_bars, bias=-1, offset=12)
    assert setup_l is not None
    assert setup_s is not None

    assert setup_l["side"] == 1 and setup_s["side"] == -1
    assert setup_l["signal"] == setup_s["signal"] == 2
    assert setup_l["displacement"] == setup_s["displacement"] == 1
    assert setup_l["sweep"] == setup_s["sweep"] == 0

    # Exact mirror in price space
    assert setup_l["entry"] + setup_s["entry"] == pivot
    assert setup_l["stop"] + setup_s["stop"] == pivot
    assert setup_l["target"] + setup_s["target"] == pivot

    # Stop strictly on adverse side and >= RISK_FLOOR
    assert setup_l["stop"] < setup_l["entry"]
    assert setup_l["entry"] - setup_l["stop"] >= RISK_FLOOR
    assert setup_s["stop"] > setup_s["entry"]
    assert setup_s["stop"] - setup_s["entry"] >= RISK_FLOOR

    # Target strictly on favorable side (101.40 from prior 12 bars before signal)
    assert setup_l["target"] > setup_l["entry"]
    assert setup_s["target"] < setup_s["entry"]


def test_fvg_rejects_overlapping_bars():
    bars = _make_bullish_bars()
    # Replace c3 so c3.l == c1.h (100.70): no strict wick-to-wick gap
    bars[-1] = _bar(101.35, 101.60, 100.70, 101.45)
    assert find_setup(bars, bias=1, offset=12) is None

    # Mirror for short
    short_bars = [_mirror_bar(b) for b in bars]
    assert find_setup(short_bars, bias=-1, offset=12) is None


def test_no_sweep_from_prefix_session():
    """A sweep occurring inside the prior session (t < offset) must not trigger."""
    prior = [_bar(100.80, 101.20, 100.50, 100.90) for _ in range(11)]
    prior.append(_bar(100.60, 100.70, 100.20, 100.55))  # index 11 (< offset 12)
    disp = _bar(100.55, 101.40, 100.50, 101.35)
    c3 = _bar(101.35, 101.60, 101.00, 101.45)
    assert find_setup(prior + [disp, c3], bias=1, offset=12) is None


def test_no_displacement_masking():
    """Two distinct displacements in the same session both emit at completion."""
    bars = _make_bullish_bars()
    first = find_setup(bars, bias=1, offset=12)
    assert first is not None and first["signal"] == 2

    # Add a second sweep -> MSS -> FVG later in the same session
    flat = [_bar(101.40, 101.70, 101.20, 101.50) for _ in range(12)]
    sweep2 = _bar(101.30, 101.35, 100.80, 101.20)
    disp2 = _bar(101.20, 102.20, 101.15, 102.15)
    c3_2 = _bar(102.15, 102.40, 101.80, 102.25)
    bars2 = bars + flat + [sweep2, disp2, c3_2]
    second = find_setup(bars2, bias=1, offset=12)
    assert second is not None
    assert second["displacement"] != first["displacement"]
    assert second["signal"] == len(bars2) - 1 - 12


def test_same_minute_path_trimming_and_ambiguity():
    """Pre-fill high must not trigger target under high_first=True, but does under high_first=False."""
    times = _session_times(10)
    # Signal at bar 2 (09:40); limit activates at bar 3 (09:45, minute 15)
    bars = [_bar(100.0, 100.5, 99.5, 100.0) for _ in range(10)]
    tape = _bars_to_tape(bars)
    setup = dict(
        side=1,
        entry=100 * SCALE,
        stop=99 * SCALE,
        target=101 * SCALE,
        signal=2,
        displacement=1,
        sweep=0,
    )
    # Minute 15 opens at 100.50 (> limit 100), highs 101.20 (>= target 101), lows 99.80 (<= limit 100, > stop 99), closes 100.20
    tape[15] = [round(100.5 * SCALE), round(101.2 * SCALE), round(99.8 * SCALE), round(100.2 * SCALE)]
    # Remaining minutes stay flat at 100.20 -> session_close
    for k in range(16, len(tape)):
        tape[k] = [round(100.2 * SCALE)] * 4
    means = session_ema(bars)

    res_hf = execute(setup, tape, times, bars, means, variant="ICT", high_first=True)
    res_lf = execute(setup, tape, times, bars, means, variant="ICT", high_first=False)

    assert res_hf["signal_bar"] == "09:40"
    assert res_hf["valid_from"] == "09:45"
    assert res_hf["entry_time"] == "09:45"
    assert res_hf["reason"] == "session_close"  # pre-fill high 101.20 ignored!
    assert res_lf["reason"] == "target"  # low filled first, then high hit target
    assert res_lf["exit_time"] == "09:45"
    assert res_lf["exit"] == pytest.approx(101.0)
    # One-cent per side adverse slippage must strictly reduce net_tick below net
    assert res_lf["net_tick"] < res_lf["net"]
    assert res_hf["net_tick"] < res_hf["net"]


@pytest.mark.parametrize("side", [1, -1])
def test_management_fee_be_and_lost_ema_both_sides(side):
    """ICT_RUN arms fee_be on target touch and exits on lost_ema at 5m open for both long and short."""
    pivot = 200 * SCALE
    times = _session_times(12)
    # Build bullish trajectory first, then mirror if side == -1
    base_bars = [
        _bar(100.0, 100.2, 99.8, 100.0),  # 0
        _bar(100.0, 100.2, 99.8, 100.0),  # 1
        _bar(100.0, 100.2, 99.8, 100.0),  # 2 signal
        _bar(100.5, 101.5, 99.9, 101.4),  # 3 fill at 100.0, touch target 101.0 -> arms runner & fee_be
        _bar(101.4, 102.0, 101.2, 101.9),  # 4 strong trend bar
        _bar(101.9, 102.2, 101.5, 101.8),  # 5 holds above EMA
        _bar(101.8, 101.8, 100.3, 100.4),  # 6 contrary bar 1 closing below EMA
        _bar(100.4, 100.5, 100.15, 100.2),  # 7 contrary bar 2 closing below EMA (> fee_be ~100.06)
        _bar(100.25, 100.3, 100.2, 100.25),  # 8 bar open triggers lost_ema exit at open 100.25
        _bar(100.25, 100.3, 100.2, 100.25),
        _bar(100.25, 100.3, 100.2, 100.25),
        _bar(100.25, 100.3, 100.2, 100.25),
    ]
    if side == 1:
        bars = base_bars
        entry, stop, target = 100 * SCALE, 99 * SCALE, 101 * SCALE
        hf = False  # low fills first then high hits target on bar 3
    else:
        bars = [_mirror_bar(b, pivot) for b in base_bars]
        entry, stop, target = pivot - 100 * SCALE, pivot - 99 * SCALE, pivot - 101 * SCALE
        hf = True  # mirrored: high fills first then low hits target on bar 3

    tape = _bars_to_tape(bars)
    # Ensure bar 3 minute 15 fills cleanly at entry, then minute 16 touches target
    # and the rest of bar 3 stays above fee_breakeven.
    if side == 1:
        tape[15] = [round(100.5 * SCALE), round(100.5 * SCALE), round(99.9 * SCALE), round(100.4 * SCALE)]
        tape[16] = [round(100.4 * SCALE), round(101.5 * SCALE), round(100.4 * SCALE), round(101.4 * SCALE)]
        for m in (17, 18, 19):
            tape[m] = [round(101.4 * SCALE)] * 4
    else:
        tape[15] = [pivot - round(100.5 * SCALE), pivot - round(99.9 * SCALE), pivot - round(100.5 * SCALE), pivot - round(100.4 * SCALE)]
        tape[16] = [pivot - round(100.4 * SCALE), pivot - round(100.4 * SCALE), pivot - round(101.5 * SCALE), pivot - round(101.4 * SCALE)]
        for m in (17, 18, 19):
            tape[m] = [pivot - round(101.4 * SCALE)] * 4

    means = session_ema(bars)
    setup = dict(side=side, entry=entry, stop=stop, target=target, signal=2, displacement=1, sweep=0)

    res_ict = execute(setup, tape, times, bars, means, variant="ICT", high_first=hf)
    assert res_ict["reason"] == "target"
    assert res_ict["exit_time"] == times[16]

    res_run = execute(setup, tape, times, bars, means, variant="ICT_RUN", high_first=hf)
    assert res_run["reason"] == "lost_ema"
    # Exits at bar 8's open (minute 40 = 10:10), NOT an intrabar close
    assert res_run["exit_time"] == times[40]
    expected_open = (100.25 if side == 1 else (pivot / SCALE - 100.25))
    assert res_run["exit"] == pytest.approx(expected_open)

    # Now test fee_be stop firing on bar 6 plunge past breakeven
    tape_be = [row[:] for row in tape]
    be_px = side * fee_breakeven(side * entry)
    if side == 1:
        tape_be[30] = [round(101.5 * SCALE), round(101.5 * SCALE), round(99.5 * SCALE), round(99.6 * SCALE)]
    else:
        tape_be[30] = [pivot - round(101.5 * SCALE), pivot - round(99.5 * SCALE), pivot - round(101.5 * SCALE), pivot - round(99.6 * SCALE)]
    res_be = execute(setup, tape_be, times, bars, means, variant="ICT_RUN", high_first=hf)
    assert res_be["reason"] == "breakeven"
    assert res_be["exit"] == pytest.approx(be_px / SCALE)


@pytest.mark.parametrize("side", [1, -1])
def test_actual_risk_tightens_both_sides(side):
    """ICT_RUN_EMA raises stop to actual_risk after 2 strong consecutive trend bars on both sides."""
    pivot = 200 * SCALE
    times = _session_times(10)
    # Target is far away (110) so fee_be never arms; actual_risk must raise stop from 99.00 to 99.69
    base_bars = [
        _bar(100.0, 100.2, 99.8, 100.0),  # 0
        _bar(100.0, 100.2, 99.8, 100.0),  # 1
        _bar(100.0, 100.2, 99.8, 100.0),  # 2 signal
        _bar(100.2, 100.8, 99.70, 100.75),  # 3 fill at 100.0, strong bar a (c=100.75 > 100.0)
        _bar(100.75, 101.5, 100.7, 101.45),  # 4 strong bar b (c=101.45 > 100.75) -> ar_level = 99.69
        _bar(101.4, 101.4, 99.50, 99.60),  # 5 drops through 99.69 (above initial stop 99.00)
        _bar(99.6, 99.7, 99.5, 99.6),
        _bar(99.6, 99.7, 99.5, 99.6),
        _bar(99.6, 99.7, 99.5, 99.6),
        _bar(99.6, 99.7, 99.5, 99.6),
    ]
    if side == 1:
        bars = base_bars
        entry, stop, target = 100 * SCALE, 99 * SCALE, 110 * SCALE
    else:
        bars = [_mirror_bar(b, pivot) for b in base_bars]
        entry, stop, target = pivot - 100 * SCALE, pivot - 99 * SCALE, pivot - 110 * SCALE

    tape = _bars_to_tape(bars)
    means = session_ema(bars)
    setup = dict(side=side, entry=entry, stop=stop, target=target, signal=2, displacement=1, sweep=0)

    res_run = execute(setup, tape, times, bars, means, variant="ICT_RUN", high_first=True)
    res_ar = execute(setup, tape, times, bars, means, variant="ICT_RUN_EMA", high_first=True)

    # ICT_RUN stays at initial stop 99.00 -> holds to session_close
    assert res_run["reason"] == "session_close"
    # ICT_RUN_EMA tightened stop to 1c beyond 99.70 (long: 99.69; short: 100.31) -> exits actual_risk on bar 5
    expected_ar_o = outside(min(b.oriented(side).l for b in bars[3:5]), -1)
    assert res_ar["reason"] == "actual_risk"
    assert res_ar["exit"] == pytest.approx((side * expected_ar_o) / SCALE)


def test_run_panel_fresh_out_single_variant_and_empty_trades(tmp_path, monkeypatch):
    """Single non-ICT variant on a fresh --out dir and 0-trade panel must not crash."""
    idx = pd.date_range("2024-05-01 09:30", periods=390, freq="1min", tz="America/New_York")
    flat_df = pd.DataFrame(
        {"open": 100.0, "high": 100.1, "low": 99.9, "close": 100.0, "volume": 1000},
        index=idx,
    )
    calendar = {"2024-05-01": idx}
    frames = [(sym, flat_df) for sym in ("NVDA", "AAPL", "GOOGL")]
    monkeypatch.setattr(
        "engine.ict_2022.load_panel",
        lambda panel, cache: (iter(frames), calendar, {"mock": "sha"}),
    )
    out = tmp_path / "fresh_subdir"
    summary, trades = run_panel("july", tmp_path, out, variants=("ICT_RUN",))
    assert len(trades) == 0
    assert (summary["version"] == "ICT_RUN").all()
    assert (out / "july_variants_summary.csv").exists()
    assert (out / "july_variants_trades.csv").exists()
    assert (out / "july_variants_curves.csv").exists()
    assert (out / "july_sha256.json").exists()


def test_run_day_marks_ambiguous():
    """run_day populates alt_trades and sets ambiguous=1 when high_first and low_first diverge."""
    idx = pd.date_range("2024-05-01 09:30", periods=390, freq="1min")
    # Build a synthetic day with prior 12 bars + sweep + MSS + FVG at bars 0, 1, 2
    prior = [_bar(100.80, 101.20, 100.50, 100.90) for _ in range(12)]
    sweep = _bar(100.60, 100.70, 100.20, 100.55)
    disp = _bar(100.55, 101.40, 100.50, 101.35)
    c3 = _bar(101.35, 101.60, 101.00, 101.45)  # entry = 101.00, stop = 100.18, target = 101.40
    # Minute 15 (bar 3 open): opens 101.30, hits high 101.50 (>= target 101.40) and low 100.90 (<= limit 101.00)
    rows_data = []
    for b in [sweep, disp, c3]:
        for o, h, l, c in _bars_to_tape([b]):
            rows_data.append((o / SCALE, h / SCALE, l / SCALE, c / SCALE))
    rows_data.append((101.30, 101.50, 100.90, 101.10))
    while len(rows_data) < 390:
        rows_data.append((101.10, 101.15, 101.05, 101.10))
    df = pd.DataFrame(rows_data, columns=["open", "high", "low", "close"], index=idx)
    df = df.assign(time=df.index.strftime("%H:%M"))

    trades, alt_trades, journal = run_day(df, bias=1, variant="ICT", prev_bars=prior)
    assert len(trades) == 1 and len(alt_trades) == 1
    assert trades[0]["reason"] == "session_close"
    assert alt_trades[0]["reason"] == "target"
    assert trades[0]["ambiguous"] == 1


def test_one_active_order_blocks_overlap_and_clock_rewind():
    """An active limit order blocks overlapping signals until expiry; no clock rewind."""
    from engine.ict_2022 import ORDER_LIFE, _simulate_day

    times = _session_times(30)
    # Flat tape at 105.0 except bar 6 dips to 101.0 (would fill order B) and bar 18 dips to 100.0 (fills order C)
    bars = [_bar(105.0, 105.2, 104.8, 105.0) for _ in range(30)]
    tape = _bars_to_tape(bars)
    tape[30] = [round(105.0 * SCALE), round(105.0 * SCALE), round(101.0 * SCALE), round(105.0 * SCALE)]  # bar 6
    tape[90] = [round(105.0 * SCALE), round(105.0 * SCALE), round(100.0 * SCALE), round(105.0 * SCALE)]  # bar 18
    means = session_ema(bars)

    # Order A at bar 3 (active bars 3..14, limit 99.0 -> expires unfilled at bar 14)
    # Order B at bar 5 (overlapping A's window, limit 102.0 -> would fill at bar 6 if allowed)
    # Order C at bar 15 (3 + ORDER_LIFE = 15, after A expired, limit 100.5 -> fills at bar 18)
    orders = {
        3: dict(side=1, entry=99 * SCALE, stop=98 * SCALE, target=106 * SCALE, signal=2, displacement=1, sweep=0),
        5: dict(side=1, entry=102 * SCALE, stop=98 * SCALE, target=106 * SCALE, signal=4, displacement=3, sweep=2),
        3 + ORDER_LIFE: dict(
            side=1, entry=round(100.5 * SCALE), stop=98 * SCALE, target=106 * SCALE,
            signal=3 + ORDER_LIFE - 1, displacement=3 + ORDER_LIFE - 2, sweep=3 + ORDER_LIFE - 3,
        ),
    }
    trades, journal = _simulate_day(orders, tape, times, bars, means, "ICT", high_first=True)
    # Journal must contain A (expired) and C (filled), NOT B (suppressed while A was resting)
    assert [j["status"] for j in journal] == ["expired", "filled"]
    assert len(trades) == 1
    assert trades[0]["valid_from"] == times[5 * (3 + ORDER_LIFE)]
    assert trades[0]["entry_time"] == times[90]


@pytest.mark.parametrize("variant", ["ICT", "ICT_RUN", "ICT_RUN_EMA"])
def test_strict_causality_under_future_perturbation(variant):
    """Extreme price moves strictly after exit_time must not alter the trade record."""
    idx = pd.date_range("2024-05-01 09:30", periods=390, freq="1min")
    prior = [_bar(100.80, 101.20, 100.50, 100.90) for _ in range(12)]
    sweep = _bar(100.60, 100.70, 100.20, 100.55)
    disp = _bar(100.55, 101.40, 100.50, 101.35)
    c3 = _bar(101.35, 101.60, 101.00, 101.45)  # entry=101.00, stop=100.18, target=101.40
    rows_data = []
    for b in [sweep, disp, c3]:
        for o, h, l, c in _bars_to_tape([b]):
            rows_data.append((o / SCALE, h / SCALE, l / SCALE, c / SCALE))
    # Bar 3: minute 15 fills at 101.00; bar 4 drops through stop 100.18 -> exits at bar 4
    rows_data.append((101.20, 101.25, 100.90, 101.10))
    for _ in range(4):
        rows_data.append((101.10, 101.15, 101.05, 101.10))
    rows_data.append((101.10, 101.10, 100.00, 100.05))  # minute 20: stop hit at 100.18
    while len(rows_data) < 390:
        rows_data.append((100.05, 100.10, 100.00, 100.05))

    base = pd.DataFrame(rows_data, columns=["open", "high", "low", "close"], index=idx).assign(
        time=idx.strftime("%H:%M")
    )
    t_base, _, _ = run_day(base, bias=1, variant=variant, prev_bars=prior)
    assert len(t_base) == 1
    exit_m = base.time.tolist().index(t_base[0]["exit_time"])

    for shock in (120.0, 80.0):
        perturbed = rows_data[: exit_m + 1] + [(shock, shock + 1.0, shock - 1.0, shock)] * (
            390 - exit_m - 1
        )
        df_p = pd.DataFrame(perturbed, columns=["open", "high", "low", "close"], index=idx).assign(
            time=idx.strftime("%H:%M")
        )
        t_p, _, _ = run_day(df_p, bias=1, variant=variant, prev_bars=prior)
        assert t_p == t_base
