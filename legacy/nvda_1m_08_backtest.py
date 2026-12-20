"""
NVDA 1-minute momentum demo - educational only, NOT investment advice.
Strategy (pre-defined, no tuning after seeing results):
  - 1m bars, regular session, Yahoo Finance, last 8 days (max Yahoo free 1m allows)
  - Signal at bar t: 15-min return = close[t]/close[t-15]-1
      > +0.40% -> long,  < -0.40% -> short
  - Enter at NEXT bar's open, hold exactly 15 minutes, exit at close of exit bar
  - One position at a time, no overlap. Only signals 10:00-15:30 ET.
  - Cost: 0.03% per side (slippage+fees), 0.06% round-trip
"""
import requests, pandas as pd, numpy as np, datetime

headers = {"User-Agent": "Mozilla/5.0"}
url = "https://query1.finance.yahoo.com/v8/finance/chart/NVDA?interval=1m&range=8d&includePrePost=false"
r = requests.get(url, headers=headers, timeout=20)
res = r.json()["chart"]["result"][0]
ts = res["timestamp"]
q = res["indicators"]["quote"][0]
df = pd.DataFrame({
    "ts": pd.to_datetime(ts, unit="s", utc=True),
    "open": q["open"], "high": q["high"], "low": q["low"],
    "close": q["close"], "volume": q["volume"],
}).dropna()
df["et"] = df["ts"].dt.tz_convert("America/New_York")
df["date"] = df["et"].dt.date
df["time"] = df["et"].dt.strftime("%H:%M")
df = df.sort_values("ts").reset_index(drop=True)

print(f"Data: {df['et'].min()} to {df['et'].max()}")
print(f"Bars: {len(df)}, trading days: {df['date'].nunique()}, days: {sorted(map(str, df['date'].unique()))}")
print(f"Price start {df['close'].iloc[0]:.2f} -> end {df['close'].iloc[-1]:.2f}, buy-hold {(df['close'].iloc[-1]/df['close'].iloc[0]-1)*100:.2f}%")

COST_SIDE = 0.0003  # 0.03%
MOM_WINDOW = 15
THRESH = 0.0080
HOLD = 15

df["mom15"] = df["close"] / df["close"].shift(MOM_WINDOW) - 1
# FIX: do not let momentum cross the overnight gap - same trading day only
df.loc[df["date"] != df["date"].shift(MOM_WINDOW), "mom15"] = float("nan")

trades = []
i = MOM_WINDOW
in_pos_until = -1
while i < len(df) - HOLD - 1:
    if i <= in_pos_until:
        i += 1
        continue
    row = df.iloc[i]
    # only 10:00-15:30 ET signals, and same-day exit must exist
    if not ("10:00" <= row["time"] <= "15:30"):
        i += 1
        continue
    sig = 0
    if row["mom15"] > THRESH:
        sig = 1
    elif row["mom15"] < -THRESH:
        sig = -1
    if sig == 0:
        i += 1
        continue
    entry_idx = i + 1
    exit_idx = entry_idx + HOLD
    if df.iloc[exit_idx]["date"] != row["date"]:
        i += 1
        continue
    entry = df.iloc[entry_idx]["open"]
    exitp = df.iloc[exit_idx]["close"]
    gross = sig * (exitp / entry - 1)
    net = gross - 2 * COST_SIDE
    trades.append({
        "date": str(row["date"]), "signal_time_et": row["time"],
        "side": "long" if sig == 1 else "short",
        "mom15_pct": round(row["mom15"]*100, 3),
        "entry": round(entry, 2), "exit": round(exitp, 2),
        "gross_pct": round(gross*100, 3), "net_pct": round(net*100, 3),
    })
    in_pos_until = exit_idx
    i = exit_idx + 1

t = pd.DataFrame(trades)
print(f"\nTrades: {len(t)}")
if len(t):
    print(t.to_string(index=False))
    wins = (t["net_pct"] > 0).sum()
    print(f"\nWin rate: {wins}/{len(t)} = {wins/len(t)*100:.1f}%")
    print(f"Total net return (sum, not compounded): {t['net_pct'].sum():.2f}%")
    print(f"Avg net per trade: {t['net_pct'].mean():.3f}%  |  avg win {t.loc[t['net_pct']>0,'net_pct'].mean() if wins else 0:.3f}%  |  avg loss {t.loc[t['net_pct']<=0,'net_pct'].mean() if len(t)-wins else 0:.3f}%")
    print(f"Best: {t['net_pct'].max():.3f}%  Worst: {t['net_pct'].min():.3f}%")
    print(f"Gross total (before cost): {t['gross_pct'].sum():.2f}%  |  Cost drag: {len(t)*0.06:.2f}%")
    # per-day
    print("\nPer-day net:")
    print(t.groupby("date")["net_pct"].agg(["count","sum"]).round(3).to_string())
t.to_csv("workspace/quant-demo/nvda_1m_08_trades.csv", index=False)
df.to_csv("workspace/quant-demo/nvda_1m_bars.csv", index=False)
print("\nSaved: workspace/quant-demo/nvda_1m_08_trades.csv")
