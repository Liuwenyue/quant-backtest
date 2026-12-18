import pandas as pd
import pytest

from engine.fangfangtu import BUNDLED_SYMBOLS, DEFAULT_SYMBOLS
from engine.fangfangtu_expand import (
    PRICE,
    analyze,
    grid,
    portfolio_curve,
    restore,
    valid_days,
)


def test_default_tech_universe():
    assert DEFAULT_SYMBOLS == ("NVDA", "AAPL", "GOOGL")
    assert BUNDLED_SYMBOLS == ("NVDA",)


def test_calendar_excludes_holidays_and_close_print():
    cal = grid("2023-11-22", "2023-11-24")
    assert list(map(len, cal.values())) == [390, 210]
    assert cal["2023-11-24"][-1].strftime("%H:%M") == "12:59"
    assert grid("2023-03-13", "2023-03-13")["2023-03-13"][0].hour == 9


def test_split_restores_only_old_prices():
    q = pd.DataFrame(
        100.0,
        index=pd.to_datetime(["2024-06-07", "2024-06-10"]),
        columns=PRICE + ["volume"],
    )
    actual = restore("NVDA", q)
    assert actual.high.tolist() == [1000.0, 100.0]
    assert actual.volume.tolist() == [100.0, 100.0]
    assert q.open.tolist() == [100.0, 100.0]


def test_reject_incomplete_or_inconsistent_prices():
    cal = grid("2023-11-24", "2023-11-24")
    q = pd.DataFrame(10.0, index=next(iter(cal.values())), columns=PRICE)
    assert next(valid_days(q.iloc[1:], cal))[2] == "missing timestamp"
    with pytest.raises(ValueError, match="duplicate"):
        list(valid_days(pd.concat([q, q]), cal))
    q.iloc[10, 0] = 11
    assert next(valid_days(q, cal))[2] == "invalid OHLC"
    q.iloc[10, 0] = float("nan")
    assert next(valid_days(q, cal))[2] == "missing price"


def test_equal_daily_budgets_cash_and_initial_peak():
    d = pd.DataFrame(
        {
            "date": ["A", "C", "C"],
            **{k: [-0.2, 0.1, 0.1] for k in ["gross", "net", "one_tick", "low_first"]},
        }
    )
    p = portfolio_curve(d, ["A", "B", "C"], 2)
    assert p.active.tolist() == [1, 0, 2]
    assert p.net_nav.tolist() == pytest.approx([0.9, 0.9, 0.99])
    assert p.drawdown.tolist() == pytest.approx([0.1, 0.1, 0.01])


def test_coverage_boundary_and_zero_trade_days(tmp_path):
    cal = grid("2024-01-02", "2024-01-16")
    assert len(cal) == 10
    q = pd.DataFrame(
        100.0,
        columns=PRICE,
        index=pd.DatetimeIndex([t for day in cal.values() for t in day]),
    )
    analyze("sample", [("A", q.iloc[390:]), ("B", q.iloc[780:])], cal, tmp_path)
    assert pd.read_csv(tmp_path / "sample_coverage.csv").included.tolist() == [
        True,
        False,
    ]
    assert pd.read_csv(tmp_path / "sample_portfolio.csv").net_nav.eq(1).all()
