"""Corrected engine: causal volume, current-bar spike screen, executable stops.

Rules are the frozen v2 set. Nothing here searches thresholds, stops, or
blackout dates for a higher sample sum. Circuit breakers default to off and
do not supply a threshold.

Optional stop, target (take-profit), hold, threshold, cap_multiple, and
cap_mode default to those locked rules. The default cap mode is the causal
expanding median; same_session is the official full-session median.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.breaker import CircuitBreaker, DayState, blocks_entry, note_exit, resolve_breaker
from engine.clean import prepare_prices
from engine.constants import (
    ATR_MULTIPLE,
    ATR_WINDOW,
    CAP_MULTIPLE,
    COST_PER_SIDE,
    MAX_COMPLETED_TRADES_PER_DAY,
    MOM_WINDOW,
    SIGNAL_START,
    THRESH_FLOOR,
    VOL_SMA_WINDOW,
    VOLUME_MULTIPLE,
)
from engine.costs import net_of_commission, validate_commission
from engine.fills import walk_exit, walk_exit_arrays
from engine.params import CAP_EXPANDING, CAP_MODES, CAP_SAME_SESSION, RuleParams, resolve_rules
from engine.session import session_ends
from engine.snapshot import assert_snapshot_identity
from engine.warmup import warmup_start_index


def _bar_minutes(df: pd.DataFrame) -> int:
    if "interval" not in df:
        return 1
    intervals = df["interval"]
    interval = intervals.iloc[0]
    if intervals.isna().any() or interval not in ("1m", "5m", "15m") or not intervals.eq(interval).all():
        raise ValueError("15-minute momentum requires a single 1m, 5m or 15m interval")
    return int(interval[:-1])


def add_features(
    df: pd.DataFrame,
    *,
    partial_warmup: bool = False,
    threshold: float = THRESH_FLOOR,
    cap_multiple: float = CAP_MULTIPLE,
    cap_mode: str = CAP_EXPANDING,
) -> pd.DataFrame:
    """ATR(14) and volume SMA(20). Partial windows are only for the startup table.

    ``cap_mode="expanding"`` keeps the causal volume. ``same_session`` uses
    the official full-session median for VWAP and the volume filter. The
    default is the causal cap already locked for this engine.
    """
    if cap_mode not in CAP_MODES:
        raise ValueError(f"cap_mode must be one of {CAP_MODES}")
    out = prepare_prices(df, cap_multiple=cap_multiple)
    minutes = _bar_minutes(out)
    lookback = MOM_WINDOW // minutes
    # Gaps would turn a fixed horizon into an arbitrary holding period.
    time_vals = out["time"].to_numpy()
    clock = np.fromiter(
        (int(val[:2]) * 60 + int(val[3:]) for val in time_vals),
        dtype=np.int32,
        count=len(time_vals),
    )
    date_vals = out["date"].to_numpy()
    same_day = date_vals[1:] == date_vals[:-1] if len(date_vals) > 1 else np.empty(0, dtype=bool)
    if not out["date"].is_monotonic_increasing or (same_day & (np.diff(clock) != minutes)).any():
        raise ValueError("expected ordered, contiguous intraday bars")
    if cap_mode == CAP_SAME_SESSION:
        out["vol_signal"] = out["vol_lookahead"]
    else:
        out["vol_signal"] = out["vol_causal"]
    # The open is already known, even on the first bar of a session.
    suspect = out["isolated_spike"]
    high = out["high"].mask(suspect, out["open"])
    low = out["low"].mask(suspect, out["open"])
    close = out["close"].mask(suspect, out["open"])
    out["typ"] = (high + low + close) / 3.0
    out["pv"] = out["typ"] * out["vol_signal"]
    out["vwap"] = out.groupby("date")["pv"].cumsum() / out.groupby("date")["vol_signal"].cumsum()
    high_arr = high.to_numpy(dtype=float)
    low_arr = low.to_numpy(dtype=float)
    close_arr = close.to_numpy(dtype=float)
    prev_arr = np.empty_like(close_arr)
    if len(close_arr):
        prev_arr[0] = np.nan
        prev_arr[1:] = close_arr[:-1]
    tr_arr = np.fmax(
        np.abs(high_arr - low_arr),
        np.fmax(np.abs(high_arr - prev_arr), np.abs(low_arr - prev_arr)),
    )
    tr = pd.Series(tr_arr, index=out.index)
    atr_min = 1 if partial_warmup else ATR_WINDOW
    vol_min = 1 if partial_warmup else VOL_SMA_WINDOW
    out["atr"] = tr.rolling(ATR_WINDOW, min_periods=atr_min).mean()
    out["atr_pct"] = out["atr"] / close
    out["thresh"] = np.maximum(threshold, ATR_MULTIPLE * out["atr_pct"])
    out["mom15"] = close / close.shift(lookback) - 1.0
    out.loc[out["date"].to_numpy() != out["date"].shift(lookback).to_numpy(), "mom15"] = np.nan
    out["vol_sma20"] = out["vol_signal"].rolling(VOL_SMA_WINDOW, min_periods=vol_min).mean()
    return out


def bar_signal(row, session_end: str) -> int:
    """Per-bar entry signal. 0 when the bar is not a long or a short."""
    from engine.session import in_signal_window

    if bool(row["isolated_spike"]) or not in_signal_window(str(row["time"]), session_end):
        return 0
    for key in ("mom15", "thresh", "vol_sma20", "vwap", "exec_close", "vol_signal"):
        if pd.isna(row[key]):
            return 0
    if (
        row["mom15"] > row["thresh"]
        and row["exec_close"] > row["vwap"]
        and row["vol_signal"] > VOLUME_MULTIPLE * row["vol_sma20"]
    ):
        return 1
    if (
        row["mom15"] < -row["thresh"]
        and row["exec_close"] < row["vwap"]
        and row["vol_signal"] > VOLUME_MULTIPLE * row["vol_sma20"]
    ):
        return -1
    return 0


def entry_signal(row, session_end: str, *, position: int, enforce_warmup: bool = True) -> int:
    """``bar_signal`` after the startup guard. The guard is causal in ``position``."""
    if enforce_warmup and position < warmup_start_index():
        return 0
    return bar_signal(row, session_end)


def _signal_codes(frame: pd.DataFrame, ends: dict[str, str], *, enforce_warmup: bool = True) -> np.ndarray:
    """Vectorized equivalent of ``entry_signal`` matching every bar bit-for-bit."""
    n_bars = len(frame)
    out = np.zeros(n_bars, dtype=np.int8)
    if n_bars == 0:
        return out
    dates = frame["date"].astype(str)
    times = frame["time"].astype(str).to_numpy()
    unique_ends = set(ends.values())
    if len(unique_ends) == 1 and set(dates.unique()).issubset(ends):
        window_end = next(iter(unique_ends))
    else:
        window_end = dates.map(ends).fillna("00:00").to_numpy()
    in_window = (times >= SIGNAL_START) & (times <= window_end)
    mom = frame["mom15"].to_numpy(dtype=float)
    thresh = frame["thresh"].to_numpy(dtype=float)
    vol_sma20 = frame["vol_sma20"].to_numpy(dtype=float)
    vwap = frame["vwap"].to_numpy(dtype=float)
    close = frame["exec_close"].to_numpy(dtype=float)
    volume = frame["vol_signal"].to_numpy(dtype=float)
    eligible = (
        in_window
        & ~frame["isolated_spike"].to_numpy(dtype=bool)
        & ~(np.isnan(mom) | np.isnan(thresh) | np.isnan(vol_sma20) | np.isnan(vwap) | np.isnan(close) | np.isnan(volume))
    )
    if enforce_warmup:
        eligible[: warmup_start_index()] = False
    vol_ok = eligible & (volume > VOLUME_MULTIPLE * vol_sma20)
    out[vol_ok & (mom > thresh) & (close > vwap)] = 1
    out[vol_ok & (mom < -thresh) & (close < vwap)] = -1
    return out


def raw_signals(
    df: pd.DataFrame,
    *,
    enforce_warmup: bool = True,
    threshold: float = THRESH_FLOOR,
    cap_multiple: float = CAP_MULTIPLE,
    cap_mode: str = CAP_EXPANDING,
) -> list[tuple[int, int]]:
    """Entry signals before the daily trade cap and the open-position rule."""
    assert_snapshot_identity(df)
    frame = add_features(
        df,
        partial_warmup=not enforce_warmup,
        threshold=threshold,
        cap_multiple=cap_multiple,
        cap_mode=cap_mode,
    )
    ends = session_ends(frame["date"], frame["time"])
    codes = _signal_codes(frame, ends, enforce_warmup=enforce_warmup)
    return [(int(idx), int(codes[idx])) for idx in np.flatnonzero(codes)]


def run(
    df: pd.DataFrame,
    blackout: set[str] | None = None,
    cost_per_side: float = COST_PER_SIDE,
    *,
    enforce_warmup: bool = True,
    breaker: CircuitBreaker | None = None,
    rules: RuleParams | None = None,
    stop: float | None = None,
    target: float | None = None,
    hold: int | None = None,
    threshold: float | None = None,
    cap_multiple: float | None = None,
    cap_mode: str | None = None,
) -> pd.DataFrame:
    """Stateful loop: at most 3 completed trades a day, and only after the prior exit.

    ``enforce_warmup`` drops bars before ATR(14) and volume SMA(20) are both
    complete. ``breaker`` defaults to off with both limits unset. A limit
    does not turn its switch on. Stop, take-profit, hold, threshold, the
    volume-cap multiple, and cap mode are optional and default to the locked
    rules. Hold is in minutes for intraday runs. The default cap is the causal expanding median.
    """
    assert_snapshot_identity(df)
    validate_commission(cost_per_side)
    chosen = resolve_rules(
        rules,
        stop=stop,
        target=target,
        hold=hold,
        threshold=threshold,
        cap_multiple=cap_multiple,
        cap_mode=cap_mode,
        default_cap_mode=CAP_EXPANDING,
    )
    # The frozen 15-minute horizons are elapsed time. ATR and volume SMA
    # remain bar windows, so coarse replays are separate diagnostics.
    minutes = _bar_minutes(df)
    if chosen.hold % minutes:
        raise ValueError("hold in minutes must be divisible by the bar interval")
    hold_bars = chosen.hold // minutes
    breaker = resolve_breaker(breaker)
    frame = add_features(
        df,
        partial_warmup=not enforce_warmup,
        threshold=chosen.threshold,
        cap_multiple=chosen.cap_multiple,
        cap_mode=chosen.cap_mode,
    )
    ends = session_ends(frame["date"], frame["time"])
    codes = _signal_codes(frame, ends, enforce_warmup=enforce_warmup)
    dates = frame["date"].astype(str).to_numpy()
    times = frame["time"].astype(str).to_numpy()
    opens = frame["exec_open"].to_numpy(dtype=float)
    highs = frame["exec_high"].to_numpy(dtype=float)
    lows = frame["exec_low"].to_numpy(dtype=float)
    closes = frame["exec_close"].to_numpy(dtype=float)
    session_last = (
        frame["session_last"].fillna(False).to_numpy(dtype=bool)
        if "session_last" in frame.columns
        else None
    )
    blocked = blackout or set()
    trades: list[dict] = []
    done: dict[str, int] = {}
    states: dict[str, DayState] = {}
    i = 0
    last = len(frame) - 1
    while i < last:
        day = str(dates[i])
        if day in blocked or done.get(day, 0) >= MAX_COMPLETED_TRADES_PER_DAY:
            i += 1
            continue
        state = states.setdefault(day, DayState())
        if blocks_entry(breaker, state):
            i += 1
            continue
        side = int(codes[i])
        if side == 0:
            i += 1
            continue
        entry_idx = i + 1
        if str(dates[entry_idx]) != day:
            i += 1
            continue
        stop_exit = walk_exit_arrays(
            dates, opens, highs, lows, closes, session_last,
            entry_idx, side, day, "stop", chosen.stop, chosen.target, hold_bars,
        )
        close_exit = walk_exit_arrays(
            dates, opens, highs, lows, closes, session_last,
            entry_idx, side, day, "close", chosen.stop, chosen.target, hold_bars,
        )
        if stop_exit is None or close_exit is None:
            # The position is still open at the cut. Do not reuse its bars.
            while i < last and str(dates[i]) == day:
                i += 1
            continue
        exit_idx, stop_px, stop_reason = stop_exit
        close_idx, close_px, close_reason = close_exit
        entry = float(opens[entry_idx])
        gross_stop = side * (stop_px / entry - 1.0)
        gross_close = side * (close_px / entry - 1.0)
        net_stop = net_of_commission(gross_stop, cost_per_side)
        trades.append(
            {
                "date": day,
                "signal_time": str(times[i]),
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


def rerun_cap_modes(
    df: pd.DataFrame,
    blackout: set[str] | None = None,
    cost_per_side: float = COST_PER_SIDE,
    *,
    enforce_warmup: bool = True,
    breaker: CircuitBreaker | None = None,
    rules: RuleParams | None = None,
    stop: float | None = None,
    target: float | None = None,
    hold: int | None = None,
    threshold: float | None = None,
    cap_multiple: float | None = None,
) -> dict[str, pd.DataFrame]:
    """Rerun the corrected loop on the same bars under both cap modes.

    ``expanding`` is the causal default of this engine. ``same_session`` is
    the official full-session median. Neither call replaces the locked
    56-trade book.
    """
    books: dict[str, pd.DataFrame] = {}
    for mode in CAP_MODES:
        books[mode] = run(
            df,
            blackout,
            cost_per_side,
            enforce_warmup=enforce_warmup,
            breaker=breaker,
            rules=rules,
            stop=stop,
            target=target,
            hold=hold,
            threshold=threshold,
            cap_multiple=cap_multiple,
            cap_mode=mode,
        )
    return books
