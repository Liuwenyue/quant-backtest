"""Corrected engine: causal volume, isolated spikes, executable stops.

Rules are the frozen v2 set. Nothing here searches thresholds, stops, or
blackout dates for a higher sample sum. Circuit breakers default to off and
do not supply a threshold.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.breaker import CircuitBreaker, DayState, blocks_entry, note_exit, resolve_breaker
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
from engine.session import session_ends
from engine.snapshot import assert_snapshot_identity
from engine.warmup import warmup_start_index


def add_features(df: pd.DataFrame, *, partial_warmup: bool = False) -> pd.DataFrame:
    """ATR(14) and volume SMA(20). Partial windows are only for the startup table."""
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
    atr_min = 1 if partial_warmup else ATR_WINDOW
    vol_min = 1 if partial_warmup else VOL_SMA_WINDOW
    out["atr"] = tr.rolling(ATR_WINDOW, min_periods=atr_min).mean()
    out["atr_pct"] = out["atr"] / out["exec_close"]
    out["thresh"] = np.maximum(THRESH_FLOOR, ATR_MULTIPLE * out["atr_pct"])
    out["mom15"] = out["exec_close"] / out["exec_close"].shift(MOM_WINDOW) - 1.0
    out.loc[out["date"].to_numpy() != out["date"].shift(MOM_WINDOW).to_numpy(), "mom15"] = np.nan
    out["vol_sma20"] = out["vol_causal"].rolling(VOL_SMA_WINDOW, min_periods=vol_min).mean()
    return out


def bar_signal(row, session_end: str) -> int:
    """Per-bar entry signal. 0 when the bar is not a long or a short."""
    from engine.session import in_signal_window

    if bool(row["isolated_spike"]) or not in_signal_window(str(row["time"]), session_end):
        return 0
    for key in ("mom15", "thresh", "vol_sma20", "vwap", "exec_close", "vol_causal"):
        if pd.isna(row[key]):
            return 0
    if (
        row["mom15"] > row["thresh"]
        and row["exec_close"] > row["vwap"]
        and row["vol_causal"] > VOLUME_MULTIPLE * row["vol_sma20"]
    ):
        return 1
    if (
        row["mom15"] < -row["thresh"]
        and row["exec_close"] < row["vwap"]
        and row["vol_causal"] > VOLUME_MULTIPLE * row["vol_sma20"]
    ):
        return -1
    return 0


def entry_signal(row, session_end: str, *, position: int, enforce_warmup: bool = True) -> int:
    """``bar_signal`` after the startup guard. The guard is causal in ``position``."""
    if enforce_warmup and position < warmup_start_index():
        return 0
    return bar_signal(row, session_end)


def raw_signals(df: pd.DataFrame, *, enforce_warmup: bool = True) -> list[tuple[int, int]]:
    """Entry signals before the daily trade cap and the open-position rule."""
    assert_snapshot_identity(df)
    frame = add_features(df, partial_warmup=not enforce_warmup)
    ends = session_ends(frame["date"], frame["time"])
    found: list[tuple[int, int]] = []
    last = len(frame) - 1
    for i in range(max(last, 0)):
        row = frame.iloc[i]
        day = str(row["date"])
        side = entry_signal(row, ends.get(day, "00:00"), position=i, enforce_warmup=enforce_warmup)
        if side:
            found.append((i, side))
    return found


def run(
    df: pd.DataFrame,
    blackout: set[str] | None = None,
    cost_per_side: float = COST_PER_SIDE,
    *,
    enforce_warmup: bool = True,
    breaker: CircuitBreaker | None = None,
) -> pd.DataFrame:
    """Stateful loop: at most 3 completed trades a day, and only after the prior exit.

    ``enforce_warmup`` drops bars before ATR(14) and volume SMA(20) are both
    complete. ``breaker`` defaults to off with both limits unset.
    """
    assert_snapshot_identity(df)
    breaker = resolve_breaker(breaker)
    frame = add_features(df, partial_warmup=not enforce_warmup)
    ends = session_ends(frame["date"], frame["time"])
    blocked = blackout or set()
    trades: list[dict] = []
    done: dict[str, int] = {}
    states: dict[str, DayState] = {}
    i = 0
    last = len(frame) - 1
    while i < last:
        row = frame.iloc[i]
        day = str(row["date"])
        if day in blocked or done.get(day, 0) >= MAX_COMPLETED_TRADES_PER_DAY:
            i += 1
            continue
        state = states.setdefault(day, DayState())
        if blocks_entry(breaker, state):
            i += 1
            continue
        side = entry_signal(row, ends.get(day, "00:00"), position=i, enforce_warmup=enforce_warmup)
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
        net_stop = net_of_commission(gross_stop, cost_per_side)
        trades.append(
            {
                "date": day,
                "signal_time": str(row["time"]),
                "signal_idx": i,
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
                "net_stop": net_stop,
                "net_close": net_of_commission(gross_close, cost_per_side),
            }
        )
        note_exit(state, stop_reason, net_stop)
        done[day] = done.get(day, 0) + 1
        i = max(exit_idx, close_idx) + 1
    return pd.DataFrame(trades)
