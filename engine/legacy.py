"""Replay the bundled v3 close-stop loop on the stored columns.

This is the lookahead-capped, close-checked rule that produced
NVDA_v3_clean_*_trades.csv. It is a baseline lock, not the corrected engine.
"""

from __future__ import annotations

import pandas as pd

from engine.constants import COST_PER_SIDE, HOLD_BARS, MAX_COMPLETED_TRADES_PER_DAY, STOP, TARGET
from engine.costs import net_of_commission


def run_close_stops(df: pd.DataFrame, blackout: set[str] | None = None) -> pd.DataFrame:
    """Match v3_clean.py: enter next open, check stops on later closes only."""
    blackout = blackout or set()
    trades: list[dict] = []
    done: dict[str, int] = {}
    i = 20
    last = len(df) - HOLD_BARS - 1
    while i < last:
        row = df.iloc[i]
        day = str(row["date"])
        if day in blackout or done.get(day, 0) >= MAX_COMPLETED_TRADES_PER_DAY:
            i += 1
            continue
        if not ("10:00" <= str(row["time"]) <= "15:30"):
            i += 1
            continue
        if pd.isna(row["mom15"]) or pd.isna(row["thresh"]) or pd.isna(row["vol_sma20"]):
            i += 1
            continue
        side = 0
        if row["mom15"] > row["thresh"] and row["close"] > row["vwap"] and row["volume"] > 1.2 * row["vol_sma20"]:
            side = 1
        elif row["mom15"] < -row["thresh"] and row["close"] < row["vwap"] and row["volume"] > 1.2 * row["vol_sma20"]:
            side = -1
        if side == 0:
            i += 1
            continue
        entry_idx = i + 1
        entry = float(df.iloc[entry_idx]["open"])
        exit_idx = None
        exit_px = None
        reason = "time"
        for j in range(entry_idx + 1, entry_idx + HOLD_BARS + 1):
            if j >= len(df) or str(df.iloc[j]["date"]) != day:
                break
            close = float(df.iloc[j]["close"])
            ret = side * (close / entry - 1.0)
            if ret <= -STOP:
                exit_idx, exit_px, reason = j, close, "stop"
                break
            if ret >= TARGET:
                exit_idx, exit_px, reason = j, close, "target"
                break
            exit_idx, exit_px = j, close
        if exit_idx is None or exit_px is None:
            i += 1
            continue
        gross = side * (exit_px / entry - 1.0)
        net = net_of_commission(gross, COST_PER_SIDE)
        trades.append(
            {
                "date": day,
                "signal_time": str(row["time"]),
                "side": "long" if side == 1 else "short",
                "entry_idx": entry_idx,
                "exit_idx": exit_idx,
                "entry": round(entry, 2),
                "exit": round(exit_px, 2),
                "entry_raw": entry,
                "exit_raw": exit_px,
                "reason": reason,
                "gross": gross,
                "gross_pct": round(gross * 100, 3),
                "net_pct": round(net * 100, 3),
            }
        )
        done[day] = done.get(day, 0) + 1
        i = exit_idx + 1
    return pd.DataFrame(trades)
