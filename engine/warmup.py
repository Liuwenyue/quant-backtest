"""Startup window for the precommitted ATR and volume-SMA periods.

ATR_WINDOW is 14 and VOL_SMA_WINDOW is 20. A trailing window of length w is
first complete at index w - 1. Bars before the longer of the two windows are
the startup window and must not emit signals. The partial-window pass exists
only so the comparison table can show what that guard removes. It is not a
baseline and it is not a search.
"""

from __future__ import annotations

import pandas as pd

from engine.constants import ATR_WINDOW, VOL_SMA_WINDOW


def warmup_start_index() -> int:
    """First bar index at which both precommitted windows are complete."""
    return max(ATR_WINDOW, VOL_SMA_WINDOW) - 1


def _signals_in_startup(signals: list[tuple[int, int]], start: int) -> int:
    return sum(1 for position, _side in signals if position < start)


def _trades_in_startup(trades: pd.DataFrame, start: int) -> int:
    if trades.empty or "signal_idx" not in trades.columns:
        return 0
    return int((trades["signal_idx"] < start).sum())


def startup_comparison(df: pd.DataFrame) -> pd.DataFrame:
    """One-row table: startup-window signals and trades with and without the guard."""
    from engine.backtest import raw_signals, run

    start = warmup_start_index()
    guarded_signals = raw_signals(df, enforce_warmup=True)
    partial_signals = raw_signals(df, enforce_warmup=False)
    guarded_trades = run(df, enforce_warmup=True)
    partial_trades = run(df, enforce_warmup=False)
    return pd.DataFrame(
        [
            {
                "startup_bars": start,
                "atr_period": ATR_WINDOW,
                "vol_sma_period": VOL_SMA_WINDOW,
                "signals_with_guard": _signals_in_startup(guarded_signals, start),
                "signals_without_guard": _signals_in_startup(partial_signals, start),
                "trades_with_guard": _trades_in_startup(guarded_trades, start),
                "trades_without_guard": _trades_in_startup(partial_trades, start),
                "role": "startup-window comparison, not a baseline",
            }
        ]
    )
