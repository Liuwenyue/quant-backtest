"""Volume caps and bad prints.

The bundled v3 file caps each bar at 5x the same session's full median.
That median includes bars that have not printed yet. The causal cap uses
only volume from the session open through the current bar.
"""

from __future__ import annotations

import bisect

import numpy as np
import pandas as pd

from engine.constants import CAP_MULTIPLE, SPIKE_JUMP, SPIKE_REVERT_FRACTION, SPIKE_VOLUME_MULTIPLE
from engine.params import CAP_EXPANDING, CAP_MODES, CAP_SAME_SESSION


def expanding_median(values: np.ndarray) -> np.ndarray:
    """Median of values[: i + 1] for each i. Includes the current observation.

    The running buffer is kept sorted. Even counts use the average of the two
    middle values, which is numpy's median. The values match that definition
    on the bundled bar files.
    """
    out = np.empty(len(values), dtype=float)
    buf: list[float] = []
    for i, value in enumerate(values):
        bisect.insort(buf, float(value))
        mid = (i + 1) // 2
        if (i + 1) % 2:
            out[i] = buf[mid]
        else:
            out[i] = (buf[mid - 1] + buf[mid]) / 2.0
    return out


def same_day_median_cap(volume: pd.Series, dates: pd.Series, multiple: float = CAP_MULTIPLE) -> pd.Series:
    """Lookahead cap: 5x the median of the whole session, including later bars."""
    med = volume.groupby(dates).transform("median")
    return pd.Series(np.minimum(volume.to_numpy(), multiple * med.to_numpy()), index=volume.index)


def _session_median(volume: pd.Series, dates: pd.Series) -> pd.Series:
    med = np.empty(len(volume), dtype=float)
    raw = volume.to_numpy(dtype=float)
    # A date slice may retain its original index. NumPy needs positions.
    for pos in dates.groupby(dates, sort=False, dropna=False).indices.values():
        med[pos] = expanding_median(raw[pos])
    return pd.Series(med, index=volume.index)


def causal_expanding_cap(volume: pd.Series, dates: pd.Series, multiple: float = CAP_MULTIPLE) -> pd.Series:
    """Cap at `multiple` times the expanding median through the current bar.

    Earlier bars are not revised when later volume arrives.
    """
    return np.minimum(volume, multiple * _session_median(volume, dates))


def prior_day_median_cap(volume: pd.Series, dates: pd.Series, multiple: float = CAP_MULTIPLE) -> pd.Series:
    """Alternative causal cap: yesterday's session median. The first day is uncapped."""
    daily = volume.groupby(dates).median()
    ordered = list(dict.fromkeys(dates.tolist()))
    prev = {}
    last = None
    for day in ordered:
        prev[day] = last
        last = float(daily.loc[day])
    cap = dates.map(lambda day: np.inf if prev[day] is None else multiple * prev[day])
    return pd.Series(np.minimum(volume.to_numpy(dtype=float), cap.to_numpy(dtype=float)), index=volume.index)


def flag_revert_spikes(
    df: pd.DataFrame,
    jump: float = SPIKE_JUMP,
    revert_fraction: float = SPIKE_REVERT_FRACTION,
    volume_multiple: float = SPIKE_VOLUME_MULTIPLE,
) -> pd.Series:
    """Retrospective audit only. Reversion uses the following open."""
    previous = df.groupby("date")["close"].shift()
    following = df.groupby("date")["open"].shift(-1)
    move = df["close"] - previous
    med = _session_median(df["vol_raw"], df["date"])
    flags = (
        ((move / previous).abs() >= jump)
        & ((df["close"] - following) / move >= revert_fraction)
        & (df["vol_raw"] <= volume_multiple * med)
    )
    return flags.rename("isolated_spike")


def assert_single_feed(df: pd.DataFrame) -> None:
    """Yahoo full-market volume and Alpaca IEX volume are not one sample."""
    if "feed" not in df.columns:
        return
    feeds = {str(v) for v in df["feed"].dropna().unique()}
    if len(feeds) > 1:
        raise ValueError(
            "refusing mixed feeds "
            f"{sorted(feeds)}; Yahoo full-market volume and Alpaca IEX volume "
            "cannot share a VWAP or a volume filter"
        )


def capped_volume(
    volume: pd.Series,
    dates: pd.Series,
    cap_multiple: float = CAP_MULTIPLE,
    cap_mode: str = "expanding",
) -> pd.Series:
    """Volume after one of the two existing caps.

    ``same_session`` is the official full-session median and can see later
    bars. ``expanding`` uses only volume from the session open through the
    current bar, so a prefix of the session does not change when the
    afternoon is appended.
    """
    if cap_mode == CAP_SAME_SESSION:
        return same_day_median_cap(volume, dates, cap_multiple)
    if cap_mode == CAP_EXPANDING:
        return causal_expanding_cap(volume, dates, cap_multiple)
    raise ValueError(f"cap_mode must be one of {CAP_MODES}")


def prepare_prices(df: pd.DataFrame, *, cap_multiple: float = CAP_MULTIPLE) -> pd.DataFrame:
    """Screen the finished bar for a large intrabar move on modest volume.

    Only indicators and new signals use the screen. A standing order can
    execute before the close reveals a suspect print, so fills use raw OHLC.
    """
    assert_single_feed(df)
    from engine.snapshot import SNAPSHOT_COLUMNS, assert_snapshot_identity

    if all(column in df.columns for column in SNAPSHOT_COLUMNS):
        assert_snapshot_identity(df)
    out = df.copy()
    out["date"] = out["date"].astype(str)
    median = _session_median(out["vol_raw"], out["date"])
    move = (out["close"] / out["open"] - 1.0).abs()
    out["isolated_spike"] = (move >= SPIKE_JUMP) & (out["vol_raw"] <= SPIKE_VOLUME_MULTIPLE * median)
    for column in ("open", "high", "low", "close"):
        out[f"exec_{column}"] = out[column]
    out["vol_causal"] = np.minimum(out["vol_raw"], cap_multiple * median)
    out["vol_lookahead"] = same_day_median_cap(out["vol_raw"], out["date"], cap_multiple)
    return out
