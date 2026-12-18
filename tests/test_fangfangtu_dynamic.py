import numpy as np
import pandas as pd
import pytest

from engine.fangfangtu_compare import common_sessions, session_rows
from engine.fangfangtu_diagnostics import matched_draws
from engine.fangfangtu_dynamic import Rolling, cost_screen
from engine.fangfangtu_exits import Policy, manage
from engine.fangfangtu_expand import PRICE, grid
from engine.fangfangtu_patterns import CENT, SCALE, Bar

P = 100 * SCALE


@pytest.mark.parametrize("side", [1, -1])
def test_net_room_includes_both_halves_and_expenses(side):
    # Risk $1, buffer $0.08 each way, required gross reward $1.16.
    info = {"entry_stop": 100, "initial_stop": 100 - side, "target": 100 + side * 1.16}
    entry = side * P
    for plan in [
        Policy("tight"),
        Policy("range", entry + 50 * CENT, entry + 182 * CENT),
    ]:
        assert cost_screen(info, plan, side) == {"cost_ok": True, "net_room_r": 1.0}
    assert not cost_screen(
        info, Policy("range", entry + 50 * CENT, entry + 181 * CENT), side
    )["cost_ok"]


def simulate(blocks, *, side=1, mid=False, stage=5):
    # Each block specifies its five consecutive minute prices, relative to entry.
    prices = [P] * 65 + [P + side * x * CENT for block in blocks for x in block]
    bars = [
        Bar(g[0], max(g), min(g), g[-1])
        for g in (prices[i : i + 5] for i in range(0, len(prices), 5))
    ]
    roll = Rolling(stage)
    entry = side * P
    legs = manage(
        Policy("range", entry + 50 * CENT if mid else None, entry + SCALE),
        side,
        P - 3 * side * SCALE,
        entry,
        65,
        [(P - 4 * SCALE, P + 4 * SCALE)] * len(bars),
        bars,
        [(x,) * 4 for x in prices],
        early=True,
        high_first=True,
        cross=False,
        rolling=roll,
    )
    return legs, roll


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("mid", [True, False])
def test_confirmed_only_after_second_close_and_never_three_legs(side, mid):
    blocks = [
        [0, 50, 90, 110, 120],
        [120, 120, 125, 130, 140],
        [140, 135, 110, 100, 90],
        [85] * 5,
    ]
    legs, roll = simulate(blocks, side=side, mid=mid)
    assert roll.touched == 13 and roll.confirmed == 15
    assert roll.fields(list(range(85)))["confirmed_at"] == 75
    half = (
        (66, P + side * 50 * CENT, "midpoint")
        if mid
        else (68, P + side * SCALE, "level_half")
    )
    assert legs == [half, (80, P + side * 85 * CENT, "lost_level")]
    assert simulate(blocks[:2], side=side, mid=mid)[1].confirmed is None


@pytest.mark.parametrize("side", [1, -1])
def test_failed_level_or_weak_follow_next_open(side):
    touch = [0, 40, 110, 105, 100]
    legs, roll = simulate([touch, [75] * 5], side=side)
    assert legs[-1] == (70, P + side * 75 * CENT, "failed_level")
    assert roll.confirmed is None
    touch[-1] = 110
    legs, roll = simulate([touch, [110] * 5, [108] * 5], side=side)
    assert legs[-1] == (75, P + side * 108 * CENT, "weak_follow")
    assert roll.confirmed is None


@pytest.mark.parametrize("side", [1, -1])
def test_failed_entry_waits_for_next_open_and_respects_gap(side):
    blocks = [[0, 5, 10, 15, 20], [20, 10, 0, -5, -10]]
    for gap, cause in [(-15, "failed_entry"), (-350, "structure")]:
        for close in (10, 50):
            assert simulate([*blocks, [gap, 10, 20, 30, close]], side=side)[0] == [
                (75, P + gap * side * CENT, cause)
            ]
    assert simulate(blocks, side=side)[0][-1][-1] == "session_close"
    assert (
        simulate([*blocks, [5] * 5], side=side, stage=3)[0][-1][-1] == "session_close"
    )


@pytest.mark.parametrize("side", [1, -1])
def test_opposite_trend_uses_completed_bars(side):
    window = [Bar(p, p + CENT, p - CENT, p) for p in range(P, P + 12 * SCALE, SCALE)]
    roll = Rolling(1)
    assert (
        roll.update([b.oriented(side) for b in window], side, side * P, None, 14, 13)
        is None
    )
    assert roll.trail and roll.strong_checks == 1
    assert (
        roll.update([b.oriented(-side) for b in window], side, side * P, None, 15, 13)
        == "opposite_trend"
    )
    assert not roll.trail


def test_intersection_resets_previous_after_omitted_day_only():
    calendar = grid("2026-06-11", "2026-06-16")
    idx = next(iter(calendar.values())).append(list(calendar.values())[1:])
    frame = pd.DataFrame(100.0, index=idx, columns=PRICE)
    missing = frame.drop(calendar["2026-06-12"][12])
    selected, coverage = common_sessions(
        [("NVDA", frame), ("AAPL", missing), ("GOOGL", frame)], calendar
    )
    assert coverage.AAPL_missing.sum() == 1
    assert [reset for *_, reset in session_rows(frame, selected)] == [True, True, False]
    assert [reset for *_, reset in session_rows(frame, calendar)] == [
        True,
        False,
        False,
        False,
    ]


def test_matched_subsets_are_deterministic_and_without_replacement():
    pool = pd.DataFrame(
        {
            "symbol": ["AAPL", "AAPL", "NVDA"],
            "date": ["a", "a", "b"],
            "net": [0.03, 0.06, 0.09],
        }
    )
    selected = pool.iloc[[0, 2]]
    values = matched_draws(pool, selected, draws=50)
    np.testing.assert_array_equal(values, matched_draws(pool, selected, draws=50))
    np.testing.assert_allclose(np.unique(values), [1.01 * 1.03 - 1, 1.02 * 1.03 - 1])
    np.testing.assert_allclose(matched_draws(pool, pool, draws=50), 1.03**2 - 1)
