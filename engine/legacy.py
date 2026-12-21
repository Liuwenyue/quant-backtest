"""Replay the bundled v3 close-stop loop on the stored columns.

This is the lookahead-capped, close-checked rule that produced
NVDA_v3_clean_*_trades.csv. It is a baseline lock, not the corrected engine.

Optional stop, target (take-profit), hold, threshold, cap_multiple, and
cap_mode default to the locked rules. Omitting them replays the frame as
stored. ``cap_mode="same_session"`` is the official full-session median.
``cap_mode="expanding"`` is the causal cap and is not a new baseline.
"""

from __future__ import annotations

import math
import numpy as np
import pandas as pd

from engine.clean import capped_volume
from engine.constants import (
    ATR_MULTIPLE,
    ATR_WINDOW,
    CAP_MULTIPLE,
    COST_PER_SIDE,
    MAX_COMPLETED_TRADES_PER_DAY,
    MOM_WINDOW,
    THRESH_FLOOR,
    VOL_SMA_WINDOW,
    VOLUME_MULTIPLE,
)
from engine.costs import net_of_commission
from engine.params import CAP_MODES, CAP_SAME_SESSION, RuleParams, resolve_rules

_FEATURE_COLUMNS = ("open", "high", "low", "close", "date", "time", "volume", "mom15", "thresh", "vwap", "vol_sma20")


def close_stop_features(
    df: pd.DataFrame,
    volume: pd.Series,
    *,
    threshold: float = THRESH_FLOOR,
) -> pd.DataFrame:
    """VWAP, ATR threshold, momentum, and volume SMA on one volume series.

    The windows are the locked v2 windows. ``threshold`` is only the floor.
    """
    out = df[["open", "high", "low", "close", "date", "time"]].copy()
    out["volume"] = volume.to_numpy(dtype=float)
    out["typ"] = (out["high"] + out["low"] + out["close"]) / 3.0
    out["pv"] = out["typ"] * out["volume"]
    out["vwap"] = out.groupby("date")["pv"].cumsum() / out.groupby("date")["volume"].cumsum()
    prev = out["close"].shift(1)
    tr = pd.concat(
        [
            (out["high"] - out["low"]).abs(),
            (out["high"] - prev).abs(),
            (out["low"] - prev).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["atr"] = tr.rolling(ATR_WINDOW).mean()
    out["atr_pct"] = out["atr"] / out["close"]
    out["thresh"] = np.maximum(threshold, ATR_MULTIPLE * out["atr_pct"])
    out["mom15"] = out["close"] / out["close"].shift(MOM_WINDOW) - 1.0
    out.loc[out["date"].to_numpy() != out["date"].shift(MOM_WINDOW).to_numpy(), "mom15"] = np.nan
    out["vol_sma20"] = out["volume"].rolling(VOL_SMA_WINDOW).mean()
    return out


def _raw_volume(df: pd.DataFrame) -> pd.Series:
    if "vol_raw" in df.columns:
        return df["vol_raw"]
    return df["volume"]


def _frame_for_rules(df: pd.DataFrame, rules: RuleParams) -> pd.DataFrame:
    """Use stored columns unless a cap or the threshold floor was requested.

    The official v3 file already holds the same-session cap and the features
    built from it. Passing that cap back in must replay those columns, so
    the rounded trade list does not move.
    """
    if rules.cap_mode is None and rules.cap_multiple == CAP_MULTIPLE and rules.threshold == THRESH_FLOOR:
        return df
    if rules.cap_mode is None and rules.cap_multiple == CAP_MULTIPLE:
        if "atr_pct" not in df.columns:
            raise ValueError("threshold needs atr_pct on the frame, or a cap_mode so features can be rebuilt")
        out = df.copy()
        out["thresh"] = np.maximum(rules.threshold, ATR_MULTIPLE * out["atr_pct"].to_numpy(dtype=float))
        return out
    mode = CAP_SAME_SESSION if rules.cap_mode is None else rules.cap_mode
    raw = _raw_volume(df)
    dates = df["date"].astype(str)
    capped = capped_volume(raw, dates, rules.cap_multiple, mode)
    stored = all(column in df.columns for column in _FEATURE_COLUMNS)
    same_volume = stored and np.allclose(capped.to_numpy(dtype=float), df["volume"].to_numpy(dtype=float))
    if same_volume and rules.threshold == THRESH_FLOOR:
        return df
    if same_volume and "atr_pct" in df.columns:
        out = df.copy()
        out["thresh"] = np.maximum(rules.threshold, ATR_MULTIPLE * out["atr_pct"].to_numpy(dtype=float))
        return out
    return close_stop_features(df, capped, threshold=rules.threshold)


def run_close_stops(
    df: pd.DataFrame,
    blackout: set[str] | None = None,
    *,
    rules: RuleParams | None = None,
    stop: float | None = None,
    target: float | None = None,
    hold: int | None = None,
    threshold: float | None = None,
    cap_multiple: float | None = None,
    cap_mode: str | None = None,
) -> pd.DataFrame:
    """Match v3_clean.py: enter next open, check stops on later closes only.

    New arguments are optional. The no-argument call replays the frame's
    stored columns with the locked stop, take-profit, and hold.
    """
    if "interval" in df and not df["interval"].eq("1m").all():
        raise ValueError("legacy replay requires 1m bars")
    chosen = resolve_rules(
        rules,
        stop=stop,
        target=target,
        hold=hold,
        threshold=threshold,
        cap_multiple=cap_multiple,
        cap_mode=cap_mode,
        default_cap_mode=None,
    )
    frame = _frame_for_rules(df, chosen)
    blackout = blackout or set()
    trades: list[dict] = []
    done: dict[str, int] = {}
    dates = frame["date"].astype(str).to_numpy()
    times = frame["time"].astype(str).to_numpy()
    opens = frame["open"].to_numpy(dtype=float)
    closes = frame["close"].to_numpy(dtype=float)
    volumes = frame["volume"].to_numpy(dtype=float)
    mom15 = frame["mom15"].to_numpy(dtype=float)
    thresh = frame["thresh"].to_numpy(dtype=float)
    vwap = frame["vwap"].to_numpy(dtype=float)
    vol_sma20 = frame["vol_sma20"].to_numpy(dtype=float)
    n_bars = len(frame)
    i = 20
    last = n_bars - chosen.hold - 1
    while i < last:
        day = str(dates[i])
        if day in blackout or done.get(day, 0) >= MAX_COMPLETED_TRADES_PER_DAY:
            i += 1
            continue
        bar_time = str(times[i])
        if not ("10:00" <= bar_time <= "15:30"):
            i += 1
            continue
        mom_val = mom15[i]
        thresh_val = thresh[i]
        sma_val = vol_sma20[i]
        if math.isnan(mom_val) or math.isnan(thresh_val) or math.isnan(sma_val):
            i += 1
            continue
        side = 0
        close_val = closes[i]
        vwap_val = vwap[i]
        vol_val = volumes[i]
        if mom_val > thresh_val and close_val > vwap_val and vol_val > VOLUME_MULTIPLE * sma_val:
            side = 1
        elif mom_val < -thresh_val and close_val < vwap_val and vol_val > VOLUME_MULTIPLE * sma_val:
            side = -1
        if side == 0:
            i += 1
            continue
        entry_idx = i + 1
        entry = float(opens[entry_idx])
        exit_idx = None
        exit_px = None
        reason = "time"
        for j in range(entry_idx + 1, entry_idx + chosen.hold + 1):
            if j >= n_bars or str(dates[j]) != day:
                break
            close = float(closes[j])
            ret = side * (close / entry - 1.0)
            if ret <= -chosen.stop:
                exit_idx, exit_px, reason = j, close, "stop"
                break
            if ret >= chosen.target:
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
                "signal_time": bar_time,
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


def rerun_cap_modes(
    df: pd.DataFrame,
    blackout: set[str] | None = None,
    *,
    rules: RuleParams | None = None,
    stop: float | None = None,
    target: float | None = None,
    hold: int | None = None,
    threshold: float | None = None,
    cap_multiple: float | None = None,
) -> dict[str, pd.DataFrame]:
    """Rerun one close-stop rule on the same bars under both cap modes.

    ``same_session`` is the official full-session median. ``expanding`` is
    the causal median. The expanding result is a diagnostic, not a baseline.
    """
    books: dict[str, pd.DataFrame] = {}
    for mode in CAP_MODES:
        books[mode] = run_close_stops(
            df,
            blackout,
            rules=rules,
            stop=stop,
            target=target,
            hold=hold,
            threshold=threshold,
            cap_multiple=cap_multiple,
            cap_mode=mode,
        )
    return books
