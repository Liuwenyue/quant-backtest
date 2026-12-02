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
from engine.legacy import close_stop_features, run_close_stops


def _features(df: pd.DataFrame, volume: pd.Series) -> pd.DataFrame:
    """Old-loop features. The threshold floor stays the locked 0.004."""
    return close_stop_features(df, volume)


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
