"""Corrected engine: causal volume, isolated spikes, executable stops.

Rules are the frozen v2 set. Nothing here searches thresholds, stops, or
blackout dates for a higher sample sum.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.clean import prepare_prices
from engine.constants import (
    ATR_MULTIPLE,
    ATR_WINDOW,
    COST_PER_SIDE,
    HOLD_BARS,
    MAX_COMPLETED_TRADES_PER_DAY,
    MOM_WINDOW,
    STOP,
    TARGET,
    THRESH_FLOOR,
    VOL_SMA_WINDOW,
    VOLUME_MULTIPLE,
)
from engine.costs import net_of_commission
from engine.fills import walk_exit
from engine.session import in_signal_window, session_ends


def add_features(df: pd.DataFrame) -> pd.DataFrame:
    out = prepare_prices(df)
    out["typ"] = (out["exec_high"] + out["exec_low"] + out["exec_close"]) / 3.0
    out["pv"] = out["typ"] * out["vol_causal"]
    out["vwap"] = out.groupby("date")["pv"].cumsum() / out.groupby("date")["vol_causal"].cumsum()
    prev = out["exec_close"].shift(1)
    tr = pd.concat(
        [
            (out["exec_high"] - out["exec_low"]).abs(),
            (out["exec_high"] - prev).abs(),
            (out["exec_low"] - prev).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["atr"] = tr.rolling(ATR_WINDOW).mean()
    out["atr_pct"] = out["atr"] / out["exec_close"]
    out["thresh"] = np.maximum(THRESH_FLOOR, ATR_MULTIPLE * out["atr_pct"])
    out["mom15"] = out["exec_close"] / out["exec_close"].shift(MOM_WINDOW) - 1.0
    out.loc[out["date"].to_numpy() != out["date"].shift(MOM_WINDOW).to_numpy(), "mom15"] = np.nan
    out["vol_sma20"] = out["vol_causal"].rolling(VOL_SMA_WINDOW).mean()
    return out


def run(
    df: pd.DataFrame,
    blackout: set[str] | None = None,
    cost_per_side: float = COST_PER_SIDE,
) -> pd.DataFrame:
    """Stateful loop: at most 3 completed trades a day, and only after the prior exit."""
    frame = add_features(df)
    ends = session_ends(frame["date"], frame["time"])
    blocked = blackout or set()
    trades: list[dict] = []
    done: dict[str, int] = {}
    i = 20
    last = len(frame) - 1
    while i < last:
        row = frame.iloc[i]
        day = str(row["date"])
        if day in blocked or done.get(day, 0) >= MAX_COMPLETED_TRADES_PER_DAY:
            i += 1
            continue
        if bool(row["isolated_spike"]) or not in_signal_window(str(row["time"]), ends[day]):
            i += 1
            continue
        if pd.isna(row["mom15"]) or pd.isna(row["thresh"]) or pd.isna(row["vol_sma20"]):
            i += 1
            continue
        side = 0
        if row["mom15"] > row["thresh"] and row["exec_close"] > row["vwap"] and row["vol_causal"] > VOLUME_MULTIPLE * row["vol_sma20"]:
            side = 1
        elif row["mom15"] < -row["thresh"] and row["exec_close"] < row["vwap"] and row["vol_causal"] > VOLUME_MULTIPLE * row["vol_sma20"]:
            side = -1
        if side == 0:
            i += 1
            continue
        entry_idx = i + 1
        if str(frame.iloc[entry_idx]["date"]) != day:
            i += 1
            continue
        stop_exit = walk_exit(frame, entry_idx, side, day, "stop", STOP, TARGET, HOLD_BARS)
        close_exit = walk_exit(frame, entry_idx, side, day, "close", STOP, TARGET, HOLD_BARS)
        if stop_exit is None or close_exit is None:
            i += 1
            continue
        exit_idx, stop_px, stop_reason = stop_exit
        close_idx, close_px, close_reason = close_exit
        entry = float(frame.iloc[entry_idx]["exec_open"])
        gross_stop = side * (stop_px / entry - 1.0)
        gross_close = side * (close_px / entry - 1.0)
        trades.append(
            {
                "date": day,
                "signal_time": str(row["time"]),
                "side": "long" if side == 1 else "short",
                "entry_idx": entry_idx,
                "exit_idx": exit_idx,
                "close_exit_idx": close_idx,
                "entry": entry,
                "exit_stop": stop_px,
                "exit_close": close_px,
                "reason_stop": stop_reason,
                "reason_close": close_reason,
                "gross_stop": gross_stop,
                "gross_close": gross_close,
                "net_stop": net_of_commission(gross_stop, cost_per_side),
                "net_close": net_of_commission(gross_close, cost_per_side),
            }
        )
        done[day] = done.get(day, 0) + 1
        i = max(exit_idx, close_idx) + 1
    return pd.DataFrame(trades)
