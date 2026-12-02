"""Frozen evaluation and vectorbt orders built from the handwritten trades."""

import pandas as pd

from engine.backtest import run
from engine.constants import ORIGINAL_BLACKOUT, SESSION_BLACKOUT, TRAIN_SESSIONS
from engine.data import BARS_V3, ROOT, load_bars
from engine.evaluate import by_regime, chronological_split
from engine.legacy import run_close_stops
from engine.orders import order_arrays, portfolio_from_handwritten


def test_post_close_earnings_session_stays_in_the_corrected_calendar():
    assert "2026-11-17" in ORIGINAL_BLACKOUT
    assert "2026-11-17" not in SESSION_BLACKOUT
    bars = load_bars()
    plain = run(bars)
    kept = run(bars, blackout=set(SESSION_BLACKOUT))
    dropped = run(bars, blackout=set(ORIGINAL_BLACKOUT))
    assert set(dropped["date"]).isdisjoint(ORIGINAL_BLACKOUT)
    assert set(kept["date"]).isdisjoint(SESSION_BLACKOUT)
    nov17 = set(plain.loc[plain["date"] == "2026-11-17", "signal_time"])
    assert nov17 == set(kept.loc[kept["date"] == "2026-11-17", "signal_time"])
    assert "2026-11-17" not in set(dropped["date"])


def test_corrected_sample_is_a_different_book_from_the_locked_baseline():
    """The corrected path is recorded so it cannot be quietly retuned. It is not the +0.03% baseline."""
    trades = run(load_bars())
    assert len(trades) == 55
    assert round(100 * trades["net_stop"].sum(), 4) == 3.1896
    assert round(100 * trades["net_close"].sum(), 4) == 3.3243
    assert trades["net_close"].min() < -0.0056


def test_split_is_the_calendar_order_and_regimes_cover_the_sample():
    bars = load_bars()
    trades = run(bars)
    split = chronological_split(bars, trades)
    days = list(dict.fromkeys(bars["date"].tolist()))
    assert split["train_dates"] == days[:TRAIN_SESSIONS]
    assert split["test_dates"] == days[TRAIN_SESSIONS:]
    assert split["train_dates"][0] == "2026-11-02"
    assert split["test_dates"][0] == "2026-11-16"
    assert split["train_trades"] + split["test_trades"] == len(trades)
    from engine.evaluate import regime_label, session_returns

    assert set(session_returns(bars).map(regime_label)) == {"up", "down", "range"}
    assert set(by_regime(bars, trades)["regime"]) <= {"up", "down", "range"}


def test_vectorbt_orders_follow_the_handwritten_56_not_the_prefilter():
    bars = pd.read_csv(ROOT / BARS_V3)
    bars["date"] = bars["date"].astype(str)
    trades = run_close_stops(bars)
    assert len(trades) == 56
    size, price = order_arrays(bars, trades)
    assert int((size != 0).sum()) == 112
    pf = portfolio_from_handwritten(bars, trades, fees=0.0)
    readable = pf.trades.records_readable
    assert len(readable) == 56
    assert abs(float(readable["Return"].sum()) - float(trades["gross"].sum())) < 1e-8
    # The prefilter file is 32 trades. This order book is the stateful 56.
    assert len(readable) != 32
