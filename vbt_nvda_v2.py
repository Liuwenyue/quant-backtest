"""
vectorbt rerun of NVDA v2 (cleaned Yahoo data) - educational only.
Data: workspace/quant-demo/NVDA_v3_clean_bars.csv (7231 bars, 19 days Nov02-27 2026,
volume capped at 5x daily median - see v3_clean.py).
Rules (same as v2, vectorbt idiom - differences noted):
  signal at bar t: mom15 > thresh (max 0.40%, 1.5*ATR14%), close>VWAP,
    volume > 1.2*SMA20, 10:00-15:30 ET, max 3/day (first 3 signals/day kept)
  vbt executes entries at close of signal bar (hand loop entered next bar open -
  1 minute difference, noted), exits 15 bars after signal,
  sl_stop 0.50%, tp_stop 1.00%, fees 0.03%/side.
Also times: (a) hand loop, (b) single vbt run, (c) 6-combo sweep in vbt.
"""
import time, pandas as pd, numpy as np, vectorbt as vbt
print("vectorbt", vbt.__version__)

df = pd.read_csv("workspace/quant-demo/NVDA_v3_clean_bars.csv", parse_dates=["et","ts"])
df = df.sort_values("et").reset_index(drop=True)
idx = pd.to_datetime(df["et"])
close = pd.Series(df["close"].values, index=idx)
open_ = pd.Series(df["open"].values, index=idx)
high = pd.Series(df["high"].values, index=idx)
low = pd.Series(df["low"].values, index=idx)

# signals, same as v2
mom = df["mom15"]; thresh = df["thresh"]; vwap = df["vwap"]; vol = df["volume"]; sma = df["vol_sma20"]
time_ok = df["time"].between("10:00", "15:30")
long_sig = (mom > thresh) & (df["close"] > vwap) & (vol > 1.2*sma) & time_ok
short_sig = (mom < -thresh) & (df["close"] < vwap) & (vol > 1.2*sma) & time_ok
long_sig = pd.Series(long_sig.values, index=idx).fillna(False)
short_sig = pd.Series(short_sig.values, index=idx).fillna(False)
# max 3/day: keep first 3 signals per day (long+short combined)
sig_df = pd.DataFrame({"date": df["date"].values, "sig": (long_sig.values | short_sig.values)})
sig_df["rank"] = sig_df.groupby("date")["sig"].cumsum()
keep = (sig_df["rank"] <= 3) | (~sig_df["sig"])
long_sig = long_sig & keep.values
short_sig = short_sig & keep.values
print(f"Signals kept: long {long_sig.sum()}, short {short_sig.sum()}, total {(long_sig|short_sig).sum()}")

# time exit 15 bars after signal
# NOTE: .shift().fillna() on a bool Series returns object dtype in this pandas,
# vectorbt/numba rejects object arrays - force bool explicitly.
long_exit = long_sig.shift(15).fillna(False).astype(bool)
short_exit = short_sig.shift(15).fillna(False).astype(bool)
long_sig = long_sig.astype(bool); short_sig = short_sig.astype(bool)

# (a) hand loop timing - same logic as v3_clean run(), close-based stop/target
def hand_loop():
    trades=[]
    # reuse df columns directly
    i=20
    trades_today={}
    while i < len(df)-16:
        row=df.iloc[i]; d=str(row["date"])
        if trades_today.get(d,0)>=3:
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
        exit_idx=None; exitp=None
        for j in range(entry_idx+1, entry_idx+16):
            if j>=len(df) or df.iloc[j]["date"]!=row["date"]:
                break
            c=df.iloc[j]["close"]; ret=sig*(c/entry-1)
            if ret<=-0.005 or ret>=0.01:
                exit_idx=j; exitp=c; break
            exit_idx=j; exitp=c
        if exit_idx is None:
            i+=1; continue
        net=sig*(exitp/entry-1)-0.0006
        trades.append(net*100)
        trades_today[d]=trades_today.get(d,0)+1
        i=exit_idx+1
    return trades

t0=time.time(); hand=hand_loop(); t_hand=time.time()-t0
print(f"\nHand loop: {len(hand)} trades, total {sum(hand):.2f}%, win {(np.array(hand)>0).mean()*100:.1f}%, time {t_hand:.3f}s")

# (b) single vbt run - first run includes numba compile, second run is timed
pf = vbt.Portfolio.from_signals(close, entries=long_sig, exits=long_exit,
    short_entries=short_sig, short_exits=short_exit,
    fees=0.0003, sl_stop=0.005, tp_stop=0.01)
t0=time.time()
pf2 = vbt.Portfolio.from_signals(close, entries=long_sig, exits=long_exit,
    short_entries=short_sig, short_exits=short_exit,
    fees=0.0003, sl_stop=0.005, tp_stop=0.01)
t_vbt=time.time()-t0
tr = pf2.trades.records_readable
print(f"\nvectorbt single run (2nd run, warm): {len(tr)} trades, time {t_vbt:.3f}s")
if len(tr):
    print(f"Total return (portfolio, 100% size): {pf2.total_return()*100:.2f}%")
    print(f"Win rate: {(tr['Return']>0).mean()*100:.1f}%  Avg return/trade: {tr['Return'].mean()*100:.3f}%")
    print(f"Avg win: {tr.loc[tr['Return']>0,'Return'].mean()*100:.3f}%  Avg loss: {tr.loc[tr['Return']<=0,'Return'].mean()*100:.3f}%")
    print(f"Best: {tr['Return'].max()*100:.3f}%  Worst: {tr['Return'].min()*100:.3f}%")
    print(f"Exit types: {tr['Exit Type'].value_counts().to_dict() if 'Exit Type' in tr.columns else 'n/a'}")
    tr.to_csv("workspace/quant-demo/NVDA_vbt_trades.csv", index=False)
    print("Saved: workspace/quant-demo/NVDA_vbt_trades.csv")

# (c) sweep: thresh multiplier x stop loss, 6 combos, timed
print("\n--- Sweep (thresh x stop) ---")
t0=time.time()
for mult in [1.0, 1.5, 2.0]:
    thr = np.maximum(0.004, mult*df["atr_pct"].values)
    ls = (df["mom15"].values > thr) & (df["close"].values > df["vwap"].values) & (df["volume"].values > 1.2*df["vol_sma20"].values) & time_ok.values
    ss = (df["mom15"].values < -thr) & (df["close"].values < df["vwap"].values) & (df["volume"].values > 1.2*df["vol_sma20"].values) & time_ok.values
    ls = pd.Series(ls, index=idx).fillna(False); ss = pd.Series(ss, index=idx).fillna(False)
    # max 3/day again (approx, combined)
    tmp = pd.DataFrame({"date": df["date"].values, "sig": (ls.values|ss.values)})
    tmp["rank"] = tmp.groupby("date")["sig"].cumsum()
    keep2 = (tmp["rank"] <= 3) | (~tmp["sig"])
    ls = ls & keep2.values; ss = ss & keep2.values
    for stop in [0.005, 0.01]:
        p = vbt.Portfolio.from_signals(close, entries=ls.astype(bool), exits=ls.shift(15).fillna(False).astype(bool),
            short_entries=ss.astype(bool), short_exits=ss.shift(15).fillna(False).astype(bool),
            fees=0.0003, sl_stop=stop, tp_stop=0.01)
        n=len(p.trades.records_readable)
        wr=(p.trades.records_readable['Return']>0).mean()*100 if n else 0
        print(f"thresh x{mult}, stop {stop*100:.1f}%: {n} trades, total {p.total_return()*100:.2f}%, win {wr:.1f}%")
print(f"Sweep 6 combos time: {time.time()-t0:.3f}s (warm, after compile)")
print(f"\nTiming summary: hand loop {t_hand:.3f}s | vbt single {t_vbt:.3f}s")
