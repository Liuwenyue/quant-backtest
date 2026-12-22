"""Regression checks for independent entry branches and the execution clock."""

import pytest

from engine import fangfangtu_v13 as course
from engine.fangfangtu_patterns import Bar


def bar(o, h, l, c):
    return Bar(*(v * 100 for v in (o, h, l, c)))


@pytest.mark.parametrize("side", [1, -1])
def test_follow_needs_two_closes_and_retest_is_separate(side):
    base = [bar(9900, 10000, 9700, 9900)] * 12
    first = bar(9990, 10030, 9985, 10025)
    second = bar(10025, 10065, 10020, 10060)
    test = bar(10001, 10040, 9995, 10035)
    closed = [b.oriented(side) for b in [*base, first, second, test]]
    assert course.detect(closed[:13], side) is None
    assert course.detect(closed[:14], side).name == "follow"
    assert course.detect(closed, side).name == "retest"
    assert course.detect(closed, -side) is None


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("legs", [1, 2, 3])
def test_distinct_attempts(side, legs):
    bars = [bar(i, i + 12, i - 3, i + 10) for i in range(9700, 9940, 20)]
    for i in range(legs):
        x = 9910 - i * 5
        if i:
            bars.append(bar(x, x + 19, x - 1, x + 16))
        bars.append(bar(x - 6, x + 9, x - 7, x + 8))
    actual = [b.oriented(side) for b in bars]
    signal = course.detect(actual, side)
    assert signal.name == f"pullback_{legs}"
    assert signal.floor == bars[-1].l


@pytest.mark.parametrize("side", [1, -1])
def test_edge_and_congestion(side):
    base = [bar(9980, 10000, 9960, 9970)] * 6 + [bar(9910, 9940, 9900, 9920)] * 6
    base[0] = base[-1]
    base[-2] = base[1]
    signal = bar(9899, 9920, 9895, 9918)
    assert (
        course.detect([b.oriented(side) for b in [*base, signal]], side).name
        == "range_failure"
    )
    assert course.range_failure([*base, signal], "congestion") is None


@pytest.mark.parametrize("side", [1, -1])
def test_reversal_requires_a_second_test_and_rejection(side):
    old = [bar(i, i + 2, i - 12, i - 10) for i in range(10240, 10000, -20)]
    impulse = bar(10030, 10100, 10025, 10095)
    test = bar(10080, 10085, 10010, 10020)
    signal = bar(10025, 10100, 10020, 10097)
    bars = [b.oriented(side) for b in [*old, impulse, test, signal]]
    assert course.detect(bars[:-1], side) is None
    found = course.detect(bars, side)
    assert found.name == "mtr" and found.floor == test.l
    assert found.target == old[0].h
    bars[-2] = bar(10080, 10085, 10000, 10005).oriented(side)
    assert course.detect(bars, side) is None


def test_no_follow_allows_first_retest():
    from engine.fangfangtu_registry import STRATEGIES

    signal = {"step": 1, "decision": "eligible", "pattern": "follow"}
    assert STRATEGIES["V13"].allowed(signal)
    assert not STRATEGIES["V13_no_follow"].allowed(signal)
    assert STRATEGIES["V13_no_follow"].allowed(dict(signal, pattern="retest"))


@pytest.mark.parametrize("high_first,expected", [(True, 0.5), (False, 0.1)])
def test_confirmation_excludes_prior_low_and_exit_minute(high_first, expected):
    from types import SimpleNamespace

    import numpy as np

    from engine.fangfangtu_audit import verify_confirmation

    a = bar(9950, 10040, 9950, 10035)
    b = bar(10035, 10080, 9990, 10075)
    tape = [[995000] * 4] * 4 + [[995000, 1004000, 995000, 1003500]]
    tape += [[1003500, 1006000, 999000, 1005000]] + [
        [1005000, 1008000, 1005000, 1007500]
    ] * 4
    tape += [[980000] * 4]
    times = list(range(11))
    args = ([a, b], tape, times, 1, 1000000, 4)
    assert course.risk_at_confirmation(*args, 9, high_first) == (None, None)
    assert course.risk_at_confirmation(*args, 10, high_first) == (expected, 10)
    row = SimpleNamespace(confirmed_risk=expected, risk_confirmed_at=10, exit_time=10)
    path = np.array(tape)[:, [0, 1, 2, 3] if high_first else [0, 2, 1, 3]]
    verify_confirmation(row, path, times, 4, 1 if high_first else 2, 1000000)
    row.confirmed_risk += 0.01
    with pytest.raises(AssertionError):
        verify_confirmation(row, path, times, 4, 1 if high_first else 2, 1000000)


def test_v14_second_entry_versions_are_nested_by_declared_background():
    from engine.fangfangtu_registry import SECOND_ENTRIES, STRATEGIES

    row = {
        "decision": "eligible",
        "pattern": "strict_second",
        "side": "long",
        "always_in": 1,
        "dir15": 1,
        "dir60": -1,
    }
    assert STRATEGIES["V14_both"].allowed(row)
    assert STRATEGIES["V14_bias"].allowed(row)
    assert not STRATEGIES["V14"].allowed(row)
    assert not STRATEGIES["V14_pullback"].allowed(row)
    row.update(pattern="pullback_2", dir60=1)
    assert STRATEGIES["V14_pullback"].allowed(row)
    assert STRATEGIES["V14"].allowed(row)
    assert STRATEGIES["V14_cross"].cross
    assert all(version in STRATEGIES for version in SECOND_ENTRIES)
    row.update(pattern="follow")
    assert not STRATEGIES["V14"].allowed(row)
