"""Stop-loss controls, actual-risk tightening, EMA runner management and V15 pipeline."""

from types import SimpleNamespace

import pandas as pd
import pytest

from engine import fangfangtu_audit as audit
from engine import fangfangtu_compare as compare
from engine import fangfangtu_report as report
from engine.constants import COST_PER_SIDE
from engine.costs import net_of_commission
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_diagnostics import diagnostics
from engine.fangfangtu_dynamic import Rolling
from engine.fangfangtu_expand import grid
from engine.fangfangtu_management import Policy, fee_breakeven, manage, trade
from engine.fangfangtu_patterns import CENT, SCALE, Bar, size
from engine.fangfangtu_registry import MANAGEMENT, STRATEGIES, SUITES
from engine.fangfangtu_timing import Setup, submit
from engine.fangfangtu_v10 import session_ema
from engine.stress import adverse_gross


def make_bar(o, h, l, c):
    return Bar(*(round(v * SCALE) for v in (o, h, l, c)))


def bar_tape(bars):
    tape = []
    for b in bars:
        tape.append([b.o, b.o, b.o, b.o])
        tape.append([b.o, b.h, b.o, b.h])
        tape.append([b.h, b.h, b.l, b.l])
        tape.append([b.l, b.l, b.l, b.c])
        tape.append([b.c, b.c, b.c, b.c])
    return tape


def flat_bars(index):
    return pd.DataFrame(100.0, index=index, columns=["open", "high", "low", "close"])


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("price", [99.19, 100.0, 159.27, 344.64, 872.93])
def test_fee_breakeven_covers_commission_both_sides(side, price):
    entry = round(price * SCALE) * side
    be = fee_breakeven(entry)
    raw_be = side * be / SCALE
    gross = adverse_gross(price, raw_be, side, 0.0)
    assert net_of_commission(gross) >= -1e-12
    # One cent tighter must fail to cover round-trip commission.
    tighter = side * (be - CENT) / SCALE
    assert net_of_commission(adverse_gross(price, tighter, side, 0.0)) < 0
    assert abs(raw_be - price) >= price * 2 * COST_PER_SIDE - 1e-12


@pytest.mark.parametrize("side,sign", [("long", 1), ("short", -1)])
@pytest.mark.parametrize("pattern", ["strict_second", "pullback_2"])
def test_v15_registry_and_audit_parity(side, sign, pattern):
    base = {
        "decision": "eligible",
        "side": side,
        "pattern": pattern,
        "always_in": sign,
        "dir15": 0,
        "dir60": 0,
    }
    for key in ("dir15", "dir60", "always_in"):
        for direction in (1, 0, -1, None, float("nan")):
            row = dict(base, **{key: direction})
            for version in MANAGEMENT:
                if key == "always_in":
                    expected = direction == sign
                else:
                    expected = version == "V15_bias" or direction in (0, sign)
                assert STRATEGIES[version].allowed(row) == expected
                assert (
                    audit.course_eligible(SimpleNamespace(**row), version) == expected
                )
    assert not any(
        STRATEGIES[v].allowed(dict(base, decision="rejected")) for v in MANAGEMENT
    )


def mirror_bar(b, side, pivot=200.0):
    """Reflect positive bar prices around `pivot` for short tests so prices stay positive."""
    if side == 1:
        return b
    p = round(pivot * SCALE)
    return Bar(p - b.o, p - b.l, p - b.h, p - b.c)


def mirror_price(v, side, pivot=200.0):
    return v if side == 1 else pivot - v


@pytest.mark.parametrize("side", [1, -1])
def test_actual_risk_stop_tightening_is_causal_and_monotonic(side):
    # 12 warmup bars around 100, entry at bar 12 (entry=100.00), structure stop at 98.00.
    raw = [make_bar(100.0, 100.2, 99.8, 100.0)] * 12
    # Entry bar 12: low 99.60, strong bull close 100.40
    # Confirm bar 13: low 100.20, strong bull close 100.90 -> AR floor = 99.60 -> stop = 99.59
    # Bar 14: drops to 99.50 (triggers actual_risk at 99.59, well above structure 98.00)
    raw.extend(
        [
            make_bar(100.0, 100.45, 99.60, 100.40),
            make_bar(100.40, 100.95, 100.20, 100.90),
            make_bar(100.80, 100.85, 99.50, 99.60),
        ]
    )
    bars = [mirror_bar(b, side) for b in raw]
    tape = bar_tape(bars)
    entry = round(mirror_price(100.0, side) * SCALE) * side
    structure = round(mirror_price(98.0, side) * SCALE)
    # Use a wide channel so channel stop doesn't override actual_risk
    channel = {
        i: (round(90.0 * SCALE), round(110.0 * SCALE)) for i in range(12, len(bars))
    }
    ema = session_ema(bars)
    plan = Policy("broad", full=round(mirror_price(105.0, side) * SCALE) * side)
    legs_off = manage(
        plan,
        side,
        structure,
        entry,
        12 * 5,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
        ar_stop=False,
    )
    legs_on = manage(
        plan,
        side,
        structure,
        entry,
        12 * 5,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
        ar_stop=True,
    )
    assert legs_off[-1][2] == "session_close"
    assert legs_on[-1][2] == "actual_risk"
    expected_stop = round(mirror_price(99.59, side) * SCALE)
    assert legs_on[-1][1] == expected_stop


@pytest.mark.parametrize("side", [1, -1])
def test_unify_swing_ema_runner_and_full_vs_half(side):
    # Warmup bars around 100.00; entry at bar 12 (100.20), target=101.00.
    raw = [make_bar(100.0, 100.15, 99.85, 100.0)] * 12
    # Bar 12: entry=100.20, hits full=101.00 and closes 101.10
    # Bar 13: pause bar above level (101.10 -> 101.05) -> triggers weak_follow in V15.2!
    # Bars 14-19: strong rally to 108.00 so EMA20 rises well above 102.50
    # Bars 20-21: two consecutive bear bodies closing below EMA (~103.5) and well above BE (100.27)
    # Bar 22: open at 101.80 -> lost_ema!
    raw.extend(
        [
            make_bar(100.20, 101.20, 100.20, 101.10),  # 12
            make_bar(101.10, 101.20, 101.02, 101.05),  # 13
            make_bar(101.05, 104.00, 101.05, 103.90),  # 14
            make_bar(103.90, 105.50, 103.85, 105.40),  # 15
            make_bar(105.40, 106.50, 105.35, 106.40),  # 16
            make_bar(106.40, 107.20, 106.35, 107.10),  # 17
            make_bar(107.10, 108.00, 107.05, 107.90),  # 18
            make_bar(107.90, 108.50, 107.80, 108.40),  # 19
            make_bar(108.40, 108.45, 102.00, 102.20),  # 20: bear close below EMA
            make_bar(102.20, 102.30, 101.70, 101.80),  # 21: second bear close below EMA
            make_bar(101.80, 102.00, 101.75, 101.90),  # 22: lost_ema at open
        ]
    )
    bars = [mirror_bar(b, side) for b in raw]
    tape = bar_tape(bars)
    ema = session_ema(bars)
    assert all(
        side * (bars[k].c - ema[k]) < 0 and side * (bars[k].c - bars[k].o) < 0
        for k in (20, 21)
    )
    channel = {
        i: (round(85.0 * SCALE), round(115.0 * SCALE)) for i in range(12, len(bars))
    }
    entry = round(mirror_price(100.10, side) * SCALE) * side
    structure = round(mirror_price(99.50, side) * SCALE)
    plan = Policy("scalp", full=round(mirror_price(101.00, side) * SCALE) * side)

    # V14: scalp exits 100% at target 101.00 on bar 12
    legs_v14 = manage(
        plan,
        side,
        structure,
        entry,
        12 * 5,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
    )
    assert len(legs_v14) == 1 and legs_v14[0][2] == "target"

    # V15.2: unify_swing scales out half at 101.00, then exits on weak_follow at bar 14 open
    legs_152 = manage(
        plan,
        side,
        structure,
        entry,
        12 * 5,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
        unify_swing=True,
    )
    assert len(legs_152) == 2 and legs_152[0][2] == "level_half"
    assert legs_152[1][2] == "weak_follow"

    # V15.4: half + ema_runner + fee_be survives pause, exits 2nd half on lost_ema at bar 22 open
    legs_154 = manage(
        plan,
        side,
        structure,
        entry,
        12 * 5,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
        unify_swing=True,
        ema_runner=True,
        fee_be=True,
    )
    assert len(legs_154) == 2 and legs_154[0][2] == "level_half"
    assert legs_154[1][2] == "lost_ema" and legs_154[1][0] == 22 * 5

    # V15: full_runner takes NO half leg, rides 100% to lost_ema at bar 22 open
    legs_15 = manage(
        plan,
        side,
        structure,
        entry,
        12 * 5,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
        unify_swing=True,
        ema_runner=True,
        fee_be=True,
        full_runner=True,
    )
    assert len(legs_15) == 1 and legs_15[0][2] == "lost_ema" and legs_15[0][0] == 22 * 5

    # Reversal back through entry after touching target: V15 exits at fee_breakeven with net >= 0
    raw_rev = raw[:13] + [make_bar(101.00, 101.05, 99.80, 99.90)]
    bars_rev = [mirror_bar(b, side) for b in raw_rev]
    tape_rev = bar_tape(bars_rev)
    ema_rev = session_ema(bars_rev)
    legs_rev = manage(
        plan,
        side,
        structure,
        entry,
        12 * 5,
        channel,
        bars_rev,
        tape_rev,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema_rev,
        unify_swing=True,
        ema_runner=True,
        fee_be=True,
        full_runner=True,
    )
    assert len(legs_rev) == 1 and legs_rev[0][2] == "breakeven"
    assert legs_rev[0][1] == side * fee_breakeven(entry)
    pos = {"entry": mirror_price(100.10, side), "fraction": 1.0}
    tr = trade(pos, plan, legs_rev, [f"{k}" for k in range(len(tape_rev))], side)
    assert tr["net"] >= 0


@pytest.mark.parametrize("side", [1, -1])
def test_wide_stop_and_be1r_controls(side):
    raw = [make_bar(100.0, 100.5, 98.0, 100.0)] * 12
    # Signal bar 11 extreme=100.50 -> trigger 100.51; structure_stop=100.00, channel_stop=97.99
    raw.extend(
        [
            make_bar(100.51, 100.65, 99.50, 100.60),
            make_bar(100.60, 101.25, 100.55, 101.20),
            make_bar(101.20, 101.25, 100.40, 100.50),
        ]
    )
    bars = [mirror_bar(b, side) for b in raw]
    tape = bar_tape(bars)
    times = [f"{k:03d}" for k in range(len(tape))]
    channel = {
        i: (round(97.99 * SCALE), round(102.01 * SCALE)) for i in range(12, len(bars))
    }
    struct_px = round(mirror_price(100.00, side) * SCALE)
    order = Setup(side, struct_px)
    rec_t, pos_t, m_t, _, _ = submit(
        "V6", order, channel, bars, tape, times, 12, True, wide_stop=False
    )
    rec_w, pos_w, m_w, _, _ = submit(
        "V6", order, channel, bars, tape, times, 12, True, wide_stop=True
    )
    assert pos_t is not None and pos_w is not None
    assert rec_t["initial_stop"] == pytest.approx(mirror_price(100.00, side))
    assert rec_w["initial_stop"] == pytest.approx(mirror_price(97.99, side))
    assert rec_w["fraction"] == pytest.approx(
        size(rec_w["entry_stop"], rec_w["initial_stop"])
    )
    assert rec_w["fraction"] < rec_t["fraction"]

    entry = round(pos_w["entry"] * SCALE) * side
    plan = Policy("broad", full=round(mirror_price(105.0, side) * SCALE) * side)
    ema = session_ema(bars)
    legs_t = manage(
        plan,
        side,
        order.stop,
        entry,
        m_t,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
        wide_stop=False,
    )
    legs_w = manage(
        plan,
        side,
        order.stop,
        entry,
        m_w,
        channel,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=ema,
        wide_stop=True,
    )
    assert legs_t[-1][2] == "structure"
    assert legs_w[-1][2] == "session_close"

    # Test be_1r on bars without the bar-12 dip below structure
    raw2 = raw[:12] + [
        make_bar(100.51, 100.80, 100.20, 100.70),
        make_bar(100.70, 101.25, 100.65, 101.20),
        make_bar(101.20, 101.25, 100.40, 100.50),
    ]
    bars2 = [mirror_bar(b, side) for b in raw2]
    tape2 = bar_tape(bars2)
    legs_be = manage(
        plan,
        side,
        order.stop,
        entry,
        12 * 5,
        channel,
        bars2,
        tape2,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        ema=session_ema(bars2),
        be_1r=True,
        fee_be=True,
    )
    assert legs_be[-1][2] == "breakeven"
    assert legs_be[-1][1] == side * fee_breakeven(entry)


def test_v15_empty_overlap_and_excursion_tampering(tmp_path, monkeypatch):
    when = {"recent": "2026-11-02", "extra": "2026-11-03"}

    def panel(name, *_args):
        calendar = grid(when[name], when[name])
        bars = flat_bars(next(iter(calendar.values())))
        return [(s, bars) for s in DEFAULT_SYMBOLS], calendar, {}

    monkeypatch.setattr(compare, "load_panel", panel)
    monkeypatch.setattr(audit, "load_panel", panel)
    monkeypatch.setattr(report, "PANELS", ("recent",))

    def run(name):
        compare.run(name, tmp_path, tmp_path, manage_exits=True)
        audit.audit(name, tmp_path, tmp_path)
        diagnostics(name, tmp_path)

    for name in when:
        run(name)
    report.report(tmp_path, tmp_path, mode="v15")
    summary = pd.read_csv(tmp_path / "v15_summary.csv")
    assert set(summary.panel) == {"all", "recent", "extra"}
    assert set(summary.version) == set(SUITES["v15"])
    assert pd.read_csv(tmp_path / "v15_paired.csv").empty
    assert pd.read_csv(tmp_path / "v15_reasons.csv").empty
    when["extra"] = when["recent"]
    run("extra")
    with pytest.raises(ValueError, match="Overlapping extra"):
        report.report(tmp_path, tmp_path, mode="v15")
    path = tmp_path / "recent_excursions.csv"
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="modified"):
        report.load_verified(tmp_path, "recent", mode="v15")
