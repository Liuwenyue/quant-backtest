import pandas as pd
import pytest

from engine.fangfangtu_patterns import Bar, aggregate
from engine.fangfangtu_timing import (
    SecondEntry,
    match,
    oriented_trigger,
    plans,
    replay,
    trigger,
)


def test_tick_outside_rounds_one_full_cent_outward():
    assert trigger(120_7800, 1) == 120_7900
    assert trigger(120_7850, 1) == 120_8000
    assert trigger(120_7800, -1) == 120_7700
    assert trigger(120_7850, -1) == 120_7700
    assert oriented_trigger(100_5000, 1) == 100_5100
    assert oriented_trigger(-100_5000, -1) == -100_4900
    for price in range(100_5000, 100_5100):
        for side in (1, -1):
            level = trigger(price, side)
            assert level % 100 == 0
            assert 100 <= (level - price) * side < 200
            assert oriented_trigger(price * side, side) == level * side


def test_same_minute_entry_and_stop_use_declared_path():
    tape = [[100_0000, 101_0200, 98_9900, 100_0100]] * 5
    assert match(tape, 0, 1, 100_0100, 99_0000, True) == ("filled", 0, 100_0100, True)
    assert match(tape, 0, 1, 100_0100, 99_0000, False) == ("invalidated", 0, None, True)
    assert match(tape, 0, -1, 99_9900, 101_0000, True) == ("invalidated", 0, None, True)
    assert match(tape, 0, -1, 99_9900, 101_0000, False) == ("filled", 0, 99_9900, True)


def test_expiry_gaps_and_first_touch():
    tape = [[10000, 10099, 9901, 10000]] * 5 + [[10300, 10400, 9800, 9900]]
    assert match(tape, 0, 1, 10100, 9900, True) == ("expired", 4, None, False)
    assert match(tape, 1, 1, 10100, 9900, False) == ("filled", 5, 10300, False)
    assert match(tape, 1, -1, 9900, 10100, False) == ("invalidated", 5, None, False)
    tape[3] = [10000, 10100, 9950, 10000]
    assert match(tape, 1, 1, 10100, 9900, True) == ("filled", 3, 10100, False)


@pytest.mark.parametrize("side", [1, -1])
def test_wait_for_failure_then_replace_once_and_consume(side):
    bars = [
        Bar(98, 120, 97, 110),
        Bar(99, 105, 94, 96),
        Bar(96, 107, 95, 105),
        Bar(103, 108, 94, 101),
        Bar(101, 103, 93, 94),
        Bar(94, 102, 92, 98),
        Bar(98, 103, 95, 96),
    ]
    bars = [Bar(*(100 * x for x in (b.o, b.h, b.l, b.c))).oriented(side) for b in bars]
    second = SecondEntry()
    results = [
        second.close(i, bars[i - 1], bars[i], side, side) for i in range(1, len(bars))
    ]
    assert results[:3] == [None] * 3
    assert results[3].first == 2 and results[3].failed == 4
    assert results[3].stop == side * 9200 and results[4].stop == side * 9100
    assert results[5] is None and second.side == 0


def sample():
    rows = pd.DataFrame(
        {
            "time": pd.date_range("2024-11-29 09:30", periods=210, freq="min").strftime(
                "%H:%M"
            ),
            "open": 100.0,
            "high": 100.5,
            "low": 99.5,
            "close": 100.0,
        }
    )
    rows.loc[50, "high"] = 101
    rows.loc[54, "close"] = 99.8
    rows.loc[57, "low"] = 99.49
    return rows


def test_nonempty_prefix_consistency_and_half_session():
    rows = sample()
    bars, _ = aggregate(rows)
    full, _, _ = plans(bars)
    assert 11 in full["V5"]
    for n in range(11, len(bars) + 1):
        prefix, _, _ = plans(bars[:n])
        for version in full:
            assert {i: s for i, s in full[version].items() if i < n} == prefix[version]
    trade = replay("sample", rows)[0]["V5"][0]
    assert trade["entry_time"] == "10:27" and trade["exit_time"] == "12:59"
    assert trade["entry"] == 99.49
    rows.loc[58, "high"] = 102.0
    changed = replay("sample", rows)[0]["V5"][0]
    assert (
        changed["entry_time"] == trade["entry_time"] and changed["exit_time"] == "10:28"
    )
    rows.loc[56, "high"] = 102.0
    assert not replay("sample", rows)[0]["V5"]


def test_history_snapshot_already_unadjusted_session():
    from engine.fangfangtu_expand import PRICE, restore_snapshot

    raw = pd.DataFrame(
        {k: [13.936, 141.0, 13.731] for k in PRICE},
        index=pd.to_datetime(
            ["2022-09-01 15:59", "2022-09-02 09:30", "2022-09-06 09:30"]
        ),
    )
    assert restore_snapshot("NVDA", raw).open.tolist() == pytest.approx(
        [139.36, 141.0, 137.31]
    )
    assert restore_snapshot("GOOGL", raw).equals(raw)


def test_v6_does_not_use_entry_bar_finish_for_risk_or_signal():
    # Trend, pullback, H1, failure, then a losing H2 with a bearish close.
    bars = [(90 + i, 91 + i, 89 + i, 91 + i) for i in range(10)]
    bars.extend([(99, 99, 97, 98), (98, 99.5, 97.1, 99), (98, 99, 96, 98.9)])
    tape = [b for b in bars for _ in range(5)]
    tape.extend(
        [
            (98.9, 99, 97, 98),
            (98, 99.01, 97, 98),
            (98, 99, 97, 98),
            (98, 99, 97, 98),
            (98, 99, 97, 97),
        ]
    )
    rows = pd.DataFrame(tape, columns=["open", "high", "low", "close"])
    rows["time"] = pd.date_range(
        "2024-11-29 09:30", periods=len(rows), freq="min"
    ).strftime("%H:%M")
    old = replay("day", rows)[0]["V6"][0]
    assert (
        old["entry_time"] == "10:36"
        and old["entry"] == 99.01
        and old["structure_stop"] == 95.99
    )
    rows.loc[69, ["high", "low", "close"]] = [104, 90, 102]
    changed = replay("day", rows)[0]["V6"][0]
    for k in ["entry_time", "entry", "structure_stop", "initial_stop", "fraction"]:
        assert old[k] == changed[k]
    assert changed["exit"] == 95.99 and changed["exit_time"] == "10:39"
    rows.loc[65, "low"] = 95.98
    orders = replay("day", rows)[0]
    assert not orders["V6"] and orders["V6_keep"][0]["entry_time"] == "10:36"
