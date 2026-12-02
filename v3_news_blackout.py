"""
v2 expanded - NVDA only, educational only, NOT investment advice.
Same v2 rules as before, but data window expanded by chunking Yahoo 1m:
  Yahoo free 1m: max 8 days per request AND only last 30 days.
  So fetch 4 overlapping 7-day chunks and stitch + dedup:
    2026-11-01->11-09, 11-06->11-13, 11-13->11-20, 11-20->11-28
  Expected ~19-20 trading days, ~7300 bars (vs 8 days / 2941 bars before).
Rules (unchanged from v2):
  thresh = max(0.40%, 1.5*ATR14%), VWAP direction, vol > 1.2*SMA20,
  enter next bar open, stop -0.50%, target +1.00%, max hold 15 min,
  max 3 trades/day, cost 0.03%/side, signals 10:00-15:30 ET.
"""
import requests, pandas as pd, numpy as np, datetime
SYM="NVDA"
# News blackout - pre-defined from public calendar, BEFORE seeing v2 results per-day:
#  Nov 06 NFP jobs 08:30, Nov 10 CPI 08:30, Nov 13 PPI, Nov 17 NVDA earnings after close,
#  Nov 18 earnings reaction + FOMC minutes, Nov 25 PCE + GDP 2nd estimate
#  No FOMC meeting in Nov 2026 (next Dec 09).
BLACKOUT={"2026-11-06","2026-11-10","2026-11-13","2026-11-17","2026-11-18","2026-11-25"}
headers={"User-Agent":"Mozilla/5.0"}
chunks=[((2026,11,1),(2026,11,9)),((2026,11,6),(2026,11,13)),((2026,11,13),(2026,11,20)),((2026,11,20),(2026,11,28))]
frames=[]
for (y1,m1,d1),(y2,m2,d2) in chunks:
    p1=int(datetime.datetime(y1,m1,d1, tzinfo=datetime.timezone.utc).timestamp())
    p2=int(datetime.datetime(y2,m2,d2, tzinfo=datetime.timezone.utc).timestamp())
    url=f"https://query1.finance.yahoo.com/v8/finance/chart/{SYM}?period1={p1}&period2={p2}&interval=1m&includePrePost=false"
    r=requests.get(url, headers=headers, timeout=20)
    res=r.json()["chart"]["result"][0]
    q=res["indicators"]["quote"][0]
    f=pd.DataFrame({"ts":pd.to_datetime(res["timestamp"], unit="s", utc=True),
        "open":q["open"],"high":q["high"],"low":q["low"],"close":q["close"],"volume":q["volume"]})
    print(f"chunk {y1}-{m1}-{d1} -> {y2}-{m2}-{d2}: {len(f)} bars")
    frames.append(f)
df=pd.concat(frames).dropna().drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
df["et"]=df["ts"].dt.tz_convert("America/New_York")
df["date"]=df["et"].dt.date
df["time"]=df["et"].dt.strftime("%H:%M")
print(f"Stitched: {len(df)} bars, {df['date'].nunique()} days: {sorted(map(str, df['date'].unique()))}")
print(f"Price {df['close'].iloc[0]:.2f} -> {df['close'].iloc[-1]:.2f}, buy-hold {(df['close'].iloc[-1]/df['close'].iloc[0]-1)*100:.2f}%")
# drop days with <100 bars (stray single-bar days from chunk overlap should already be deduped, but guard)
counts=df.groupby("date").size()
print("bars/day:", counts.to_dict())

df["typ"]=(df["high"]+df["low"]+df["close"])/3
df["pv"]=df["typ"]*df["volume"]
df["vwap"]=df.groupby("date")["pv"].cumsum()/df.groupby("date")["volume"].cumsum()
prev_close=df["close"].shift(1)
tr=pd.concat([(df["high"]-df["low"]).abs(),(df["high"]-prev_close).abs(),(df["low"]-prev_close).abs()],axis=1).max(axis=1)
df["atr"]=tr.rolling(14).mean()
df["atr_pct"]=df["atr"]/df["close"]
df["thresh"]=np.maximum(0.004,1.5*df["atr_pct"])
df["mom15"]=df["close"]/df["close"].shift(15)-1
df.loc[df["date"]!=df["date"].shift(15),"mom15"]=np.nan
df["vol_sma20"]=df["volume"].rolling(20).mean()
print(f"Median ATR%: {df['atr_pct'].median()*100:.3f}%, median thresh: {df['thresh'].median()*100:.3f}%")

COST=0.0003; STOP=0.005; TARGET=0.01; HOLD=15; MAX_PER_DAY=3
trades=[]; trades_today={}
i=20
while i < len(df)-HOLD-1:
    row=df.iloc[i]; d=str(row["date"])
    if d in BLACKOUT:
        i+=1; continue
    if trades_today.get(d,0)>=MAX_PER_DAY:
        i+=1; continue
    if not ("10:00" <= row["time"] <= "15:30"):
        i+=1; continue
    if pd.isna(row["mom15"]) or pd.isna(row["thresh"]) or pd.isna(row["vol_sma20"]):
        i+=1; continue
    sig=0
    if row["mom15"]>row["thresh"] and row["close"]>row["vwap"] and row["volume"]>1.2*row["vol_sma20"]:
        sig=1
    elif row["mom15"]<-row["thresh"] and row["close"]<row["vwap"] and row["volume"]>1.2*row["vol_sma20"]:
        sig=-1
    if sig==0:
        i+=1; continue
    entry_idx=i+1; entry=df.iloc[entry_idx]["open"]
    exit_idx=None; exitp=None; reason="time"
    for j in range(entry_idx+1, entry_idx+HOLD+1):
        if j>=len(df) or df.iloc[j]["date"]!=row["date"]:
            break
        c=df.iloc[j]["close"]; ret=sig*(c/entry-1)
        if ret<=-STOP:
            exit_idx=j; exitp=c; reason="stop"; break
        if ret>=TARGET:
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
    print(f"Best {t['net_pct'].max():.3f}%  Worst {t['net_pct'].min():.3f}%")
    print(f"Gross {t['gross_pct'].sum():.2f}%  Cost drag {len(t)*0.06:.2f}%")
    print(f"Exit reasons: {t['reason'].value_counts().to_dict()}")
    print("\nPer-day net:"); print(t.groupby("date")["net_pct"].agg(["count","sum"]).round(3).to_string())
    # weekly split: first half vs second half (out-of-sample style)
    t["date_dt"]=pd.to_datetime(t["date"])
    mid=pd.Timestamp("2026-11-16")
    for label, sub in [("Nov02-13 (first half)", t[t["date_dt"]<mid]), ("Nov16-27 (second half)", t[t["date_dt"]>=mid])]:
        if len(sub): print(f"{label}: {len(sub)} trades, win {(sub['net_pct']>0).mean()*100:.1f}%, total {sub['net_pct'].sum():.2f}%")
t.to_csv("workspace/quant-demo/NVDA_v3_news_trades.csv", index=False)
df.to_csv("workspace/quant-demo/NVDA_v3_news_bars.csv", index=False)
print("\nSaved: workspace/quant-demo/NVDA_v3_news_trades.csv")
print(f"Blackout days skipped: {sorted(BLACKOUT)}")
