"""Replay the frozen V1 on a pinned historical panel and subsequent Yahoo sessions."""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd

from engine.calendar import nyse
from engine.fangfangtu import DEFAULT_SYMBOLS, FIELDS, metrics, replay_day
from engine.fangfangtu_batch import digest

HISTORY_URL = (
    "https://huggingface.co/datasets/deerfieldgreen/stk-intraday-data-1min/resolve/"
    "74b119ab35207c5cf2e520a9fea83469ce8c6381/data/train-00000-of-00001.parquet"
)
HISTORY_SHA = "7405daae5d8637ad7be7d540b798e8ae9636ae957d99befc30fdb1a40ca1fdb4"
PRICE = ["open", "high", "low", "close"]
SPLITS = {
    "NVDA": ("2024-06-10", 10),
    "TSLA": ("2022-08-25", 3),
    "AVGO": ("2024-07-15", 10),
}
NY = "America/New_York"


def fetch(path, url):
    if not path.exists():
        temp = path.with_suffix(".part")
        subprocess.run(
            [
                "curl",
                "--http1.1",
                "-fsSL",
                "--max-time",
                "240",
                "--retry",
                "3",
                "--retry-all-errors",
                "-A",
                "Mozilla/5.0",
                "-o",
                str(temp),
                url,
            ],
            check=True,
        )
        temp.replace(path)
    return digest(path)


def yahoo(cache, symbol, manifest=None):
    frames = []
    for first, end in [
        ("2026-11-30", "2026-12-07"),
        ("2026-12-07", "2026-12-14"),
        ("2026-12-14", "2026-12-18"),
    ]:
        a, b = (pd.Timestamp(d, tz="UTC").value // 10**9 for d in (first, end))
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1m&period1={a}&period2={b}"
        path = cache / f"{symbol}_{first}.json"
        checksum = fetch(path, url)
        if manifest is not None:
            manifest[path.name] = checksum
        result = json.loads(path.read_bytes())["chart"]["result"][0]
        if (
            result["meta"]["symbol"] != symbol
            or result["meta"]["exchangeTimezoneName"] != NY
        ):
            raise ValueError(f"unexpected Yahoo symbol or timezone in {path}")
        idx = (
            pd.to_datetime(result["timestamp"], unit="s", utc=True)
            .tz_convert(NY)
            .tz_localize(None)
        )
        q = pd.DataFrame(result["indicators"]["quote"][0], index=idx)
        frames.append(q[(idx >= first) & (idx < end)])
    return pd.concat(frames).sort_index()


def grid(first, last):
    cal = nyse()
    return {
        str(s.date()): pd.date_range(
            cal.session_open(s), cal.session_close(s), freq="min", inclusive="left"
        )
        .tz_convert(NY)
        .tz_localize(None)
        for s in cal.sessions_in_range(first, last)
    }


def restore(symbol, frame):
    if symbol in SPLITS:
        day, ratio = SPLITS[symbol]
        frame = frame.copy()
        frame.loc[frame.index < day, PRICE] *= ratio
    return frame


def valid_days(frame, calendar):
    if not frame.index.is_unique:
        raise ValueError("duplicate bars")
    for day, index in calendar.items():
        positions = frame.index.get_indexer(index)
        if (positions < 0).any():
            yield day, None, "missing timestamp"
            continue
        rows = frame.iloc[positions]
        prices = rows[PRICE].to_numpy(float)
        op, hi, lo, cl = prices.T
        if not np.isfinite(prices).all():
            yield day, None, "missing price"
        elif (
            (lo <= 0).any()
            or (lo > np.minimum(op, cl)).any()
            or (hi < np.maximum(op, cl)).any()
        ):
            yield day, None, "invalid OHLC"
        else:
            yield day, rows, ""


def portfolio_curve(daily, calendar, total):
    """Equal daily allocations. Missing symbols' allocations stay in cash."""
    columns = ["gross", "net", "one_tick", "low_first"]
    portfolio = (
        daily.groupby("date")[columns].sum().reindex(calendar, fill_value=0) / total
    )
    portfolio["active"] = daily.groupby("date").size().reindex(calendar, fill_value=0)
    for column in columns:
        portfolio[column + "_nav"] = (1 + portfolio[column]).cumprod()
    portfolio["drawdown"] = 1 - portfolio.net_nav / portfolio.net_nav.cummax().clip(
        lower=1
    )
    return portfolio.rename_axis("date").reset_index()


def analyze(panel, frames, calendar, out):
    records, days, coverage, skipped = [], [], [], []
    clock = pd.date_range("2000-01-01 09:30", periods=390, freq="min").strftime("%H:%M")
    for symbol, frame in frames:
        valid = []
        for day, rows, reason in valid_days(frame, calendar):
            if reason:
                skipped.append((symbol, day, reason))
            else:
                valid.append((day, rows))
        include = len(valid) >= 0.9 * len(calendar)
        coverage.append((symbol, len(valid), len(calendar), include))
        if not include:
            continue
        for day, rows in valid:
            rows = rows.assign(time=clock[: len(rows)])
            deals, ambiguous = replay_day(day, rows)
            alt = replay_day(day, rows, high_first=False)[0] if ambiguous else deals
            records.extend((symbol, *r) for r in deals)
            days.append(
                (
                    symbol,
                    day,
                    len(deals),
                    ambiguous,
                    *[
                        sum(r[FIELDS.index(k)] for r in d)
                        for d, k in [
                            (deals, "gross"),
                            (deals, "net"),
                            (deals, "net_tick"),
                            (alt, "net"),
                        ]
                    ],
                )
            )
    trades = pd.DataFrame(records, columns=["symbol", *FIELDS])
    daily = pd.DataFrame(
        days,
        columns=[
            "symbol",
            "date",
            "trades",
            "ambiguous",
            "gross",
            "net",
            "one_tick",
            "low_first",
        ],
    )
    cov = pd.DataFrame(coverage, columns=["symbol", "valid", "expected", "included"])
    rejected = pd.DataFrame(skipped, columns=["symbol", "date", "reason"])
    if daily.empty:
        raise ValueError("no eligible symbols")
    summary = []
    for symbol, group in daily.groupby("symbol"):
        sub = trades[trades.symbol == symbol]
        summary.append(
            dict(
                symbol=symbol,
                sessions=len(group),
                **metrics(sub),
                long_net=sub.loc[sub.side == "long", "net"].sum(),
                short_net=sub.loc[sub.side == "short", "net"].sum(),
            )
        )
    summary = pd.DataFrame(summary)
    portfolio = portfolio_curve(daily, calendar, len(summary))
    yearly = (1 + portfolio[["gross", "net", "one_tick", "low_first"]]).groupby(
        portfolio.date.str[:4]
    ).prod() - 1
    yearly = yearly.rename_axis("year").reset_index()
    out.mkdir(exist_ok=True, parents=True)
    for name, table in [
        ("trades", trades),
        ("days", daily),
        ("coverage", cov),
        ("excluded_days", rejected),
        ("summary", summary),
        ("portfolio", portfolio),
        ("yearly", yearly),
    ]:
        table.to_csv(out / f"{panel}_{name}.csv", index=False)
    print(
        panel,
        "trades",
        len(trades),
        "wins",
        (trades.net > 0).sum(),
        "ambiguous",
        daily.ambiguous.sum(),
    )
    print(
        summary[
            [
                "symbol",
                "sessions",
                "trades",
                "win_rate",
                "gross",
                "net",
                "one_tick",
                "drawdown",
            ]
        ].to_string(index=False, float_format=lambda x: f"{x:.3%}")
    )
    print(yearly)
    print(
        "daily rebalanced return",
        portfolio.net_nav.iat[-1] - 1,
        "max drawdown",
        portfolio.drawdown.max(),
    )


# These eight sessions in HISTORY_SHA already use pre-split dollar prices.
# Restrict the exceptions to this exact snapshot, never to other data sources.
NVDA_UNADJUSTED = pd.to_datetime(
    [
        "2022-09-02",
        "2023-01-13",
        "2023-04-06",
        "2023-05-26",
        "2023-09-01",
        "2023-12-22",
        "2023-12-29",
        "2024-01-12",
    ]
)


def restore_snapshot(symbol, frame):
    actual = restore(symbol, frame)
    if symbol == "NVDA":
        mask = frame.index.normalize().isin(NVDA_UNADJUSTED)
        actual.loc[mask, PRICE] = frame.loc[mask, PRICE]
    return actual


def historical(cache):
    path = cache / "history.parquet"
    if fetch(path, HISTORY_URL) != HISTORY_SHA:
        raise ValueError("historical file checksum mismatch")
    columns = [
        str(("date", "")),
        *(
            str((symbol, field))
            for symbol in DEFAULT_SYMBOLS
            for field in (*PRICE, "volume")
        ),
    ]
    q = pd.read_parquet(path, columns=columns)
    q.columns = pd.MultiIndex.from_tuples([ast.literal_eval(c) for c in q.columns])
    q.index = q.pop(("date", ""))
    q = q.sort_index()
    for s in DEFAULT_SYMBOLS:
        yield s, restore_snapshot(s, q[s])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path, default=Path("results/fft-tech"))
    parser.add_argument(
        "--panel", choices=["history", "recent", "both"], default="history"
    )
    args = parser.parse_args()
    args.cache.mkdir(exist_ok=True, parents=True)
    if args.panel in ("history", "both"):
        analyze(
            "history",
            historical(args.cache),
            grid("2022-08-02", "2024-08-19"),
            args.out,
        )
    if args.panel in ("recent", "both"):
        manifest = {}
        analyze(
            "recent",
            ((s, yahoo(args.cache, s, manifest)) for s in DEFAULT_SYMBOLS),
            grid("2026-11-30", "2026-12-17"),
            args.out,
        )
        (args.out / "recent_sha256.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True)
        )
