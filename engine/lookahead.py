"""Truncated-series lookahead check.

The comparison is the one freqtrade's lookahead analysis makes: recompute
indicators and the entry signal on a frame cut at t, and compare them with
the same bar in the full frame. freqtrade is not imported. Its helper is
bound to a strategy class and a trading stack, and this backtest does not
place orders.

Residuals must be exactly 0 (``LOOKAHEAD_ATOL``). One exception is predeclared,
not fitted: an isolated spike is confirmed by the next bar's close. When the
cut falls on that bar, the confirming close is absent, so ATR, VWAP, momentum,
and the signal on that bar may differ. The volume SMA and the causal volume
do not use the next close, so their residual is still 0. Any other non-zero
residual fails the check.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.backtest import add_features
from engine.constants import LOOKAHEAD_ATOL, SIGNAL_START, VOLUME_MULTIPLE
from engine.session import session_ends
from engine.warmup import warmup_start_index

PRICE_COLUMNS = ("atr", "vwap", "mom15")
VOLUME_COLUMNS = ("vol_sma20", "vol_causal")


def abs_residual(left, right) -> float:
    left_missing = pd.isna(left)
    right_missing = pd.isna(right)
    if left_missing and right_missing:
        return 0.0
    if left_missing or right_missing:
        return float("inf")
    return abs(float(left) - float(right))


def grid_positions(df: pd.DataFrame, *, stride: int, full_dates: tuple[str, ...] = ()) -> list[int]:
    """Cuts at a stride, at each session edge, and on every bar of ``full_dates``."""
    n = len(df)
    if n == 0:
        return []
    pos = set(range(0, n, max(stride, 1)))
    pos.add(n - 1)
    dates = df["date"].astype(str).tolist()
    previous = None
    full = set(full_dates)
    for i, day in enumerate(dates):
        if day != previous:
            if previous is not None:
                pos.add(i - 1)
            pos.add(i)
            previous = day
        if day in full:
            pos.add(i)
    return sorted(p for p in pos if 0 <= p < n)


def signal_array(frame: pd.DataFrame, ends: dict[str, str], *, enforce_warmup: bool = True) -> np.ndarray:
    """Same predicate as ``entry_signal``, evaluated on the whole frame at once."""
    n = len(frame)
    out = np.zeros(n, dtype=int)
    if n == 0:
        return out
    dates = frame["date"].astype(str).to_numpy()
    times = frame["time"].astype(str).to_numpy()
    window_end = np.array([ends.get(day, "00:00") for day in dates])
    in_window = (times >= SIGNAL_START) & (times <= window_end)
    volume_column = "vol_signal" if "vol_signal" in frame.columns else "vol_causal"
    finite = np.ones(n, dtype=bool)
    for column in ("mom15", "thresh", "vol_sma20", "vwap", "exec_close", volume_column):
        finite &= ~np.isnan(frame[column].to_numpy(dtype=float))
    ready = np.ones(n, dtype=bool)
    if enforce_warmup:
        ready[: warmup_start_index()] = False
    mom = frame["mom15"].to_numpy(dtype=float)
    thresh = frame["thresh"].to_numpy(dtype=float)
    close = frame["exec_close"].to_numpy(dtype=float)
    volume = frame[volume_column].to_numpy(dtype=float)
    average = frame["vol_sma20"].to_numpy(dtype=float)
    eligible = in_window & finite & ready & ~frame["isolated_spike"].to_numpy(dtype=bool)
    long = eligible & (mom > thresh) & (close > frame["vwap"].to_numpy(dtype=float)) & (volume > VOLUME_MULTIPLE * average)
    short = eligible & (mom < -thresh) & (close < frame["vwap"].to_numpy(dtype=float)) & (volume > VOLUME_MULTIPLE * average)
    out[long] = 1
    out[short & ~long] = -1
    return out


def _column_gap(full: pd.DataFrame, trunc: pd.DataFrame, name: str) -> np.ndarray:
    left = full[name].to_numpy(dtype=float)[: len(trunc)]
    right = trunc[name].to_numpy(dtype=float)
    both_missing = np.isnan(left) & np.isnan(right)
    one_missing = np.isnan(left) ^ np.isnan(right)
    gap = np.abs(left - right)
    gap = np.where(both_missing, 0.0, gap)
    return np.where(one_missing, np.inf, gap)


def _peak(gap: np.ndarray, last: bool) -> float:
    part = gap[-1:] if last else gap[:-1]
    if len(part) == 0:
        return 0.0
    return float(np.max(part))


def lookahead_report(df: pd.DataFrame, positions: list[int]) -> pd.DataFrame:
    """Compare full-sample features with each prefix that ends at ``positions``.

    Every bar of the prefix is compared. The columns are arrays, so the cost
    is the feature rebuild rather than a Python loop over bars.
    """
    if not df.index.equals(pd.RangeIndex(len(df))):
        df = df.reset_index(drop=True)
    full = add_features(df)
    ends_full = session_ends(full["date"], full["time"])
    full_signal = signal_array(full, ends_full)
    n = len(df)
    rows: list[dict] = []
    for cut in positions:
        if cut < 0 or cut >= n:
            raise ValueError(f"cut {cut} is outside the frame of {n} bars")
        trunc = add_features(df.iloc[: cut + 1])
        ends_trunc = session_ends(trunc["date"], trunc["time"])
        shared = set(trunc["date"].astype(str))
        window_mismatch = int(any(ends_trunc[day] != ends_full[day] for day in shared))
        trunc_signal = signal_array(trunc, ends_trunc)
        signal_gap = full_signal[: len(trunc)] != trunc_signal
        last_pos = len(trunc) - 1
        cutoff = bool(full["isolated_spike"].iloc[last_pos]) and not bool(trunc["isolated_spike"].iloc[last_pos])
        record = {
            "cut": int(cut),
            "rows_compared": int(len(trunc)),
            "spike_cutoff": cutoff,
            "window_mismatch": window_mismatch,
            "interior_signal_mismatches": int(np.sum(signal_gap[:-1])) if last_pos else 0,
            "last_signal_mismatch": int(bool(signal_gap[-1])),
        }
        for name in PRICE_COLUMNS + VOLUME_COLUMNS:
            gap = _column_gap(full, trunc, name)
            record[f"interior_{name}"] = _peak(gap, last=False)
            record[f"last_{name}"] = _peak(gap, last=True)
        rows.append(record)
    return pd.DataFrame(rows)


def violations(report: pd.DataFrame, atol: float = LOOKAHEAD_ATOL) -> pd.DataFrame:
    """Rows outside a zero residual, aside from the predeclared spike-cut exception."""
    if report.empty:
        return report
    bad_labels = []
    for label, row in report.iterrows():
        interior_bad = (
            row.get("window_mismatch", 0) > 0
            or row["interior_signal_mismatches"] > 0
            or any(row[f"interior_{name}"] > atol for name in PRICE_COLUMNS + VOLUME_COLUMNS)
        )
        volume_bad = any(row[f"last_{name}"] > atol for name in VOLUME_COLUMNS)
        price_bad = any(row[f"last_{name}"] > atol for name in PRICE_COLUMNS) or row["last_signal_mismatch"] > 0
        if interior_bad or volume_bad or (price_bad and not bool(row["spike_cutoff"])):
            bad_labels.append(label)
    return report.loc[bad_labels]


def assert_no_lookahead(report: pd.DataFrame, atol: float = LOOKAHEAD_ATOL) -> None:
    bad = violations(report, atol)
    if not bad.empty:
        raise AssertionError("lookahead residual outside the predeclared range\n" + bad.to_string(index=False))
