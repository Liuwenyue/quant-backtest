"""Feed the handwritten trades to vectorbt through Portfolio.from_orders.

This is not the prefilter that keeps the first three signals of the day.
Orders come from the stateful close-stop replay of the bundled trades.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def order_arrays(df: pd.DataFrame, trades: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    size = np.zeros(len(df), dtype=float)
    price = df["close"].to_numpy(dtype=float).copy()
    for row in trades.itertuples(index=False):
        sign = 1.0 if row.side == "long" else -1.0
        size[int(row.entry_idx)] += sign
        price[int(row.entry_idx)] = float(row.entry_raw)
        size[int(row.exit_idx)] += -sign
        price[int(row.exit_idx)] = float(row.exit_raw)
    return size, price


def portfolio_from_handwritten(df: pd.DataFrame, trades: pd.DataFrame, fees: float = 0.0):
    import vectorbt as vbt

    close = pd.Series(df["close"].to_numpy(dtype=float), index=pd.to_datetime(df["ts"], utc=True))
    size, price = order_arrays(df, trades)
    # One share must fit in cash. Otherwise vectorbt scales the order and splits the trade.
    return vbt.Portfolio.from_orders(
        close, size, price=price, fees=fees, freq="1min", init_cash=1_000_000
    )
