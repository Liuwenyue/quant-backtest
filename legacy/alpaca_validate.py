"""
Alpaca 1-minute data validation — educational only, NOT investment advice.

Purpose: after a Paper Trading API key pair exists, pull 1-minute bars and
flag bars that look broken. Isolated bars are listed. They do not by
themselves fail the rest of the file.

Usage:
    export APCA_API_KEY_ID='...'
    export APCA_API_SECRET_KEY='...'
    python3 legacy/alpaca_validate.py [--symbols NVDA,AAOI]

Keys are read only from those environment variables. If either is unset,
the script exits before any request. Nothing is hardcoded. Nothing in this
file places an order.

Free Basic / Paper data is IEX. That volume is a small slice of the
full-market tape. Do not mix it with Yahoo volume or Yahoo VWAP in one run.
Open minutes can print more than a later minute, so the open window uses a
looser volume check than the rest of the session. Outliers are judged
against that day's median and a rolling median, not one median for the
whole file.
"""
import argparse
from datetime import datetime
import os
import re
import sys

import pandas as pd
import requests

BASE = "https://data.alpaca.markets/v2/stocks/bars"
OUT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
START = "2026-09-01"
END = "2026-11-27"

OPEN_END = "09:44"
OPEN_DAY_MULTIPLE = 30.0
OPEN_ABSOLUTE = 20_000_000
REGULAR_DAY_MULTIPLE = 10.0
REGULAR_ROLL_MULTIPLE = 10.0
ROLL_WINDOW = 20
JUMP = 0.05
ISOLATED_FAIL_FRACTION = 0.05
_SYMBOL_RE = re.compile(r"[A-Z0-9][A-Z0-9.-]*")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REQUIRED_BAR_KEYS = ("t", "o", "h", "l", "c", "v")


def _validate_symbol(symbol: str) -> str:
    cleaned = str(symbol).strip().upper()
    if not cleaned or not _SYMBOL_RE.fullmatch(cleaned):
        raise ValueError(f"invalid symbol {symbol!r}")
    return cleaned


def _validate_date_range(start: str, end: str) -> None:
    if not _DATE_RE.fullmatch(str(start)) or not _DATE_RE.fullmatch(str(end)):
        raise ValueError("start and end must be YYYY-MM-DD dates")
    try:
        start_dt = datetime.strptime(str(start), "%Y-%m-%d").date()
        end_dt = datetime.strptime(str(end), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("start and end must be valid calendar YYYY-MM-DD dates") from exc
    if start_dt > end_dt:
        raise ValueError("start date must not be after end date")


def fetch_rest(symbol, key, secret, start, end):
    """Paginated REST fetch. No order endpoints are called."""
    sym = _validate_symbol(symbol)
    _validate_date_range(start, end)
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    params = {
        "symbols": sym,
        "timeframe": "1Min",
        "start": f"{start}T00:00:00Z",
        "end": f"{end}T23:59:59Z",
        "limit": 10000,
        "feed": "iex",
        "sort": "asc",
    }
    rows = []
    seen_tokens = set()
    while True:
        r = requests.get(BASE, headers=headers, params=params, timeout=30)
        if r.status_code == 401:
            sys.exit("401: key/secret rejected. Check the Paper key pair.")
        if r.status_code == 403:
            sys.exit("403: this key cannot read the IEX feed.")
        r.raise_for_status()
        data = r.json()
        rows.extend(data.get("bars", {}).get(sym, []))
        token = data.get("next_page_token")
        if not token:
            break
        token_str = str(token)
        if token_str in seen_tokens:
            raise RuntimeError(f"repeated next_page_token while fetching IEX bars for {sym}")
        seen_tokens.add(token_str)
        params["page_token"] = token
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    missing = [col for col in _REQUIRED_BAR_KEYS if col not in df.columns]
    if missing:
        raise ValueError(f"IEX bar payload for {sym} missing required fields {missing}")
    df["ts"] = pd.to_datetime(df["t"], utc=True)
    df = df.rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
    df = df.sort_values("ts").reset_index(drop=True)
    et = df["ts"].dt.tz_convert("America/New_York")
    df["et"] = et
    df["date"] = et.dt.strftime("%Y-%m-%d")
    df["time"] = et.dt.strftime("%H:%M")
    df["feed"] = "iex"
    return df[["ts", "open", "high", "low", "close", "volume", "et", "date", "time", "feed"]]


def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["ts"] = pd.to_datetime(out["ts"], utc=True)
    out["et"] = out["ts"].dt.tz_convert("America/New_York")
    out["date"] = out["et"].dt.date.astype(str)
    out["time"] = out["et"].dt.strftime("%H:%M")
    out["day_median"] = out.groupby("date")["volume"].transform("median")
    out["roll_median"] = out.groupby("date")["volume"].transform(
        lambda s: s.rolling(ROLL_WINDOW, min_periods=5).median()
    )
    out["prev_close"] = out.groupby("date")["close"].shift(1)
    return out


def isolated_mask(df: pd.DataFrame) -> pd.Series:
    """True on bars that should be held out of a later study."""
    open_bar = df["time"] <= OPEN_END
    vol_open = open_bar & (
        (df["volume"] > OPEN_DAY_MULTIPLE * df["day_median"]) | (df["volume"] > OPEN_ABSOLUTE)
    )
    vol_regular = (~open_bar) & (
        (df["volume"] > REGULAR_DAY_MULTIPLE * df["day_median"])
        | (df["roll_median"].notna() & (df["volume"] > REGULAR_ROLL_MULTIPLE * df["roll_median"]))
    )
    jump = df["prev_close"].notna() & ((df["close"] / df["prev_close"] - 1.0).abs() > JUMP)
    return vol_open | vol_regular | jump


def check(df: pd.DataFrame, symbol: str) -> dict:
    print(f"\n=== {symbol}: {len(df)} bars ===")
    if df.empty:
        print("FAIL: no bars returned.")
        return {"symbol": symbol, "bars": 0, "isolated": 0, "verdict": "FAIL"}
    prepared = _prepare(df)
    per_day = prepared.groupby("date").size()
    print(
        f"Days: {prepared['date'].nunique()}, bars/day median {per_day.median():.0f}, "
        f"min {per_day.min()}, max {per_day.max()}"
    )
    print(f"Price {prepared['close'].iloc[0]:.2f} -> {prepared['close'].iloc[-1]:.2f}")
    day_total = prepared.groupby("date")["volume"].sum()
    print(
        f"1-min volume: median of daily medians "
        f"{prepared.groupby('date')['day_median'].first().median():,.0f}, "
        f"max bar {prepared['volume'].max():,.0f}, "
        f"daily total median {day_total.median():,.0f}"
    )
    bad = isolated_mask(prepared)
    isolated = prepared.loc[bad, ["ts", "time", "open", "high", "low", "close", "volume"]].copy()
    isolated.insert(0, "symbol", symbol)
    print(f"Isolated bars: {len(isolated)}")
    if len(isolated):
        print(isolated.head(20).to_string(index=False))
    fraction = len(isolated) / len(prepared)
    if fraction > ISOLATED_FAIL_FRACTION:
        verdict = "FAIL"
        print(
            f"VERDICT: FAIL — {fraction:.1%} of bars are isolated. "
            "Do not study this file until the feed is understood."
        )
    elif len(isolated):
        verdict = "PASS_WITH_ISOLATED_BARS"
        print(
            "VERDICT: PASS_WITH_ISOLATED_BARS — hold those bars out. "
            "The rest of the file is not failed. Do not mix this IEX volume with Yahoo volume."
        )
    else:
        verdict = "PASS"
        print("VERDICT: PASS — no isolated bars under the daily and rolling checks.")
    return {
        "symbol": symbol,
        "bars": int(len(prepared)),
        "isolated": int(len(isolated)),
        "verdict": verdict,
        "isolated_rows": isolated,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="NVDA")
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=END)
    args = ap.parse_args(argv)
    key = os.environ.get("APCA_API_KEY_ID")
    secret = os.environ.get("APCA_API_SECRET_KEY")
    if not key or not secret:
        sys.exit(
            "Missing APCA_API_KEY_ID / APCA_API_SECRET_KEY. "
            "No request was sent. Export a Paper key pair if you want a data check. "
            "Do not paste keys into chat or commit them."
        )
    try:
        _validate_date_range(args.start, args.end)
        symbols = [_validate_symbol(s) for s in args.symbols.split(",") if s.strip()]
    except ValueError as exc:
        sys.exit(str(exc))
    if not symbols:
        sys.exit("At least one valid symbol is required.")
    verdicts = []
    for sym in symbols:
        df = fetch_rest(sym, key, secret, args.start, args.end)
        out = os.path.join(OUT_DIR, f"alpaca_{sym}_1m_bars.csv")
        df.to_csv(out, index=False)
        print(f"Saved: {out}")
        result = check(df, sym)
        verdicts.append(result["verdict"])
    failed = [v for v in verdicts if v == "FAIL"]
    print("\nOverall:", "FAIL" if failed else "PASS")
    print("IEX volume stays in its own file. It is not a Yahoo VWAP input.")


if __name__ == "__main__":
    main()
