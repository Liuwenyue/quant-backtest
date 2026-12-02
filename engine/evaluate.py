"""One pass over the frozen rules. Regime labels are not entry filters.

The second half of the calendar is reported once. Rules are not refit on it.
"""

from __future__ import annotations

import pandas as pd

from engine.constants import REGIME_DOWN, REGIME_UP, TRAIN_SESSIONS


def session_returns(df: pd.DataFrame) -> pd.Series:
    """Open of the first bar to close of the last bar. Uses the raw print, after the session."""
    first = df.groupby("date", sort=False)["open"].first()
    last = df.groupby("date", sort=False)["close"].last()
    return last / first - 1.0


def regime_label(ret: float) -> str:
    if ret > REGIME_UP:
        return "up"
    if ret < REGIME_DOWN:
        return "down"
    return "range"


def by_regime(df: pd.DataFrame, trades: pd.DataFrame, net_col: str = "net_stop") -> pd.DataFrame:
    labels = session_returns(df).map(regime_label)
    if trades.empty:
        return pd.DataFrame(columns=["regime", "trades", "total_net"])
    out = trades.copy()
    out["regime"] = out["date"].map(labels)
    grouped = out.groupby("regime", sort=False)[net_col].agg(["count", "sum"])
    grouped = grouped.rename(columns={"count": "trades", "sum": "total_net"})
    return grouped.reset_index()


def chronological_split(df: pd.DataFrame, trades: pd.DataFrame, net_col: str = "net_stop") -> dict:
    """First TRAIN_SESSIONS define nothing new. The rest is evaluated once."""
    days = list(dict.fromkeys(df["date"].astype(str).tolist()))
    train_days = days[:TRAIN_SESSIONS]
    test_days = days[TRAIN_SESSIONS:]
    train_set = set(train_days)
    test_set = set(test_days)

    def _sum(dates: set[str]) -> float:
        if trades.empty:
            return 0.0
        part = trades[trades["date"].isin(dates)]
        return float(part[net_col].sum()) if len(part) else 0.0

    return {
        "train_dates": train_days,
        "test_dates": test_days,
        "train_trades": int(trades["date"].isin(train_set).sum()) if len(trades) else 0,
        "test_trades": int(trades["date"].isin(test_set).sum()) if len(trades) else 0,
        "train_net": _sum(train_set),
        "test_net": _sum(test_set),
    }
