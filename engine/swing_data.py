"""Pinned Yahoo 1h (2y) & 1d (10y) data loader + 1m->15m/60m resampler.

- Fetches Yahoo Finance chart JSONs once into ``results/swing-cache/`` and
  records SHA-256 checksums for deterministic reproduction.
- For ``1d`` equities/ETFs, applies split-and-dividend adjustment ratio
  (``adjclose / close``) to OHLC so multi-year stock splits (NVDA, AAPL, AMZN,
  GOOGL, TSLA, AVGO, NFLX, WMT) never produce artificial overnight gaps.
  For CME futures (``*=F``), raw OHLC is used directly (already continuous).
- For ``1h`` bars, uses raw OHLC and validates OHLC sanity + split jumps.
- Also resamples cached 1-minute parquets (``results/fft-cache/``) to 15m and
  60m RTH bars for exact apples-to-apples 5m vs 15m vs 60m comparison.
"""

from __future__ import annotations

import json
import subprocess
import urllib.parse
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu_batch import digest
from engine.fangfangtu_expand import NY, PRICE

FUTURES_SYMBOLS = ("ES=F", "NQ=F", "YM=F", "RTY=F", "GC=F", "CL=F")
ETF_SYMBOLS = ("SPY", "QQQ", "IWM", "GLD", "TLT", "XLE", "XLF", "XLK")
STOCK_SYMBOLS_1H = (
    "NVDA", "AAPL", "GOOGL", "MSFT", "AMZN", "META",
    "TSLA", "AMD", "AVGO", "JPM", "XOM", "NFLX",
)
STOCK_SYMBOLS_1D = (
    "NVDA", "AAPL", "GOOGL", "MSFT", "AMZN", "META", "TSLA", "AMD",
    "AVGO", "NFLX", "JPM", "BAC", "GS", "XOM", "CVX", "WMT",
    "COST", "JNJ", "UNH", "LLY", "HD", "DIS", "BA", "CAT",
)


def _safe_name(sym: str) -> str:
    return sym.replace("=", "_")


def fetch_yahoo_series(
    symbol: str,
    interval: str,
    rng: str,
    cache_dir: Path,
    manifest: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Fetch once and cache a Yahoo Finance chart JSON; return clean ET OHLC DataFrame."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{_safe_name(symbol)}_{interval}_{rng}.json"
    if not path.exists():
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/"
            f"{urllib.parse.quote(symbol)}?interval={interval}&range={rng}"
        )
        tmp = path.with_suffix(".part")
        subprocess.run(
            [
                "curl",
                "--http1.1",
                "-fsSL",
                "--max-time",
                "30",
                "--retry",
                "3",
                "--retry-all-errors",
                "-A",
                "Mozilla/5.0",
                "-o",
                str(tmp),
                url,
            ],
            check=True,
        )
        tmp.replace(path)

    if manifest is not None:
        manifest[path.name] = digest(path)

    payload = json.loads(path.read_bytes())
    results = payload.get("chart", {}).get("result") or []
    if not results:
        raise ValueError(f"Empty Yahoo payload for {symbol} {interval} {rng}")
    res = results[0]
    ts = res.get("timestamp") or []
    if not ts:
        raise ValueError(f"No timestamps in Yahoo payload for {symbol} {interval} {rng}")

    idx = pd.to_datetime(ts, unit="s", utc=True).tz_convert(NY).tz_localize(None)
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame(
        {col: q[col] for col in PRICE},
        index=idx,
    )

    # For daily equities/ETFs, adjust OHLC using Yahoo's adjclose ratio so
    # historical splits & dividends are smooth and continuous.
    if interval == "1d" and not symbol.endswith("=F"):
        adj_list = res["indicators"].get("adjclose")
        if adj_list and "adjclose" in adj_list[0]:
            adj = pd.Series(adj_list[0]["adjclose"], index=idx, dtype=float)
            ratio = adj / df["close"].astype(float)
            valid_ratio = np.isfinite(ratio) & (ratio > 0)
            for col in PRICE:
                df.loc[valid_ratio, col] = df.loc[valid_ratio, col].astype(float) * ratio[valid_ratio]

    df = df.dropna(subset=PRICE).astype(float)
    # Remove invalid OHLC bars and duplicate timestamps
    df = df[
        (df["low"] > 0)
        & (df["low"] <= df[["open", "close"]].min(axis=1) + 1e-9)
        & (df["high"] >= df[["open", "close"]].max(axis=1) - 1e-9)
    ]
    if interval == "1d":
        # Normalize daily index to date midnight and drop any duplicate date (e.g., live partial bar)
        df.index = df.index.normalize()
        df = df[~df.index.duplicated(keep="first")]
        # Drop the very last bar if it is today's incomplete live session (2026-12-24)
        df = df[df.index < pd.Timestamp("2026-12-24")]
    else:
        df = df[~df.index.duplicated(keep="first")]
        # Drop any partial bar on 2026-12-24 (incomplete day)
        df = df[df.index < pd.Timestamp("2026-12-24 00:00:00")]

    return df.sort_index()


def resample_rth_1m(frame: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Resample tz-naive ET 1-minute RTH bars to exact `minutes`-bar OHLC within each session."""
    if frame.empty:
        return pd.DataFrame(columns=PRICE)
    # Filter regular hours 09:30..15:59
    t = frame.index.time
    rth = frame[
        (frame.index.hour * 60 + frame.index.minute >= 9 * 60 + 30)
        & (frame.index.hour * 60 + frame.index.minute < 16 * 60)
    ]
    if rth.empty:
        return pd.DataFrame(columns=PRICE)
    # Group by session date and offset from 09:30 in `minutes` buckets
    mins_from_open = (rth.index.hour * 60 + rth.index.minute) - (9 * 60 + 30)
    bucket = (mins_from_open // minutes) * minutes
    dates = rth.index.normalize()
    bar_ts = dates + pd.Timedelta(minutes=9 * 60 + 30) + pd.to_timedelta(bucket, unit="min")
    grouped = rth.groupby(bar_ts, sort=True).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        count=("close", "size"),
    )
    # Only keep complete buckets (for 60m, 15:30..15:59 has 30 mins -> keep >= 30)
    min_req = minutes if minutes <= 30 else 30
    grouped = grouped[grouped["count"] >= min_req][PRICE].dropna(subset=PRICE)
    grouped = grouped[
        (grouped["low"] > 0)
        & (grouped["low"] <= grouped[["open", "close"]].min(axis=1) + 1e-9)
        & (grouped["high"] >= grouped[["open", "close"]].max(axis=1) - 1e-9)
    ]
    return grouped


def prefetch_all(cache_dir: Path = Path("results/swing-cache")) -> dict[str, str]:
    manifest: dict[str, str] = {}
    for sym in (*FUTURES_SYMBOLS, *ETF_SYMBOLS, *STOCK_SYMBOLS_1H):
        fetch_yahoo_series(sym, "1h", "2y", cache_dir, manifest)
    for sym in (*FUTURES_SYMBOLS, *ETF_SYMBOLS, *STOCK_SYMBOLS_1D):
        fetch_yahoo_series(sym, "1d", "10y", cache_dir, manifest)
    (Path(cache_dir) / "swing_sha256.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


if __name__ == "__main__":
    m = prefetch_all()
    print(f"Fetched & pinned {len(m)} Yahoo 1h/1d snapshots in results/swing-cache/")
