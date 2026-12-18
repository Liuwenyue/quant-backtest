import pandas as pd
import pytest

from engine.fangfangtu_context import context, location, prior_range, regime, replay
from engine.fangfangtu_patterns import Bar
from engine.fangfangtu_timing import Setup


def test_split_and_unavailable_yesterday():
    previous = pd.DataFrame({"low": [1160.0, 1180.0], "high": [1190.0, 1210.0]})
    assert prior_range(previous, "NVDA", "2024-06-10") == (1160000, 1210000)
    assert prior_range(previous, "NVDA", "2024-06-11") == (11600000, 12100000)
    assert prior_range(None, "NVDA", "2024-06-11") is None


@pytest.mark.parametrize("side", [1, -1])
def test_two_closes_confirm_break_and_mirrored_trend(side):
    w = [Bar(100 + i, 102 + i, 99 + i, 101 + i).oriented(side) for i in range(12)]
    assert regime(w) == ("tight", side)
    w[-1] = Bar(114, 116, 113, 116).oriented(side)
    assert regime(w) == ("tight", side)
    w[-2] = Bar(111, 114, 110, 114).oriented(side)
    assert regime(w) == ("breakout", side)
    assert regime([w[0]] * 12) == ("congestion", 0)


def test_range_and_channel_have_different_location_rules():
    signal = Bar(104, 110, 103, 109)
    assert location("range", 0, 100, 124, signal, 112) == "pass"
    assert location("range", 0, 100, 124, signal, 113) == "range_position"
    assert location("broad", 1, 100, 124, signal, 113) == "pass"
    assert location("broad", 1, 90, 110, signal, 111) == "shallow_pullback"
    assert location("tight", -1, 100, 124, signal, 112) == "countertrend"


def test_exact_one_r_and_previous_resistance():
    closed = [Bar(10000, 11000, 9000, 10000)] * 12 + [Bar(9800, 10000, 9400, 9990)]
    order = Setup(1, 9200)
    check = context(closed, order, (8900, 11100), None)
    assert check["room_ok"] and check["room_r"] == 1
    assert "opening_level" not in check
    close = context(closed, order, (8900, 11100), (8000, 10500))
    assert (
        close["obstacle"] == "previous"
        and not close["room_ok"]
        and close["rejected_level"]
    )
    flipped = [Bar(30000 - b.o, 30000 - b.l, 30000 - b.h, 30000 - b.c) for b in closed]
    mirrored = context(flipped, Setup(-1, 20800), (18900, 21100), (19500, 22000))
    assert mirrored["room_r"] == close["room_r"] and mirrored["rejected_level"]


def test_opening_boundary_does_not_reject_itself():
    bars = [Bar(10000, 11000, 9000, 10000)] * 18
    before = context(bars, Setup(1, 8900), (8800, 11100), None)
    assert before["opening_level"] == 1.1 and not before["rejected_level"]
    later = context(bars + [bars[-1]], Setup(1, 8900), (8800, 11100), None)
    assert later["rejected_level"]


def test_future_extremes_do_not_affect_screening_or_levels():
    bars = [(90 + i, 91 + i, 89 + i, 91 + i) for i in range(10)]
    bars.extend(
        [
            (99, 99, 97, 98),
            (98, 99.5, 97.1, 99),
            (98, 99, 96, 98.9),
            (98.9, 99.1, 97, 98),
        ]
    )
    data = pd.DataFrame(
        [b for b in bars for _ in range(5)], columns=["open", "high", "low", "close"]
    )
    data["time"] = pd.date_range(
        "2024-01-02 09:30", periods=len(data), freq="min"
    ).strftime("%H:%M")
    row = replay(data, None)[-1][0]
    assert row["good"] and not row["room_ok"] and row["V7_status"] is None
    assert row["V6_good_status"] == "filled"
    data.loc[65:, ["high", "low", "close"]] = [111, 70, 75]
    updated = replay(data, None)[-1][0]
    assert {k: v for k, v in row.items() if not k.endswith("_status")} == {
        k: v for k, v in updated.items() if not k.endswith("_status")
    }


def test_paired_weeks_keeps_the_two_versions_together():
    from engine.fangfangtu_diagnostics import paired_weeks

    rows = pd.DataFrame(
        {
            "symbol": ["portfolio"] * 4,
            "version": ["V6_good", "V7"] * 2,
            "date": ["2024-01-02"] * 2 + ["2024-01-09"] * 2,
            "net": [0.1, 0.1, -0.05, -0.05],
        }
    )
    weeks, spread = paired_weeks(rows, draws=20)
    assert weeks == 2 and list(spread) == [0, 0]
    with pytest.raises(ValueError, match="Unpaired"):
        paired_weeks(rows.iloc[:-1])
