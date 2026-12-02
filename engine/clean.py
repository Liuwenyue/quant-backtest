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


def causal_expanding_cap(volume: pd.Series, dates: pd.Series, multiple: float = CAP_MULTIPLE) -> pd.Series:
    """Cap at `multiple` times the expanding median through the current bar.

    Earlier bars are not revised when later volume arrives.
    """
    cleaned = np.empty(len(volume), dtype=float)
    raw = volume.to_numpy(dtype=float)
    for _, idx in dates.groupby(dates).groups.items():
        pos = np.fromiter(idx, dtype=int)
        med = expanding_median(raw[pos])
        cleaned[pos] = np.minimum(raw[pos], multiple * med)
    return pd.Series(cleaned, index=volume.index)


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
    """Flag a one-bar jump that the next bar gives back, on modest volume.

    The confirming bar is not itself flagged. 'Modest' means the bar's raw
    volume is at most `volume_multiple` times the expanding median through
    that bar, so a real high-volume move is left in place.
    """
    flags = np.zeros(len(df), dtype=bool)
    close = df["close"].to_numpy(dtype=float)
    raw = df["vol_raw"].to_numpy(dtype=float)
    dates = df["date"].astype(str)
    for _, idx in dates.groupby(dates).groups.items():
        pos = np.fromiter(idx, dtype=int)
        if len(pos) < 3:
            continue
        med = expanding_median(raw[pos])
        opens = df["open"].to_numpy(dtype=float)
        for k in range(1, len(pos) - 1):
            i = pos[k]
            prev = close[pos[k - 1]]
            # The dirty print is judged by whether the next bar's open gives it back.
            # A volume cap will not see this: the bundled example prints near the median.
            nxt = opens[pos[k + 1]]
            now = close[i]
            if prev == 0 or not np.isfinite(prev):
                continue
            move = now / prev - 1.0
            if abs(move) < jump:
                continue
            span = now - prev
            if span == 0:
                continue
            reverted = (now - nxt) / span
            if reverted < revert_fraction:
                continue
            if raw[i] > volume_multiple * med[k]:
                continue
            flags[i] = True
    return pd.Series(flags, index=df.index, name="isolated_spike")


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
    """Return a frame with causal volume and spike-neutral prices for indicators.

    Original OHLC columns are kept. Execution prices used for stops ignore an
    isolated spike's high and close. The open of that bar is left as printed,
    because the bad print in the bundled example is the high and the close.
    """
    assert_single_feed(df)
    from engine.snapshot import SNAPSHOT_COLUMNS, assert_snapshot_identity

    if all(column in df.columns for column in SNAPSHOT_COLUMNS):
        assert_snapshot_identity(df)
    out = df.copy()
    out["date"] = out["date"].astype(str)
    out["isolated_spike"] = flag_revert_spikes(out)
    prev_close = out.groupby("date")["close"].shift(1)
    out["exec_open"] = out["open"]
    out["exec_high"] = out["high"]
    out["exec_low"] = out["low"]
    out["exec_close"] = out["close"]
    spike = out["isolated_spike"] & prev_close.notna()
    out.loc[spike, "exec_high"] = prev_close[spike]
    out.loc[spike, "exec_low"] = prev_close[spike]
    out.loc[spike, "exec_close"] = prev_close[spike]
    out["vol_causal"] = causal_expanding_cap(out["vol_raw"], out["date"], cap_multiple)
    out["vol_lookahead"] = same_day_median_cap(out["vol_raw"], out["date"], cap_multiple)
    return out
