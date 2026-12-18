"""Pinned, non-overlapping V10 checks. No interpolation or duplicate selection."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_expand import NY, PRICE, fetch, grid, valid_days

BASE = (
    "https://huggingface.co/datasets/mito0o852/OHLCV-1m/resolve/"
    "776328445b7ac6e7815ef3a483e9c8ded1eb6d56/data/"
)
PANELS = ("bridge", "november", "early_nov", "july")


def clean_panel(raw, calendar):
    dates = pd.DatetimeIndex([stamp for idx in calendar.values() for stamp in idx])
    frames = []
    coverage = []
    for symbol in DEFAULT_SYMBOLS:
        frame = raw[raw.ticker == symbol].set_index("timestamp")[PRICE].sort_index()
        frame.index = frame.index.tz_convert(NY).tz_localize(None)
        frame = frame[frame.index.isin(dates)]
        # Remove all conflicting copies. valid_days then rejects that session.
        clean = frame[~frame.index.duplicated(keep=False)]
        unique = frame.index.unique()
        repeated = frame.index[frame.index.duplicated()].unique()
        for day, _, reason in valid_days(clean, calendar):
            ticks = calendar[day]
            duplicates = len(ticks.intersection(repeated))
            coverage.append(
                {
                    "symbol": symbol,
                    "date": day,
                    "minutes": len(ticks),
                    "missing": len(ticks.difference(unique)),
                    "repeated": duplicates,
                    "reason": "duplicate timestamp" if duplicates else reason,
                }
            )
        frames.append((symbol, clean))
    return frames, pd.DataFrame(coverage)


def load_holdout(panel, cache, out=None):
    pinned = (
        Path(__file__).resolve().parents[1]
        / "docs/fangfangtu-results"
        / f"{panel}_sha256.json"
    )
    manifest = json.loads(pinned.read_text())
    parts = []
    if panel in ("bridge", "july"):
        calendar = (
            grid("2024-08-20", "2025-03-27")
            if panel == "bridge"
            else grid("2022-07-18", "2022-07-29")
        )
        for name, digest in manifest.items():
            path = cache / name
            if fetch(path, BASE + name + "?download=true") != digest:
                raise ValueError(f"Snapshot mismatch for {name}")
            parts.append(
                pd.read_parquet(
                    path,
                    columns=["ticker", "timestamp", *PRICE],
                    filters=[("ticker", "in", list(DEFAULT_SYMBOLS))],
                )
            )
    elif panel == "early_nov":
        calendar = grid("2026-11-02", "2026-11-19")
        url = (
            "https://huggingface.co/datasets/marilux-data/us-stocks-1min-daily-bars-sample/resolve/"
            "50e8505e4189485211db93533fe9049ac50a7da2/minute/"
        )
        for name, digest in manifest.items():
            path = cache / name
            if fetch(path, url + name) != digest:
                raise ValueError(f"Snapshot mismatch for {name}")
            df = pd.read_csv(path, parse_dates=["datetime_et"])
            df["timestamp"] = df.datetime_et.dt.tz_localize(NY)
            df["ticker"] = name.split("_")[0]
            parts.append(df)
    elif panel == "november":
        calendar = grid("2026-11-20", "2026-11-27")
        for name, digest in manifest.items():
            symbol, first = name[:-5].split("_")
            end = "2026-11-27" if first == "2026-11-20" else "2026-11-30"
            a, b = (int(pd.Timestamp(d, tz="UTC").timestamp()) for d in (first, end))
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1m&period1={a}&period2={b}"
            path = cache / name
            if fetch(path, url) != digest:
                raise ValueError(f"Snapshot mismatch for {name}")
            data = json.loads(path.read_bytes())["chart"]["result"][0]
            if (
                data["meta"]["symbol"] != symbol
                or data["meta"]["exchangeTimezoneName"] != NY
            ):
                raise ValueError("Unexpected Yahoo metadata")
            df = pd.DataFrame(data["indicators"]["quote"][0])
            df["timestamp"] = pd.to_datetime(data["timestamp"], unit="s", utc=True)
            df["ticker"] = symbol
            parts.append(
                df[
                    df.timestamp.between(
                        pd.Timestamp(first, tz="UTC"),
                        pd.Timestamp(end, tz="UTC"),
                        inclusive="left",
                    )
                ]
            )
    else:
        raise ValueError(panel)
    frames, coverage = clean_panel(pd.concat(parts, ignore_index=True), calendar)
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        if panel == "july":
            _, full_month = clean_panel(
                pd.concat(parts, ignore_index=True), grid("2022-07-01", "2022-07-29")
            )
            full_month.to_csv(out / "july_month.csv", index=False)
        coverage.to_csv(out / f"{panel}_coverage.csv", index=False)
    return frames, calendar, manifest
