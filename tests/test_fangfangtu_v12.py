"""Regression cases for context-dependent screens and executable exits."""

import pytest

from engine.fangfangtu_dynamic import Rolling
from engine.fangfangtu_exits import Policy, manage
from engine.fangfangtu_patterns import Bar
from engine.fangfangtu_v12 import allowed, assess, lost_ema


@pytest.mark.parametrize("side", [1, -1])
def test_trend_and_range_use_different_gates(side):
    signal = Bar(100, 106, 96, 105).oriented(side)
    info = {
        "regime": "broad",
        "ema_ok": False,
        "recovered": True,
        "always_in": side,
        "pattern_ok": True,
    }
    info.update(assess(signal, side, info))
    assert info["setup_context"] == "trend"
    assert not allowed(info, "V12.3") and allowed(info, "V12_signal")
    info["always_in"] = 0
    info.update(assess(signal, side, info))
    assert allowed(info, "V12.3")
    info["regime"] = "range"
    info.update(assess(Bar(101, 106, 96, 105).oriented(side), side, info))
    assert allowed(info, "V12.1") and not allowed(info, "V12.2")
    info["recovered"] = False
    assert not assess(signal, side, info)["reversal_ok"]
    info["pattern_ok"] = False
    assert not allowed(info, "V12_exit")


def test_two_consecutive_closes_and_next_open_stop_priority():
    flat = Bar(10000, 10300, 9700, 10000)
    down = Bar(10100, 10200, 9800, 9900)
    bars = [flat] * 12 + [down, down]
    assert not lost_ema(bars[:-1], 1)
    assert lost_ema(bars, 1) and lost_ema([b.oriented(-1) for b in bars], -1)
    assert not lost_ema([*bars, flat], 1)
    for opening, reason in [(9900, "lost_ema"), (9500, "structure")]:
        tape = [(10100, 10200, 9800, 9900)] * 70 + [(opening, 10000, 9400, 9900)]
        legs = manage(
            Policy("broad", full=11000),
            1,
            9600,
            10100,
            60,
            [(9500, 10600)] * 15,
            bars,
            tape,
            early=True,
            high_first=True,
            cross=False,
            rolling=Rolling(5),
            patient=True,
        )
        assert legs == [(70, opening, reason)]


@pytest.mark.parametrize("side", [1, -1])
def test_exact_touch_then_stop_is_sensitive_to_the_fill_model(side):
    # Price first touches the target and then reverses through the stop.
    tape = [(10000, 10400, 9600, 10000)]
    for strict in (True, False):
        legs = manage(
            Policy("broad", full=side * 10000 + 400),
            side,
            10000 - side * 400,
            side * 10000,
            0,
            [(9500, 10500)],
            [],
            tape,
            early=False,
            high_first=side == 1,
            cross=strict,
            rolling=Rolling(5),
            fixed=True,
        )
        expected = (
            (10000 - side * 400, "structure")
            if strict
            else (10000 + side * 400, "one_r")
        )
        assert legs == [(0, *expected)]
