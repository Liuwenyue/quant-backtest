"""Feed the handwritten trades to vectorbt through Portfolio.from_orders.

This is not the prefilter that keeps the first three signals of the day.
Orders come from the stateful close-stop replay of the bundled trades.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.costs import validate_commission


def order_arrays(df: pd.DataFrame, trades: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    n = len(df)
    size = np.zeros(n, dtype=float)
    price = df["close"].to_numpy(dtype=float).copy()
    for row in trades.itertuples(index=False):
        if row.side == "long":
            sign = 1.0
        elif row.side == "short":
            sign = -1.0
        else:
            raise ValueError(f"unknown trade side {row.side!r}")
        entry_idx = int(row.entry_idx)
        exit_idx = int(row.exit_idx)
        if not (0 <= entry_idx < n) or not (0 <= exit_idx < n):
            raise IndexError(f"trade bar indices ({entry_idx}, {exit_idx}) out of range for {n} bars")
        size[entry_idx] += sign
        price[entry_idx] = float(row.entry_raw)
        size[exit_idx] += -sign
        price[exit_idx] = float(row.exit_raw)
    return size, price


def portfolio_from_handwritten(df: pd.DataFrame, trades: pd.DataFrame, fees: float = 0.0):
    validate_commission(fees)
    import vectorbt as vbt

    close = pd.Series(df["close"].to_numpy(dtype=float), index=pd.to_datetime(df["ts"], utc=True))
    size, price = order_arrays(df, trades)
    # One share must fit in cash. Otherwise vectorbt scales the order and splits the trade.
    return vbt.Portfolio.from_orders(
        close, size, price=price, fees=fees, freq="1min", init_cash=1_000_000
    )
