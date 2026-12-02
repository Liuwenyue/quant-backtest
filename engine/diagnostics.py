"""Diagnostics that must not be quoted as a new baseline.

The old close-stop loop, with only the volume cap swapped for an expanding
median, prints about +2.25% on the expanded raw file. That number shows the
locked +0.03% depends on a full-session median. It is not an optimization
result and it is not a replacement baseline.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.clean import causal_expanding_cap, same_day_median_cap
from engine.legacy import run_close_stops


def _features(df: pd.DataFrame, volume: pd.Series) -> pd.DataFrame:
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
    out["atr"] = tr.rolling(14).mean()
    out["atr_pct"] = out["atr"] / out["close"]
    out["thresh"] = np.maximum(0.004, 1.5 * out["atr_pct"])
    out["mom15"] = out["close"] / out["close"].shift(15) - 1.0
    out.loc[out["date"].to_numpy() != out["date"].shift(15).to_numpy(), "mom15"] = np.nan
    out["vol_sma20"] = out["volume"].rolling(20).mean()
    return out


def old_loop_with_cap(df: pd.DataFrame, volume: pd.Series) -> pd.DataFrame:
    """Old close-stop loop. Not the corrected fill engine."""
    return run_close_stops(_features(df, volume))


def cap_diagnostics(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Four cap variants of the old loop. None of these replaces +0.03%."""
    volume = df["volume"]
    dates = df["date"].astype(str)
    # Prior-day cap falls back to the expanding cap on the first session,
    # matching the acceptance diagnostic rather than leaving that day uncapped.
    expanding = causal_expanding_cap(volume, dates)
    prior_level = volume.groupby(dates).median().shift(1)
    mapped = dates.map(prior_level)
    prior = pd.Series(
        np.where(mapped.isna(), expanding, np.minimum(volume.to_numpy(dtype=float), 5.0 * mapped.to_numpy(dtype=float))),
        index=volume.index,
    )
    return {
        "fullday": old_loop_with_cap(df, same_day_median_cap(volume, dates)),
        "expanding": old_loop_with_cap(df, expanding),
        "uncapped": old_loop_with_cap(df, volume),
        "prior_day": old_loop_with_cap(df, prior),
    }
