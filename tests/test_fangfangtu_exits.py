import pytest

from engine.fangfangtu_exits import Policy, execute, manage, policy, trade
from engine.fangfangtu_patterns import SCALE, Bar
from engine.fangfangtu_timing import Setup, simulate

P = 100 * SCALE
D = SCALE


def replay(plan, tape, *, side=1, high_first=True, cross=False, first=0, early=True):
    bars = [
        Bar(
            chunk[0][0],
            max(b[1] for b in chunk),
            min(b[2] for b in chunk),
            chunk[-1][3],
        )
        for chunk in (tape[i : i + 5] for i in range(0, len(tape), 5))
    ]
    return manage(
        plan,
        side,
        P - 3 * D * side,
        side * P,
        first,
        [(P - 5 * D, P + 5 * D)] * len(bars),
        bars,
        tape,
        early=early,
        high_first=high_first,
        cross=cross,
    )


@pytest.mark.parametrize("side", [1, -1])
def test_fill_then_half_then_breakeven_or_close(side):
    plan = Policy("range", side * P + 100, side * P + 500)
    op, close = P - side * 50, P + side * 50
    minute = (op, P + 200, P - 200, close)
    half = (0, P + side * 100, "midpoint")
    assert replay(plan, [minute], side=side, high_first=side == 1) == [
        half,
        (0, P, "breakeven"),
    ]
    # An adverse extreme before the entry must not trigger the later stop.
    assert replay(plan, [minute], side=side, high_first=side != 1) == [
        half,
        (0, close, "session_close"),
    ]
    fills = trade(
        {"entry": 100, "fraction": 1},
        plan,
        [half, (0, P, "breakeven")],
        ["10:35"],
        side,
    )
    assert fills["exit"] == pytest.approx(100 + side * 0.005)
    assert fills["net"] == pytest.approx(-0.00055)
    assert fills["net_tick"] < fills["net"]


@pytest.mark.parametrize("side", [1, -1])
def test_both_targets_on_gap_and_adverse_open(side):
    plan = Policy("range", side * P + D, side * P + 2 * D)
    t = [(P,) * 4, (P + side * 4 * D,) * 4]
    assert replay(plan, t, side=side) == [
        (1, P + side * D, "midpoint"),
        (1, P + side * 2 * D, "target"),
    ]
    t[1] = (P - side * 4 * D,) * 4
    assert replay(plan, t, side=side) == [(1, t[1][0], "structure")]


def test_limit_touch_and_trade_through():
    plan = Policy("broad", full=P + D)
    tape = [(P, P + D, P - 1, P)]
    assert replay(plan, tape) == [(0, P + D, "target")]
    assert replay(plan, tape, cross=True) == [(0, P, "session_close")]


def test_wait_for_second_close_even_for_partial_entry_bar():
    plan = Policy("original")
    tape = (
        [(P - 1,) * 4] * 4
        + [(P, P, P - 1, P - 1)]
        + [(P - 1,) * 4] * 5
        + [(P + 100,) * 4] * 5
    )
    assert replay(plan, tape, first=4) == [(10, P + 100, "no_follow")]
    assert replay(plan, tape[:10], first=4) == [(9, P - 1, "session_close")]
    assert replay(plan, tape, first=4, early=False) == [(14, P + 100, "session_close")]
    tape[9] = (P,) * 4
    assert replay(plan, tape, first=4) == [(14, P + 100, "session_close")]


def test_swing_requires_closed_confirmation_and_next_bar():
    plan = Policy("tight", trail=True)
    tape = (
        [(P,) * 4] * 5
        + [(P, P + 200, P - 509, P)] * 5
        + [(P, P + 400, P - 200, P + 300)] * 5
        + [(P, P, P - 700, P)] * 5
    )
    assert replay(plan, tape) == [(15, P - 600, "swing_stop")]
    tape[14] = (P, P + 400, P - 200, P + 200)
    assert replay(plan, tape) == [(19, P, "session_close")]


@pytest.mark.parametrize("side", [1, -1])
def test_measured_move_excludes_follow_through_and_rounds_gap(side):
    bars = [Bar(P, P + D, P - D, P)] * 10 + [Bar(P, P + 2 * D, P - 2 * D, P)] * 3
    plan = policy(bars, side, {"regime": "breakout"}, side * P)
    assert plan == Policy("breakout", full=side * P + 3 * D, trail=True)
    assert replay(plan, [(P,) * 4, (P + side * 4 * D,) * 4], side=side) == [
        (1, P + side * 3 * D, "measured")
    ]
    gap = policy(bars, side, {"regime": "breakout"}, side * P + 4 * D + 1)
    assert gap.full == side * P + 4 * D + 200


def test_failed_break_needs_recovery_and_room_for_half():
    bars = [Bar(P, P + 3 * D, P - D, P)] * 12 + [Bar(P, P + 100, P - D - 1, P + 50)]
    info = {"regime": "broad", "target": 102.0099}
    assert policy(bars, 1, info, P + 200) == Policy("failed_break", P + D, P + 2 * D)
    assert policy(bars, 1, info, P + D) == Policy("failed_break", None, P + 2 * D)
    bars[-1] = Bar(P, P + 100, P - D - 1, P - D)
    assert policy(bars, 1, info, P + 200) == Policy("broad", None, P + 2 * D)


def test_freed_slot_and_gap_beyond_target():
    bars = [Bar(P, P, P - 500, P)] * 16
    tape = [(P, P, P - 500, P)] * 80
    tape[65] = (P, P + 2 * D, P - 500, P)
    tape[70] = (P + 2 * D,) * 4
    bars[13] = Bar(P, P + 2 * D, P - 500, P)
    bars[14] = Bar(P + 2 * D, P + 2 * D, P - 500, P)
    tape[75] = (P + 4 * D,) * 4
    bars[15] = Bar(P + 4 * D, P + 4 * D, P - 500, P)
    times = list(range(80))
    # First target fills in the entry block. A subsequent gap clears the next target.
    orders = {i: Setup(1, P - D, 10, 11) for i in (13, 15)}
    args = orders, [(P - 2 * D, P + 2 * D)] * 16, bars, tape, times
    decisions = {
        65: {"regime": "broad", "target": 101},
        75: {"regime": "broad", "target": 103.50},
    }
    original = execute("V7", *args, decisions, high_first=True)
    assert original == simulate("V6", *args)
    assert len(original[0]) == 1
    deals, _ = execute("V8", *args, decisions, high_first=True)
    assert [(t["entry_time"], t["exit_model"], t["exit_time"]) for t in deals] == [
        (65, "broad", 65),
        (75, "gap", 79),
    ]
    assert deals[-1]["entry"] == 104
    assert deals[-1]["exit"] == 100
    assert deals[-1]["reason"] == "session_close"
