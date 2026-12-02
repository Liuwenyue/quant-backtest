"""
Alpaca 1-minute data validation — educational only, NOT investment advice.

Purpose: after the user finishes Alpaca registration and generates a
Paper Trading API key pair, pull NVDA (and optionally AAOI) 1-minute bars
for ~3 months and check whether the volume is sane — the exact failure
that poisoned the Yahoo backtests (Yahoo: median 1-min volume 550k,
max 644M in one minute, 272 bars >5M, volume changed on re-pull).

Usage:
    pip install alpaca-py pandas requests   # alpaca-py optional; REST fallback works without it
    export APCA_API_KEY_ID='PK...'          # Paper key ID — never paste into chat
    export APCA_API_SECRET_KEY='...'        # Paper secret — shown only once by Alpaca
    python3 workspace/quant-demo/alpaca_validate.py [--symbols NVDA,AAOI]

Keys are read ONLY from environment variables. Nothing is hardcoded,
nothing is sent anywhere except data.alpaca.markets.

What "pass" means here:
  - No 1-min bar with volume > 5M (NVDA full-day volume is ~200-300M;
    a single minute cannot plausibly print 600M).
  - No bar with volume > 10x that day's median 1-min volume.
  - Re-pull stability is checked by the caller (run twice, diff the CSVs).
  - Price is checked for intraday gaps >5% between consecutive minutes
    (excluding the first bar of the day, where overnight gaps are real).
Free Basic / Paper Only is IEX-only data (~2-3% of US volume), so absolute
volume WILL be much smaller than Yahoo daily volume. That is expected:
use Alpaca volume only for relative comparisons within Alpaca, not for
VWAP against full-market volume, and never mix the two sources in one run.
"""
import argparse
import os
import sys
from datetime import datetime, timezone

import pandas as pd
import requests

BASE = "https://data.alpaca.markets/v2/stocks/bars"
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)))
START = "2026-09-01"
END = "2026-11-27"  # last trading day covered by the Yahoo v2/v3 runs


def fetch_rest(symbol, key, secret, start, end):
    """Paginated REST fetch; works without alpaca-py installed."""
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    params = {
        "symbols": symbol,
        "timeframe": "1Min",
        "start": f"{start}T00:00:00Z",
        "end": f"{end}T23:59:59Z",
        "limit": 10000,
        "feed": "iex",  # free Basic / Paper Only = IEX only; say so explicitly
        "sort": "asc",
    }
    rows = []
    while True:
        r = requests.get(BASE, headers=headers, params=params, timeout=30)
        if r.status_code == 401:
            sys.exit("401: key/secret rejected — check the Paper key pair, "
                     "or regenerate it (secret is shown only once).")
        if r.status_code == 403:
            sys.exit("403: this key has no market-data access for this feed — "
                     "confirm the account is Paper Trading / Basic.")
        r.raise_for_status()
        data = r.json()
        rows.extend(data.get("bars", {}).get(symbol, []))
        token = data.get("next_page_token")
        if not token:
            break
        params["page_token"] = token
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["ts"] = pd.to_datetime(df["t"], utc=True)
    df = df.rename(columns={"o": "open", "h": "high", "l": "low",
                            "c": "close", "v": "volume"})
    return df[["ts", "open", "high", "low", "close", "volume"]].sort_values("ts")


def check(df, symbol):
    print(f"\n=== {symbol}: {len(df)} bars ===")
    if df.empty:
        print("FAIL: no bars returned.")
        return False
    df["et"] = df["ts"].dt.tz_convert("America/New_York")
    df["date"] = df["et"].dt.date
    per_day = df.groupby("date").size()
    print(f"Days: {df['date'].nunique()}, bars/day median {per_day.median():.0f}, "
          f"min {per_day.min()}, max {per_day.max()}")
    print(f"Price {df['close'].iloc[0]:.2f} -> {df['close'].iloc[-1]:.2f}")
    med_vol = df["volume"].median()
    max_vol = df["volume"].max()
    day_total = df.groupby("date")["volume"].sum()
    print(f"1-min volume: median {med_vol:,.0f}, max {max_vol:,.0f}, "
          f"daily total median {day_total.median():,.0f}")
    bad_abs = (df["volume"] > 5_000_000).sum()
    bad_rel = (df["volume"] > 10 * med_vol).sum()
    print(f"Bars >5M volume: {bad_abs}  |  bars >10x median: {bad_rel}")
    # Intraday jumps >5% between consecutive minutes (skip day-open bars).
    df["prev_close"] = df["close"].shift(1)
    df["same_day"] = df["date"] == df["date"].shift(1)
    jumps = df[df["same_day"] & ((df["close"] / df["prev_close"] - 1).abs() > 0.05)]
    print(f"Intraday >5% minute-to-minute jumps: {len(jumps)}")
    ok = bad_abs == 0 and bad_rel == 0 and len(jumps) == 0
    print("VERDICT:", "PASS — volume looks sane, safe to rerun v2 on this data"
          if ok else "FAIL — volume/jumps look broken, do NOT rerun v2 on this data yet")
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="NVDA",
                    help="comma-separated, e.g. NVDA,AAOI")
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=END)
    args = ap.parse_args()
    key = os.environ.get("APCA_API_KEY_ID")
    secret = os.environ.get("APCA_API_SECRET_KEY")
    if not key or not secret:
        sys.exit("Missing APCA_API_KEY_ID / APCA_API_SECRET_KEY in environment. "
                 "Generate a Paper Trading key pair in the Alpaca dashboard "
                 "(Paper Trading toggle on, API Keys panel, Generate New Key), "
                 "copy the secret immediately — it is shown only once — and "
                 "export both variables. Never paste keys into chat.")
    all_ok = True
    for sym in [s.strip().upper() for s in args.symbols.split(",") if s.strip()]:
        df = fetch_rest(sym, key, secret, args.start, args.end)
        out = os.path.join(OUT_DIR, f"alpaca_{sym}_1m_bars.csv")
        df.to_csv(out, index=False)
        print(f"Saved: {out}")
        all_ok = check(df, sym) and all_ok
    print("\nOverall:", "PASS" if all_ok else "FAIL — see above")
    print("Next step if PASS: rerun v2 (workspace/quant-demo/v2_backtest.py logic) "
          "on alpaca_NVDA_1m_bars.csv, same rules, and compare with the Yahoo "
          "v2 result (NVDA 8-day +0.17%, 19-day -3.58% on dirty data).")


if __name__ == "__main__":
    main()
