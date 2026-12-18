import pandas as pd
import pytest

from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_dynamic import Rolling
from engine.fangfangtu_exits import Policy, manage
from engine.fangfangtu_expand import PRICE, grid, valid_days
from engine.fangfangtu_holdout import clean_panel
from engine.fangfangtu_patterns import SCALE, Bar
from engine.fangfangtu_v10 import (
    allowed,
    always_in,
    assess,
    latest,
    phase,
    scalp_target,
)


def trend(n, sign=1):
    return [
        Bar(i, i + 10, i, i + 10).oriented(sign) for i in range(100, 100 + n * 10, 10)
    ]


@pytest.mark.parametrize("side", [1, -1])
def test_opening_waits_for_all_18_and_cancels_at_midpoint(side):
    bars = trend(18, side)
    assert assess(bars[:17], -side)["opening_ok"]
    assert assess(bars, -side)["open_bias"] == side
    assert not allowed(assess(bars, -side), "V10.1")
    bars.append(Bar(280, 280, 190, 190).oriented(side))
    assert assess(bars, -side)["open_bias"] == 0


@pytest.mark.parametrize("side", [1, -1])
def test_incomplete_higher_candles_never_change_bias(side):
    bars = trend(12, side)
    weak = Bar(220, 220, 20, 20).oriented(side)
    report = assess(bars + [weak] * 2, -side)
    assert report["dir60"] == report["dir15"] == side
    assert allowed(report, "V10.1") and not allowed(report, "V10.2")
    report = assess(bars + [weak] * 3, -side)
    assert report["dir15"] == -side and report["dir60"] == side
    assert allowed(report, "V10.2")
    assert latest(bars + [weak] * 11, 12) == side
    assert latest(bars + [weak] * 12, 12) == -side


@pytest.mark.parametrize("side", [1, -1])
def test_bias_requires_second_close_then_two_against_ema(side):
    bars = trend(8, side)
    assert always_in(bars[:-1]) == (0, 0)
    assert always_in(bars) == (side, 1)
    retreat = Bar(80, 85, 75, 80).oriented(side)
    assert always_in(bars + [retreat]) == (side, 2)
    assert always_in(bars + [retreat] * 2) == (0, 0)
    bg = assess(trend(13, side), side)
    assert bg["style"] == "swing" and bg["phase"] == "early"
    assert not assess(trend(13, side), -side)["always_ok"]


@pytest.mark.parametrize("side", [1, -1])
def test_late_climax_needs_twice_range_and_fresh_high(side):
    bars = trend(19, side)
    assert [phase(bars, side, age) for age in [0, 6, 7, 12, 13]] == [
        "neutral",
        "early",
        "middle",
        "middle",
        "late",
    ]
    for size, label in [(19, "late"), (20, "climax")]:
        new = Bar(290, 290 + size, 290, 290 + size).oriented(side)
        bg = assess(bars + [new], side)
        assert bg["bias_age"] == 13 and bg["phase"] == label
        assert allowed(bg, "V10.3") and allowed(bg, "V10.4") == (label == "late")
        assert bg["style"] == "scalp"


@pytest.mark.parametrize("side", [1, -1])
def test_scalp_fills_once_swing_ignores_limit_and_strict_requires_cross(side):
    p = 100 * SCALE
    target = p + side * SCALE
    oriented = side * target
    assert scalp_target({"target": target / SCALE + side * 0.002}, side) == oriented
    tape = [(p,) * 4] * 65 + [(p,) * 4, (target,) * 4, (p,) * 4]
    args = (
        side,
        p - 2 * side * SCALE,
        side * p,
        65,
        [(p - 3 * SCALE, p + 3 * SCALE)] * 14,
        [Bar(p, p, p, p)] * 14,
        tape,
    )

    def run(plan, cross=False):
        return manage(
            plan, *args, early=True, high_first=True, cross=cross, rolling=Rolling(5)
        )

    scalp = Policy("scalp", full=oriented)
    assert run(scalp) == [(66, target, "target")]
    assert (
        run(scalp, True)
        == run(Policy("swing", trail=True))
        == [(67, p, "session_close")]
    )


def test_conflicting_minute_rejects_one_symbol_day_without_picking_a_copy():
    cal = grid("2024-08-21", "2024-08-21")
    idx = next(iter(cal.values())).tz_localize("America/New_York").tz_convert("UTC")
    raw = pd.concat(
        [
            pd.DataFrame(100.0, columns=PRICE, index=idx).assign(
                ticker=s, timestamp=idx
            )
            for s in DEFAULT_SYMBOLS
        ]
    )
    conflict = raw.iloc[[2]].assign(close=99.0, low=98.0)
    frames, quality = clean_panel(pd.concat([raw, conflict]), cal)
    assert quality.repeated.sum() == 1 and quality.missing.sum() == 0
    assert [next(valid_days(q, cal))[2] for _, q in frames] == [
        "missing timestamp",
        "",
        "",
    ]
