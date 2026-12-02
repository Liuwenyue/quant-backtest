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
    df = pd.read_csv(ROOT / name)
    if "date" in df.columns:
        df["date"] = df["date"].astype(str)
    if "time" in df.columns:
        df["time"] = df["time"].astype(str)
    if "vol_raw" not in df.columns:
        df["vol_raw"] = df["volume"]
    df["feed"] = "yahoo"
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
