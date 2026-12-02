"""Load the bundled CSVs. Historical result files are read-only inputs."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]

BARS_V3 = "NVDA_v3_clean_bars.csv"
TRADES_NO_BLACKOUT = "NVDA_v3_clean_noblackout_trades.csv"
TRADES_BLACKOUT = "NVDA_v3_clean_blackout_trades.csv"
TRADES_VBT_PREFILTER = "NVDA_vbt_trades.csv"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_bars(name: str = BARS_V3) -> pd.DataFrame:
    """Load one bundled bar file and stamp it as a single Yahoo snapshot.

    The timestamp is the last ``ts`` value stored in that file. The package
    does not record a separate download clock. A different file has a different
    sha256, so two files cannot be concatenated into one run.
    """
    path = ROOT / name
    digest = sha256(path)
    df = pd.read_csv(path)
    if "date" in df.columns:
        df["date"] = df["date"].astype(str)
    if "time" in df.columns:
        df["time"] = df["time"].astype(str)
    if "vol_raw" not in df.columns:
        df["vol_raw"] = df["volume"]
    df["feed"] = "yahoo"
    df["snapshot_sha256"] = digest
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
