"""
v2 - educational only, NOT investment advice.
Pre-defined rules (chosen BEFORE running, same for NVDA and AAOI):
  - 1m bars, Yahoo, 2026-11-17 to 2026-11-27, 8 trading days
  - Signal at bar t (10:00-15:30 ET):
      mom15 = close[t]/close[t-15]-1, same day only
      ATR14_pct = ATR(14) / close[t]   (1-min ATR)
      thresh = max(0.40%, 1.5 * ATR14_pct)   # volatility-adaptive
      long if mom15 > +thresh, short if mom15 < -thresh
      AND VWAP filter: long only if close > intraday VWAP, short only if close < VWAP
      AND volume filter: volume[t] > 1.2 * SMA20(volume)
  - Enter next bar open, max hold 15 min
  - Hard stop -0.50%, target +1.00% (checked on each 1m close after entry)
  - Max 3 trades per day
  - Cost 0.03% per side
"""
import requests, pandas as pd, numpy as np, sys
SYM = sys.argv[1] if len(sys.argv) > 1 else "NVDA"
headers = {"User-Agent": "Mozilla/5.0"}
url = f"https://query1.finance.yahoo.com/v8/finance/chart/{SYM}?interval=1m&range=8d&includePrePost=false"
r = requests.get(url, headers=headers, timeout=20)
res = r.json()["chart"]["result"][0]
ts = res["timestamp"]; q = res["indicators"]["quote"][0]
df = pd.DataFrame({"ts": pd.to_datetime(ts, unit="s", utc=True),
    "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"], "volume": q["volume"]}).dropna()
df["et"] = df["ts"].dt.tz_convert("America/New_York")
df["date"] = df["et"].dt.date
df["time"] = df["et"].dt.strftime("%H:%M")
df = df.sort_values("ts").reset_index(drop=True)

# VWAP intraday
df["typ"] = (df["high"]+df["low"]+df["close"])/3
df["pv"] = df["typ"]*df["volume"]
df["vwap"] = df.groupby("date")["pv"].cumsum() / df.groupby("date")["volume"].cumsum()
# ATR14
prev_close = df["close"].shift(1)
tr = pd.concat([(df["high"]-df["low"]).abs(), (df["high"]-prev_close).abs(), (df["low"]-prev_close).abs()], axis=1).max(axis=1)
df["atr"] = tr.rolling(14).mean()
df["atr_pct"] = df["atr"]/df["close"]
df["thresh"] = np.maximum(0.004, 1.5*df["atr_pct"])
# mom15 same day
df["mom15"] = df["close"]/df["close"].shift(15)-1
df.loc[df["date"] != df["date"].shift(15), "mom15"] = np.nan
df["vol_sma20"] = df["volume"].rolling(20).mean()

print(f"{SYM}: {df['et'].min()} to {df['et'].max()}, bars {len(df)}, days {df['date'].nunique()}")
print(f"Price {df['close'].iloc[0]:.2f} -> {df['close'].iloc[-1]:.2f}, buy-hold {(df['close'].iloc[-1]/df['close'].iloc[0]-1)*100:.2f}%")
print(f"Median ATR%: {df['atr_pct'].median()*100:.3f}%, median thresh: {df['thresh'].median()*100:.3f}%")

COST=0.0003; STOP=0.005; TARGET=0.01; HOLD=15; MAX_PER_DAY=3
trades=[]; trades_today={}
i=20
while i < len(df)-HOLD-1:
    row=df.iloc[i]
    d=str(row["date"])
    if trades_today.get(d,0) >= MAX_PER_DAY:
        i+=1; continue
    if not ("10:00" <= row["time"] <= "15:30"):
        i+=1; continue
    if pd.isna(row["mom15"]) or pd.isna(row["thresh"]) or pd.isna(row["vol_sma20"]):
        i+=1; continue
    sig=0
    if row["mom15"] > row["thresh"] and row["close"] > row["vwap"] and row["volume"] > 1.2*row["vol_sma20"]:
        sig=1
    elif row["mom15"] < -row["thresh"] and row["close"] < row["vwap"] and row["volume"] > 1.2*row["vol_sma20"]:
        sig=-1
    if sig==0:
        i+=1; continue
    entry_idx=i+1; entry=df.iloc[entry_idx]["open"]
    exit_idx=None; exitp=None; reason="time"
    for j in range(entry_idx+1, entry_idx+HOLD+1):
        if j>=len(df) or df.iloc[j]["date"]!=row["date"]:
            break
        c=df.iloc[j]["close"]
        ret=sig*(c/entry-1)
        if ret <= -STOP:
            exit_idx=j; exitp=c; reason="stop"; break
        if ret >= TARGET:
            exit_idx=j; exitp=c; reason="target"; break
        exit_idx=j; exitp=c
    if exit_idx is None:
        i+=1; continue
    gross=sig*(exitp/entry-1); net=gross-2*COST
    trades.append({"date":d,"signal_time":row["time"],"side":"long" if sig==1 else "short",
        "mom15_pct":round(row["mom15"]*100,3),"thresh_pct":round(row["thresh"]*100,3),
        "entry":round(entry,2),"exit":round(exitp,2),"reason":reason,
        "gross_pct":round(gross*100,3),"net_pct":round(net*100,3)})
    trades_today[d]=trades_today.get(d,0)+1
    i=exit_idx+1

t=pd.DataFrame(trades)
print(f"\nTrades: {len(t)}")
if len(t):
    print(t.to_string(index=False))
    wins=(t["net_pct"]>0).sum()
    print(f"\nWin rate: {wins}/{len(t)} = {wins/len(t)*100:.1f}%")
    print(f"Total net: {t['net_pct'].sum():.2f}%  Avg net/trade: {t['net_pct'].mean():.3f}%")
    print(f"Avg win {t.loc[t['net_pct']>0,'net_pct'].mean() if wins else 0:.3f}%  Avg loss {t.loc[t['net_pct']<=0,'net_pct'].mean() if len(t)-wins else 0:.3f}%")
    print(f"Best {t['net_pct'].max():.3f}%  Worst {t['net_pct'].min():.3f}%  (hard stop caps worst near -0.56%)")
    print(f"Gross {t['gross_pct'].sum():.2f}%  Cost drag {len(t)*0.06:.2f}%")
    print(f"Exit reasons: {t['reason'].value_counts().to_dict()}")
    print("\nPer-day net:"); print(t.groupby("date")["net_pct"].agg(["count","sum"]).round(3).to_string())
t.to_csv(f"workspace/quant-demo/{SYM}_v2_trades.csv", index=False)
print(f"\nSaved: workspace/quant-demo/{SYM}_v2_trades.csv")
