import itertools

import pandas as pd
import pytest

from engine.fangfangtu_patterns import (
    Bar,
    Pullback,
    Signal,
    aggregate,
    efficiency,
    replay,
    signals,
    simulate,
    size,
)


def tape():
    return pd.DataFrame(
        {
            "time": pd.date_range("2024-04-01 09:30", periods=65, freq="min").strftime(
                "%H:%M"
            ),
            "open": 100.0,
            "high": 100.5,
            "low": 99.5,
            "close": 100.0,
        }
    )


def test_filter_uses_prior_bars_only():
    rows = tape()
    rows.loc[50, "high"] = 102.0
    rows.loc[51, "low"] = 98.0
    deals, _, _ = replay("sample", rows)
    assert len(deals["V1"]) == 2
    assert not deals["V2"]
    rows.loc[:49, "open"] = 99.5
    rows.loc[4:49:5, "close"] = [99.6 + i * 0.1 for i in range(10)]
    deals, _, _ = replay("sample", rows)
    assert len(deals["V2"]) == 1
    assert deals["V2"][0]["exit"] == deals["V1"][0]["exit"]
    assert deals["V2"][0]["reason"] == "opposite_break"


def test_break_retest_expiry_and_cancel():
    trend = [Bar(i, i + 2, i, i + 1) for i in range(10)]
    assert efficiency(trend) == 1
    pre = trend + [Bar(11, 14, 10, 13)]
    touch = Bar(12, 13, 11, 13)
    quiet = Bar(12, 13, 12, 13)
    assert signals(pre + [touch, quiet])[0]["V3"] == {12: Signal(1)}
    assert not signals(pre + [quiet] * 3 + [touch, quiet])[0]["V3"]
    assert not signals(pre + [Bar(12, 13, 10, 11), touch, quiet])[0]["V3"]


@pytest.mark.parametrize("direction", [1, -1])
def test_second_entry_requires_failed_first(direction):
    sequence = [
        Bar(9900, 11000, 9800, 10100),
        Bar(9900, 10000, 9400, 9600),
        Bar(9600, 10200, 9500, 9900),
        Bar(9900, 10300, 9700, 10100),
        Bar(9900, 10000, 9300, 9400),
        Bar(9500, 10100, 9400, 9900),
    ]
    # Mirror vertically around 10000 to exercise the short side with positive prices.
    bars = (
        sequence
        if direction == 1
        else [Bar(20000 - b.o, 20000 - b.l, 20000 - b.h, 20000 - b.c) for b in sequence]
    )
    pattern = Pullback()
    result = [pattern.step(a, b, direction) for a, b in itertools.pairwise(bars)]
    assert result[:-1] == [None] * 4
    assert result[-1] == Signal(direction, 9200 if direction == 1 else 10800)


def test_false_break_next_open_and_no_future_data():
    rows = tape()
    rows.loc[50, "high"] = 101
    rows.loc[54, "close"] = 99.8
    rows.loc[55, "open"] = 100.21
    rows.loc[60, "high"] = 102.0
    deals, _, _ = replay("sample", rows)
    trade = deals["V5"][0]
    assert (
        trade["entry"] == 100.21
        and trade["entry_time"] == "10:25"
        and trade["side"] == "short"
    )
    assert trade["exit_time"] == "10:30" and trade["exit"] == 101.01
    bars, _ = aggregate(rows)
    for n in range(11, len(bars)):
        for version, full in signals(bars)[0].items():
            assert {i: r for i, r in full.items() if i < n} == signals(bars[:n])[0][
                version
            ]
    rows.loc[51, "low"] = 99
    assert not replay("sample", rows)[0]["V5"]


def test_structure_gap_and_risk_size_use_prior_close():
    rows = tape()
    rows.loc[55, "open"] = 100.4
    rows.loc[56, ["open", "low"]] = [98.0, 97.0]
    _, minutes = aggregate(rows)
    args = (
        {11: Signal(1, 990000)},
        {11: (950000, 1050000), 12: (950000, 1050000)},
        minutes,
        rows,
    )
    trade = simulate("V6", *args)[0]
    assert trade["fraction"] == pytest.approx(0.005 / 0.0108)
    assert trade["exit"] == 98 and trade["reason"] == "structure"
    assert trade["net"] < -0.005
    assert simulate("V6_stop", *args)[0]["net"] * trade["fraction"] == pytest.approx(
        trade["net"]
    )
    assert simulate("V4", *args)[0]["reason"] == "session_close"
    assert size(100, 99.99) == 1
