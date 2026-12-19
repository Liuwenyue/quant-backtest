"""Load local bar snapshots. Historical result files are read-only inputs."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import re
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd

from engine.calendar import nyse
from engine.constants import CAP_MULTIPLE, HOLD_BARS, ORIGINAL_BLACKOUT, STOP, TARGET, THRESH_FLOOR
from engine.snapshot import assert_snapshot_identity, tape_of

ROOT = Path(__file__).resolve().parents[1]

BARS_V3 = "NVDA_v3_clean_bars.csv"
TRADES_NO_BLACKOUT = "NVDA_v3_clean_noblackout_trades.csv"
TRADES_BLACKOUT = "NVDA_v3_clean_blackout_trades.csv"
TRADES_VBT_PREFILTER = "NVDA_vbt_trades.csv"

REQUIRED_DATASET_COLUMNS = ("ts", "open", "high", "low", "close", "volume", "date", "time")
DERIVED_DATASET_COLUMNS = ("vol_cap", "typ", "pv", "vwap", "atr", "atr_pct", "thresh", "mom15", "vol_sma20")


@dataclass(frozen=True)
class DatasetSpec:
    """Named local bar snapshot specification. Never opens a network socket."""

    name: str
    relative_path: str
    feed: str
    symbol: str


DATASET_REGISTRY: dict[str, DatasetSpec] = {
    "nvda_v3_clean_yahoo": DatasetSpec(
        name="nvda_v3_clean_yahoo",
        relative_path=BARS_V3,
        feed="yahoo",
        symbol="NVDA",
    ),
}


def get_dataset_spec(name: str) -> DatasetSpec:
    """Look up a registered local dataset by its stable name."""
    if name not in DATASET_REGISTRY:
        raise KeyError(f"unknown dataset {name!r}; registered: {sorted(DATASET_REGISTRY)}")
    return DATASET_REGISTRY[name]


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


def _resolve_local_path(relative_path: str, root: Path) -> Path:
    rel = Path(relative_path)
    if rel.is_absolute():
        raise ValueError("dataset relative_path must be repo-relative, not absolute")
    base = root.resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"dataset path {relative_path!r} escapes root {base}") from exc
    return target


def load_dataset(spec: DatasetSpec | str, *, root: Path = ROOT) -> pd.DataFrame:
    """Read one local file. Stamp sha256, source, timestamp, and feed.

    Never performs network IO. Derived columns on non-bundled files are
    dropped so features and VWAP are recomputed from raw OHLCV.
    """
    resolved = get_dataset_spec(spec) if isinstance(spec, str) else spec
    if not isinstance(resolved, DatasetSpec):
        raise TypeError("spec must be a DatasetSpec or a registered dataset name")
    if not str(resolved.name).strip() or not str(resolved.symbol).strip():
        raise ValueError("dataset spec requires non-empty name and symbol")
    tape = tape_of(resolved.feed)
    path = _resolve_local_path(resolved.relative_path, root)
    df = _read_snapshot(path)
    missing = [column for column in REQUIRED_DATASET_COLUMNS if column not in df.columns]
    if df.empty or missing:
        raise ValueError(f"empty dataset or missing required columns {missing}")
    for stamp_col in ("ts", "date", "time"):
        if df[stamp_col].isna().any() or df[stamp_col].astype(str).str.strip().eq("").any():
            raise ValueError(f"missing or blank {stamp_col} in dataset {resolved.name!r}")
    ts_parsed = pd.to_datetime(df["ts"], utc=True, format="ISO8601")
    if ts_parsed.isna().any() or not ts_parsed.is_monotonic_increasing or ts_parsed.duplicated().any():
        raise ValueError(f"expected unique, increasing ts in dataset {resolved.name!r}")
    if not df["date"].astype(str).str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
        raise ValueError(f"invalid date format in dataset {resolved.name!r}; expected YYYY-MM-DD")
    if not df["time"].astype(str).str.fullmatch(r"\d{2}:\d{2}").all():
        raise ValueError(f"invalid time format in dataset {resolved.name!r}; expected HH:MM")
    et_expected = ts_parsed.dt.tz_convert("America/New_York")
    if not et_expected.dt.strftime("%Y-%m-%d").eq(df["date"].astype(str)).all():
        raise ValueError(f"date column disagrees with America/New_York ts in dataset {resolved.name!r}")
    if not et_expected.dt.strftime("%H:%M").eq(df["time"].astype(str)).all():
        raise ValueError(f"time column disagrees with America/New_York ts in dataset {resolved.name!r}")
    ohlcv = ["open", "high", "low", "close", "volume"]
    df[ohlcv] = df[ohlcv].apply(pd.to_numeric, errors="raise")
    valid = (
        np.isfinite(df[ohlcv]).all(axis=1)
        & (df["low"] > 0)
        & (df["volume"] >= 0)
        & df["open"].between(df["low"], df["high"])
        & df["close"].between(df["low"], df["high"])
    )
    if not valid.all():
        raise ValueError(f"invalid OHLCV in dataset {resolved.name!r} at {df.loc[~valid, 'ts'].iloc[0]}")
    bundled_path = ROOT / BARS_V3
    is_bundled_v3 = bundled_path.exists() and df["snapshot_sha256"].iloc[0] == sha256(bundled_path)
    if not is_bundled_v3:
        drop = [column for column in DERIVED_DATASET_COLUMNS if column in df.columns]
        if drop:
            df = df.drop(columns=drop)
    df["date"] = df["date"].astype(str)
    df["time"] = df["time"].astype(str)
    if "vol_raw" not in df.columns or not is_bundled_v3:
        df["vol_raw"] = df["volume"]
    df["feed"] = tape
    df["snapshot_source"] = tape
    df["snapshot_timestamp"] = str(df["ts"].iloc[-1])
    if tape == "eastmoney":
        df["symbol"] = resolved.symbol.upper()
        if "interval" not in df.columns:
            df["interval"] = "1m"
    assert_snapshot_identity(df)
    return df


def compare_overlap(bars: pd.DataFrame, reference: pd.DataFrame) -> dict[str, int]:
    """Compare close and raw volume on timestamps shared with ``reference``."""
    left_vol = "vol_raw" if "vol_raw" in bars.columns else "volume"
    right_vol = "vol_raw" if "vol_raw" in reference.columns else "volume"
    left = pd.DataFrame(
        {
            "ts_key": pd.to_datetime(bars["ts"], utc=True),
            "close": pd.to_numeric(bars["close"], errors="raise").to_numpy(dtype=float),
            "vol": pd.to_numeric(bars[left_vol], errors="raise").to_numpy(dtype=float),
        }
    )
    right = pd.DataFrame(
        {
            "ts_key": pd.to_datetime(reference["ts"], utc=True),
            "close": pd.to_numeric(reference["close"], errors="raise").to_numpy(dtype=float),
            "vol": pd.to_numeric(reference[right_vol], errors="raise").to_numpy(dtype=float),
        }
    )
    if left["ts_key"].isna().any() or left["ts_key"].duplicated().any():
        raise ValueError("bars contains missing or duplicate timestamps")
    if right["ts_key"].isna().any() or right["ts_key"].duplicated().any():
        raise ValueError("reference contains missing or duplicate timestamps")
    merged = left.merge(right, on="ts_key", how="inner", suffixes=("_left", "_right"))
    if merged.empty:
        return {
            "overlap_bars": 0,
            "overlap_close_mismatches": 0,
            "overlap_volume_mismatches": 0,
        }
    close_diff = ~np.isclose(merged["close_left"], merged["close_right"], rtol=0.0, atol=1e-9)
    vol_diff = ~np.isclose(merged["vol_left"], merged["vol_right"], rtol=0.0, atol=1e-9)
    return {
        "overlap_bars": int(len(merged)),
        "overlap_close_mismatches": int(close_diff.sum()),
        "overlap_volume_mismatches": int(vol_diff.sum()),
    }


def replay_dataset(
    spec: DatasetSpec | str,
    *,
    root: Path = ROOT,
    reference: pd.DataFrame | None = None,
) -> list[dict]:
    """Replay frozen legacy close-stop rules on one local dataset without retuning.

    Reports both the no-blackout and handover-blackout calendars. Only an
    exact match to the bundled v3 sha256 and locked 56/38-trade sums receives
    ``verdict="reproduced_official_book"``; every other file is ``"new_sample"``.
    """
    from engine.legacy import run_close_stops
    from engine.params import CAP_SAME_SESSION

    resolved = get_dataset_spec(spec) if isinstance(spec, str) else spec
    bars = load_dataset(resolved, root=root)
    ref_bars = load_bars(BARS_V3) if reference is None else reference
    overlap = compare_overlap(bars, ref_bars)
    digest = str(bars["snapshot_sha256"].iloc[0])
    bundled_digest = sha256(ROOT / BARS_V3)
    is_bundled = digest == bundled_digest

    rules_locked = {
        "stop": STOP,
        "target": TARGET,
        "hold": HOLD_BARS,
        "threshold": THRESH_FLOOR,
        "cap_multiple": CAP_MULTIPLE,
    }
    calendars = (
        ("none", None, TRADES_NO_BLACKOUT),
        ("handover", set(ORIGINAL_BLACKOUT), TRADES_BLACKOUT),
    )
    replays: dict[str, pd.DataFrame] = {}
    official_matches = is_bundled and overlap["overlap_close_mismatches"] == 0 and overlap["overlap_volume_mismatches"] == 0
    for label, blocked, trade_file in calendars:
        if is_bundled:
            trades = run_close_stops(bars, blocked)
        else:
            trades = run_close_stops(bars, blocked, cap_mode=CAP_SAME_SESSION)
        replays[label] = trades
        if official_matches:
            expected = load_trades(trade_file)
            if len(trades) != len(expected) or not math.isclose(
                float(trades["net_pct"].sum()) if len(trades) else 0.0,
                float(expected["net_pct"].sum()),
                rel_tol=0.0,
                abs_tol=1e-9,
            ):
                official_matches = False

    verdict = "reproduced_official_book" if official_matches else "new_sample"
    reports: list[dict] = []
    for label, _blocked, _trade_file in calendars:
        trades = replays[label]
        reports.append(
            {
                "dataset_name": resolved.name,
                "sha256": digest,
                "feed": str(bars["feed"].iloc[0]),
                "symbol": resolved.symbol,
                "sessions": int(bars["date"].nunique()),
                "first_ts": str(bars["ts"].iloc[0]),
                "last_ts": str(bars["ts"].iloc[-1]),
                "engine": "engine.legacy.run_close_stops",
                "rules_locked": dict(rules_locked),
                "blackout": label,
                "trades": int(len(trades)),
                "sum_net_pct": float(trades["net_pct"].sum()) if len(trades) else 0.0,
                "overlap_bars": overlap["overlap_bars"],
                "overlap_close_mismatches": overlap["overlap_close_mismatches"],
                "overlap_volume_mismatches": overlap["overlap_volume_mismatches"],
                "verdict": verdict,
            }
        )
    return reports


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
