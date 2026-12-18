"""Load local bar snapshots. Historical result files are read-only inputs."""

from __future__ import annotations

import hashlib
import re
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd

from engine.calendar import nyse

ROOT = Path(__file__).resolve().parents[1]

BARS_V3 = "NVDA_v3_clean_bars.csv"
TRADES_NO_BLACKOUT = "NVDA_v3_clean_noblackout_trades.csv"
TRADES_BLACKOUT = "NVDA_v3_clean_blackout_trades.csv"
TRADES_VBT_PREFILTER = "NVDA_vbt_trades.csv"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_snapshot(path: Path) -> pd.DataFrame:
    # The collector may replace the file between a hash pass and a parse pass.
    data = path.read_bytes()
    df = pd.read_csv(BytesIO(data))
    df["snapshot_sha256"] = hashlib.sha256(data).hexdigest()
    return df


def load_bars(name: str = BARS_V3) -> pd.DataFrame:
    """Load one bundled bar file and stamp it as a single Yahoo snapshot.

    The timestamp is the last ``ts`` value stored in that file. The package
    does not record a separate download clock. A different file has a different
    sha256, so two files cannot be concatenated into one run.
    """
    path = ROOT / name
    df = _read_snapshot(path)
    if "time_utc" in df:
        raise ValueError("use load_eastmoney for time_utc bars")
    if "date" in df.columns:
        df["date"] = df["date"].astype(str)
    if "time" in df.columns:
        df["time"] = df["time"].astype(str)
    if "vol_raw" not in df.columns:
        df["vol_raw"] = df["volume"]
    df["feed"] = "yahoo"
    df["snapshot_source"] = "yahoo"
    if "ts" in df.columns and len(df):
        df["snapshot_timestamp"] = str(df["ts"].iloc[-1])
    else:
        df["snapshot_timestamp"] = ""
    return df


def load_trades(name: str) -> pd.DataFrame:
    df = pd.read_csv(ROOT / name)
    if "date" in df.columns:
        df["date"] = df["date"].astype(str)
    return df


def trade_summary(df: pd.DataFrame, net_col: str = "net_pct") -> dict:
    net = df[net_col]
    return {
        "trades": int(len(df)),
        "wins": int((net > 0).sum()),
        "win_rate": float((net > 0).mean()) if len(df) else float("nan"),
        "total_net_pct": float(net.sum()),
        "worst_net_pct": float(net.min()) if len(df) else float("nan"),
    }


EASTMONEY_ROOT = Path("~/quant-data/eastmoney")
INTERVALS = ("1m", "5m", "15m", "60m", "1d")


def _eastmoney_times(
    df: pd.DataFrame, interval: str, first: str | None, last: str | None,
) -> pd.DataFrame:
    """Map vendor end stamps to XNYS bar opens, retaining the raw time_utc."""
    utc = pd.to_datetime(df["time_utc"], utc=True, format="ISO8601")
    if utc.isna().any() or not utc.is_monotonic_increasing or utc.duplicated().any():
        raise ValueError("expected unique, increasing time_utc")
    if interval == "1d":
        # pull_em.py encoded the exchange date as midnight at a fixed UTC+8.
        labels = (utc + pd.Timedelta(hours=8)).dt.tz_localize(None)
        if not labels.eq(labels.dt.normalize()).all():
            raise ValueError("expected daily date labels at midnight UTC+8")
    else:
        labels = utc.dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
    # Select trading dates before validating the requested grid and OHLCV.
    keep = pd.Series(True, index=df.index)
    if first is not None:
        keep &= labels >= pd.Timestamp(first)
    if last is not None:
        keep &= labels <= pd.Timestamp(last)
    if not keep.any():
        raise ValueError("no Eastmoney bars in date range")
    df = df.loc[keep].copy()
    utc = utc[keep]
    schedule = nyse().schedule.reindex(labels[keep]).set_axis(df.index)
    if schedule.open.isna().any():
        raise ValueError(f"outside XNYS sessions at {utc[schedule.open.isna()].iloc[0]}")
    if interval == "1d":
        start, end = schedule.open, schedule.close
    else:
        step = pd.Timedelta(minutes=int(interval[:-1]))
        elapsed = utc - schedule.open
        # A 60m series ends with a short bar on regular and early closes.
        aligned = (elapsed % step == pd.Timedelta(0)) | (utc == schedule.close)
        valid = (utc > schedule.open) & (utc <= schedule.close) & aligned
        if not valid.all():
            raise ValueError(f"off-grid {interval} XNYS close at {utc[~valid].iloc[0]}")
        start = schedule.open + (elapsed.dt.ceil(step) - step)
        end = utc
    df["ts"] = start
    df["et"] = start.dt.tz_convert("America/New_York")
    df["date"] = df["et"].dt.strftime("%Y-%m-%d")
    df["time"] = df["et"].dt.strftime("%H:%M")
    df["session_last"] = end == schedule.close
    df["snapshot_timestamp"] = end.iloc[-1].isoformat()
    return df.reset_index(drop=True)


def load_eastmoney(
    symbol: str, interval: str = "1m", *, root: str | Path = EASTMONEY_ROOT,
    start: str | None = None, end: str | None = None,
) -> pd.DataFrame:
    """Read one unadjusted US snapshot. Dates are inclusive XNYS session dates."""
    symbol = symbol.upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*", symbol) or interval not in INTERVALS:
        raise ValueError("invalid Eastmoney symbol or interval")
    df = _read_snapshot(Path(root).expanduser() / f"{symbol}_{interval}.csv")
    columns = ["open", "close", "high", "low", "volume"]
    missing = {"time_utc", *columns} - set(df)
    if df.empty or missing:
        raise ValueError(f"empty Eastmoney file or missing columns {sorted(missing)}")
    df = _eastmoney_times(df, interval, start, end)
    df[columns] = df[columns].apply(pd.to_numeric, errors="raise")
    valid = (
        np.isfinite(df[columns]).all(axis=1) & (df.low > 0) & (df.volume >= 0)
        & df.open.between(df.low, df.high) & df.close.between(df.low, df.high)
    )
    if not valid.all():
        raise ValueError(f"invalid OHLCV at {df.loc[~valid, 'time_utc'].iloc[0]}")
    df["vol_raw"] = df.volume
    df["symbol"] = symbol
    df["interval"] = interval
    df["feed"] = df["snapshot_source"] = "eastmoney"
    return df
