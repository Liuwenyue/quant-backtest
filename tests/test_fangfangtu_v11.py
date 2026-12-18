from types import SimpleNamespace

import pytest

from engine.fangfangtu_dynamic import Rolling
from engine.fangfangtu_exits import Policy, manage
from engine.fangfangtu_patterns import Bar
from engine.fangfangtu_v11 import (
    GATES,
    SOLO,
    STEPS,
    allowed,
    assess,
    ema_tests,
    open_gap,
)


def test_separate_ema_tests_and_reset():
    above = Bar(119, 121, 118, 120)
    touch = Bar(117, 118, 96, 110)
    bars = [Bar(100, 101, 99, 100)] + [above] * 6 + [touch] * 3
    assert ema_tests(bars) == (1, 6, True)
    bars += [above, touch, above, touch]
    assert ema_tests(bars) == (3, 6, False)
    assert ema_tests(bars + [above] * 7) == (0, 7, True)


def test_gap_requires_a_subsequent_bar_and_no_retest():
    bars = [Bar(96, 100, 92, 95)] * 6 + [Bar(99, 110, 99, 109)]
    assert not open_gap(bars)
    assert open_gap(bars + [Bar(108, 109, 101, 105)])
    assert not open_gap(bars + [Bar(108, 109, 100, 105)])


def check_setup(side, low, close, regime="broad", entry=104):
    bars = [Bar(102, 112, 100, 106)] * 12 + [Bar(99, 103, low, close)]
    order = SimpleNamespace(first=10, failed=12, side=side)
    return assess(
        [b.oriented(side) for b in bars],
        order,
        {"regime": regime, "always_in": 0, "entry_stop": side * entry / 10000},
    )


def test_mirror_micro_double_and_recovery_boundaries():
    row = check_setup(1, 97, 101)
    assert row == check_setup(-1, 97, 101)
    assert row["legs_ok"] and row["pattern_ok"] and row["trap_ok"]
    assert not check_setup(1, 96, 101)["pattern_ok"]
    assert not check_setup(1, 97, 100)["trap_ok"]
    assert check_setup(1, 97, 101, "range")["edge_ok"]
    assert not check_setup(1, 97, 101, "range", 105)["edge_ok"]


@pytest.mark.parametrize("failed", range(5))
def test_isolated_and_cumulative_filters(failed):
    row = {key: i != failed for i, key in enumerate(GATES)}
    assert [allowed(row, v) for v in STEPS] == [i < failed for i in range(6)]
    assert [allowed(row, v) for v in SOLO] == [i != failed for i in range(6)]
    assert not allowed(row, "V11_cross")


def run_exit(peak, opening, runner=True):
    flat = Bar(10100, 10400, 9900, 10100)
    bars = [flat] * 12 + [Bar(10400, peak, 10100, 10150), flat]
    tape = (
        [(10100, 10400, 9900, 10100)] * 60
        + [(10400, peak, 10100, 10150)] * 5
        + [(opening, 10400, 9900, 10100)]
    )
    return manage(
        Policy("range", 10500, 11500),
        1,
        9700,
        10000,
        60,
        [(9600, 12000)] * 14,
        bars,
        tape,
        early=True,
        high_first=True,
        cross=False,
        rolling=Rolling(5),
        runner=runner,
    )


def test_runner_acts_at_next_open_after_partial_fill_only():
    assert run_exit(10500, 10200) == [
        (60, 10500, "midpoint"),
        (65, 10200, "lost_midpoint"),
    ]
    assert run_exit(10499, 10200) == [(65, 10100, "session_close")]
    assert run_exit(10500, 10200, False)[-1] == (65, 10000, "breakeven")
    assert run_exit(10500, 9800)[-1] == (65, 9800, "breakeven")
