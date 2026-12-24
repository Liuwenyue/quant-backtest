"""Unified 10-Year Comparison: Filtered Price Action vs Ablations vs Classic ETF Quant vs Buy & Hold.

Runs all strategies on the EXACT same 10-year window (2017-06-01 .. 2026-12-23),
split cleanly into Early (2017-2021) and Recent OOS (2022-2026), with:
- Zero margin leverage (max gross exposure <= 1.0)
- Strict t-1 causality (signals computed at close t-1, executed at t)
- Conservative 3 bp/side (6 bp round-trip) transaction friction on every trade/rebalance
- Real historical SHV (3M US T-Bill ETF) daily yield on idle cash

Groups compared side-by-side:
1. Buy & Do Nothing benchmarks: SPY, QQQ, 60%SPY+40%SHV, SHV
2. Route A (Filtered Price Action + Ablations):
   - Unfiltered BROOKS_SWING_2R + ICT_SWING_1R (+ SHV) [ALL_99 & UNSEEN_75]
   - Filtered (SPY > SMA200 & VIX < 30 & Top/Bottom-20 6m RS) PA (+ SHV) [ALL_99 & UNSEEN_75]
   - Ablation 1: Same Filter + simple 20d Donchian breakout / 10d exit (+ SHV)
   - Ablation 2: Same Filter + Top-20 6m Momentum monthly portfolio (+ SHV)
3. Route B (Survivorship-Bias-Free Classic ETF Quant, SPY/QQQ/GLD/TLT/SHV only):
   - Classic Faber Monthly SMA200 Trend Filter (SPY / SHV)
   - Classic 12% Vol-Target SPY + SHV (no leverage)
   - Classic 12% Vol-Target + SMA200 Trend (50/50 SPY+QQQ / SHV)
   - Classic Cross-Asset Dual Momentum (Top-2 of SPY/QQQ/GLD/TLT beating SHV)
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from engine.sp100_daily_eval import (
    SEEN_24,
    SP100_UNIVERSE,
    daily_equity_curve_with_cash,
)
from engine.swing_data import fetch_yahoo_series

COST_SIDE = 0.0003


def compute_metrics(nav: pd.Series, spy_nav: pd.Series, name: str, *, extra: dict | None = None) -> dict:
    nav = nav.dropna()
    nav = nav / nav.iat[0]
    rets = nav.pct_change().fillna(0.0)
    spy_rets = spy_nav.reindex(nav.index).ffill().pct_change().fillna(0.0)
    total_ret = float(nav.iat[-1] - 1.0)
    years = max(len(nav) / 252.0, 1e-6)
    cagr = float((1.0 + total_ret) ** (1.0 / years) - 1.0) if (1.0 + total_ret) > 0 else -1.0
    max_dd = float((1.0 - nav / nav.cummax()).max())
    calmar = (cagr / max_dd) if max_dd > 0 else 0.0
    std = float(rets.std(ddof=1))
    sharpe = float(rets.mean() / std * np.sqrt(252)) if std > 0 else 0.0
    down = rets[rets < 0]
    down_std = float(np.sqrt(np.mean(down ** 2))) if len(down) else 0.0
    sortino = float(rets.mean() / down_std * np.sqrt(252)) if down_std > 0 else 0.0
    corr = float(rets.corr(spy_rets)) if std > 0 else 0.0
    row = dict(
        name=name,
        total_ret=total_ret,
        cagr=cagr,
        max_dd=max_dd,
        calmar=calmar,
        sharpe=sharpe,
        sortino=sortino,
        corr_spy=corr,
    )
    if extra:
        row.update(extra)
    return row


def build_macro_and_rs_tables(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame,
    stock_frames: dict[str, pd.DataFrame],
    symbols: list[str],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Strictly causal t-1 macro regime table & 6-month (126d) cross-sectional RS ranks."""
    spy_c = spy_df["close"]
    spy_sma200 = spy_c.rolling(200).mean()
    vix_c = vix_df["close"].reindex(spy_c.index).ffill()

    # Shift by 1 trading day so row[t] uses ONLY data known at close of t-1!
    macro = pd.DataFrame(
        {
            "spy_above_200": (spy_c > spy_sma200).shift(1, fill_value=False).astype(bool),
            "vix_ok": (vix_c < 30.0).shift(1, fill_value=False).astype(bool),
            "vix_prev": vix_c.shift(1),
        },
        index=spy_c.index,
    )

    close_mat = pd.DataFrame({s: stock_frames[s]["close"] for s in symbols}).reindex(spy_c.index).ffill()
    # 126-day trailing return shifted by 1 day (strictly known before day t opens)
    mom_126 = close_mat.pct_change(126, fill_method=None).shift(1)
    return macro, mom_126


def filter_price_action_trades(
    trades_df: pd.DataFrame,
    macro: pd.DataFrame,
    mom_126: pd.DataFrame,
    *,
    top_k: int = 20,
) -> pd.DataFrame:
    """Apply strictly causal t-1 macro (SPY 200MA + VIX<30) and Top/Bottom-K RS gate."""
    if trades_df.empty:
        return trades_df.copy()
    keep = []
    macro_dates = set(macro.index)
    for row in trades_df.itertuples():
        dt = pd.Timestamp(row.entry_date)
        if dt not in macro_dates or row.symbol not in mom_126.columns:
            keep.append(False)
            continue
        above_200 = bool(macro.at[dt, "spy_above_200"])
        vix_ok = bool(macro.at[dt, "vix_ok"])
        m_row = mom_126.loc[dt].dropna()
        if row.symbol not in m_row.index or len(m_row) < top_k:
            keep.append(False)
            continue
        if row.side == "long":
            top_set = set(m_row.nlargest(top_k).index)
            keep.append(above_200 and vix_ok and (row.symbol in top_set))
        else:
            bot_set = set(m_row.nsmallest(top_k).index)
            keep.append((not above_200) and (row.symbol in bot_set))
    return trades_df[keep].reset_index(drop=True)


def simulate_donchian_ablation(
    stock_frames: dict[str, pd.DataFrame],
    symbols: list[str],
    macro: pd.DataFrame,
    mom_126: pd.DataFrame,
    *,
    start_date: str = "2017-06-01",
    top_k: int = 20,
    entry_n: int = 20,
    exit_n: int = 10,
) -> pd.DataFrame:
    """Ablation Control #1: Simple textbook 20d Donchian breakout / 10d channel exit.

    Uses the EXACT same macro + Top-20 RS filter as filtered Price Action so we can
    isolate whether ICT/Brooks K-line patterns add or subtract value.
    Long-only when SPY>200MA & VIX<30 & Top-20 RS (matching equity bull regime +
    10-day trailing low stop, realistic gap fills at open).
    """
    trades = []
    macro_dates = set(macro.index)
    for sym in symbols:
        df = stock_frames[sym]
        c = df["close"]
        h = df["high"]
        l = df["low"]
        o = df["open"]
        hi_20 = h.rolling(entry_n).max().shift(1)
        lo_10 = l.rolling(exit_n).min().shift(1)
        idx = df.index
        pos = None

        for i in range(entry_n + 1, len(df)):
            dt = idx[i]
            dstr = str(dt.date())
            # Manage open position
            if pos is not None:
                stop_px = float(lo_10.iat[i]) if np.isfinite(lo_10.iat[i]) else pos["stop"]
                stop_px = max(pos["stop"], stop_px)
                pos["stop"] = stop_px
                exit_px = None
                if o.iat[i] <= stop_px:
                    exit_px = float(o.iat[i])
                elif l.iat[i] <= stop_px:
                    exit_px = float(stop_px)
                if exit_px is not None:
                    if pos["entry_date"] >= start_date:
                        raw_g = exit_px / pos["entry"] - 1.0
                        risk = pos["entry"] - pos["init_stop"]
                        r_mult = (exit_px - pos["entry"]) / risk if risk > 0 else 0.0
                        trades.append(
                            dict(
                                version="ABLATION_DONCHIAN20",
                                symbol=sym,
                                side="long",
                                entry_date=pos["entry_date"],
                                exit_date=dstr,
                                entry=pos["entry"],
                                initial_stop=pos["init_stop"],
                                exit=exit_px,
                                raw_gross=raw_g,
                                r_mult=r_mult,
                            )
                        )
                    pos = None
                continue

            # Check entry strictly causally from t-1 filter + breakout on bar i
            if dstr < start_date or dt not in macro_dates:
                continue
            if not (bool(macro.at[dt, "spy_above_200"]) and bool(macro.at[dt, "vix_ok"])):
                continue
            m_row = mom_126.loc[dt].dropna()
            if sym not in m_row.index or sym not in set(m_row.nlargest(top_k).index):
                continue
            trig = float(hi_20.iat[i])
            stop = float(lo_10.iat[i])
            if not (np.isfinite(trig) and np.isfinite(stop) and trig > stop):
                continue
            if h.iat[i] >= trig:
                fill = max(float(o.iat[i]), trig)
                if fill > stop:
                    pos = dict(entry_date=dstr, entry=fill, init_stop=stop, stop=stop)

        if pos is not None and pos["entry_date"] >= start_date:
            exit_px = float(c.iat[-1])
            raw_g = exit_px / pos["entry"] - 1.0
            risk = pos["entry"] - pos["init_stop"]
            trades.append(
                dict(
                    version="ABLATION_DONCHIAN20",
                    symbol=sym,
                    side="long",
                    entry_date=pos["entry_date"],
                    exit_date=str(idx[-1].date()),
                    entry=pos["entry"],
                    initial_stop=pos["init_stop"],
                    exit=exit_px,
                    raw_gross=raw_g,
                    r_mult=(exit_px - pos["entry"]) / risk if risk > 0 else 0.0,
                )
            )
    return pd.DataFrame(trades)


def simulate_monthly_top_momentum(
    stock_frames: dict[str, pd.DataFrame],
    symbols: list[str],
    dates: pd.DatetimeIndex,
    macro: pd.DataFrame,
    mom_126: pd.DataFrame,
    shv_ret: pd.Series,
    *,
    top_k: int = 20,
    cost_side: float = COST_SIDE,
) -> pd.Series:
    """Ablation Control #2: Monthly Equal-Weight Top-20 6m Momentum gated by SPY>200MA & VIX<30, else SHV."""
    close_mat = pd.DataFrame({s: stock_frames[s]["close"] for s in symbols}).reindex(dates).ffill()
    ret_mat = close_mat.pct_change().fillna(0.0)
    shv_r = shv_ret.reindex(dates).fillna(0.0)

    weights: dict[str, float] = {"SHV": 1.0}
    nav_vals = [1.0]
    prev_month = dates[0].to_period("M")

    for i in range(1, len(dates)):
        dt = dates[i]
        # Portfolio return on day i using weights set at start of day i (from i-1 close)
        day_r = weights.get("SHV", 0.0) * float(shv_r.iat[i])
        for sym, w in weights.items():
            if sym != "SHV":
                day_r += w * float(ret_mat.at[dt, sym])

        # Rebalance on the first trading day of each new month using strictly t-1 signals
        cur_month = dt.to_period("M")
        turnover = 0.0
        if cur_month != prev_month:
            prev_month = cur_month
            above_200 = bool(macro.at[dt, "spy_above_200"]) if dt in macro.index else False
            vix_ok = bool(macro.at[dt, "vix_ok"]) if dt in macro.index else False
            m_row = mom_126.loc[dt].dropna() if dt in mom_126.index else pd.Series(dtype=float)
            if above_200 and vix_ok and len(m_row) >= top_k:
                picks = list(m_row.nlargest(top_k).index)
                new_w = {s: 1.0 / len(picks) for s in picks}
            else:
                new_w = {"SHV": 1.0}
            all_keys = set(weights) | set(new_w)
            turnover = sum(abs(new_w.get(k, 0.0) - weights.get(k, 0.0)) for k in all_keys)
            weights = new_w

        # Apply turnover cost at rebalance close
        net_day_r = day_r - turnover * cost_side
        nav_vals.append(nav_vals[-1] * (1.0 + net_day_r))

    return pd.Series(nav_vals, index=dates)


def simulate_classic_etf_strategies(
    spy_df: pd.DataFrame,
    qqq_df: pd.DataFrame,
    gld_df: pd.DataFrame,
    tlt_df: pd.DataFrame,
    shv_df: pd.DataFrame,
    dates: pd.DatetimeIndex,
    *,
    cost_side: float = COST_SIDE,
) -> dict[str, pd.Series]:
    """Survivorship-bias-free classic institutional ETF strategies (strictly causal t-1 signals)."""
    # Build full pre-window close matrix so 200d SMA & 126d/252d momentum are warm on day 0!
    full_idx = spy_df.index
    closes = pd.DataFrame(
        {
            "SPY": spy_df["close"],
            "QQQ": qqq_df["close"].reindex(full_idx).ffill(),
            "GLD": gld_df["close"].reindex(full_idx).ffill(),
            "TLT": tlt_df["close"].reindex(full_idx).ffill(),
            "SHV": shv_df["close"].reindex(full_idx).ffill(),
        },
        index=full_idx,
    )
    rets = closes.pct_change().fillna(0.0)

    # Strictly causal t-1 features
    sma200_spy = closes["SPY"].rolling(200).mean().shift(1)
    sma200_qqq = closes["QQQ"].rolling(200).mean().shift(1)
    spy_prev = closes["SPY"].shift(1)
    qqq_prev = closes["QQQ"].shift(1)
    vol20_spy = (rets["SPY"].rolling(20).std() * np.sqrt(252)).shift(1)
    vol20_mix = ((0.5 * rets["SPY"] + 0.5 * rets["QQQ"]).rolling(20).std() * np.sqrt(252)).shift(1)
    mom_6m = closes.pct_change(126).shift(1)
    mom_12m = closes.pct_change(252).shift(1)
    mom_blend = 0.5 * mom_6m + 0.5 * mom_12m

    def _run_weights(target_fn, *, monthly_only: bool = False, drift_band: float = 0.0) -> pd.Series:
        w = {"SHV": 1.0}
        nav = [1.0]
        prev_m = None
        for i, dt in enumerate(dates):
            if i == 0:
                w = target_fn(dt)
                prev_m = dt.to_period("M")
                continue
            r_day = sum(wt * float(rets.at[dt, k]) for k, wt in w.items())
            rebalance = False
            if monthly_only:
                cm = dt.to_period("M")
                if cm != prev_m:
                    prev_m = cm
                    rebalance = True
            else:
                rebalance = True
            cost = 0.0
            if rebalance:
                new_w = target_fn(dt)
                l1 = sum(abs(new_w.get(k, 0.0) - w.get(k, 0.0)) for k in set(w) | set(new_w))
                if l1 >= drift_band:
                    cost = l1 * cost_side
                    w = new_w
            nav.append(nav[-1] * (1.0 + r_day - cost))
        return pd.Series(nav, index=dates)

    # 1. Classic Faber Monthly SMA200 (SPY / SHV)
    def _faber_spy(dt):
        if pd.notna(sma200_spy.at[dt]) and spy_prev.at[dt] > sma200_spy.at[dt]:
            return {"SPY": 1.0}
        return {"SHV": 1.0}

    # 2. Classic 12% Vol-Target SPY + SHV (no leverage, 5% drift band)
    def _vol_target_spy(dt):
        v = vol20_spy.at[dt]
        w_spy = min(1.0, 0.12 / v) if pd.notna(v) and v > 0 else 0.5
        return {"SPY": w_spy, "SHV": 1.0 - w_spy}

    # 3. Classic 12% Vol-Target + SMA200 Trend (50/50 SPY+QQQ, no leverage)
    def _vol_trend_spy_qqq(dt):
        v = vol20_mix.at[dt]
        scale = min(1.0, 0.12 / v) if pd.notna(v) and v > 0 else 0.5
        w_spy = 0.5 * scale if (pd.notna(sma200_spy.at[dt]) and spy_prev.at[dt] > sma200_spy.at[dt]) else 0.0
        w_qqq = 0.5 * scale if (pd.notna(sma200_qqq.at[dt]) and qqq_prev.at[dt] > sma200_qqq.at[dt]) else 0.0
        return {"SPY": w_spy, "QQQ": w_qqq, "SHV": max(0.0, 1.0 - w_spy - w_qqq)}

    # 4. Classic Cross-Asset Dual Momentum (Monthly Top-2 of SPY/QQQ/GLD/TLT beating SHV)
    def _dual_momentum(dt):
        shv_m = mom_blend.at[dt, "SHV"]
        cands = []
        for asset in ("SPY", "QQQ", "GLD", "TLT"):
            m = mom_blend.at[dt, asset]
            if pd.notna(m) and pd.notna(shv_m) and m > shv_m:
                cands.append((m, asset))
        cands.sort(reverse=True)
        chosen = [a for _, a in cands[:2]]
        if not chosen:
            return {"SHV": 1.0}
        out = {a: 0.5 for a in chosen}
        if len(chosen) == 1:
            out["SHV"] = 0.5
        return out

    return {
        "CLASSIC_SPY_SMA200 (月频均线择时)": _run_weights(_faber_spy, monthly_only=True),
        "CLASSIC_VOL12_SPY (12%目标波动SPY)": _run_weights(_vol_target_spy, monthly_only=False, drift_band=0.10),
        "CLASSIC_VOL12_TREND_SPYQQQ (趋势+控波)": _run_weights(_vol_trend_spy_qqq, monthly_only=False, drift_band=0.10),
        "CLASSIC_DUAL_MOM (跨资产双动量ETF)": _run_weights(_dual_momentum, monthly_only=True),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("results/swing-cache"))
    parser.add_argument("--sp100-trades", type=Path, default=Path("results/sp100-daily-eval/sp100_trades.csv"))
    parser.add_argument("--out", type=Path, default=Path("results/ablation-vs-classic"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    # Fetch ^VIX (1d, 10y) and load already-pinned ETFs & S&P 100
    vix_df = fetch_yahoo_series("^VIX", "1d", "10y", args.cache)
    spy_df = fetch_yahoo_series("SPY", "1d", "10y", args.cache)
    qqq_df = fetch_yahoo_series("QQQ", "1d", "10y", args.cache)
    gld_df = fetch_yahoo_series("GLD", "1d", "10y", args.cache)
    tlt_df = fetch_yahoo_series("TLT", "1d", "10y", args.cache)
    shv_df = fetch_yahoo_series("SHV", "1d", "10y", args.cache)
    shv_ret = shv_df["close"].pct_change().fillna(0.0)

    stock_frames: dict[str, pd.DataFrame] = {}
    for s in SP100_UNIVERSE:
        try:
            df = fetch_yahoo_series(s, "1d", "10y", args.cache)
            if len(df) >= 2400:
                stock_frames[s] = df
        except Exception:
            continue
    all_syms = sorted(stock_frames.keys())
    unseen_syms = [s for s in all_syms if s not in SEEN_24]

    macro_all, mom_all = build_macro_and_rs_tables(spy_df, vix_df, stock_frames, all_syms)
    macro_uns, mom_uns = build_macro_and_rs_tables(spy_df, vix_df, stock_frames, unseen_syms)

    # Load frozen 99-stock PA trades (BROOKS_SWING_2R + ICT_SWING_1R)
    pa_raw = pd.read_csv(args.sp100_trades)
    pa_all = pa_raw[pa_raw.version.isin(["BROOKS_SWING_2R", "ICT_SWING_1R"])].copy()
    pa_uns = pa_all[pa_all.unseen].copy()

    pa_all_filt = filter_price_action_trades(pa_all, macro_all, mom_all, top_k=20)
    pa_uns_filt = filter_price_action_trades(pa_uns, macro_uns, mom_uns, top_k=20)

    don_all = simulate_donchian_ablation(stock_frames, all_syms, macro_all, mom_all, top_k=20)
    don_uns = simulate_donchian_ablation(stock_frames, unseen_syms, macro_uns, mom_uns, top_k=20)

    windows = [
        ("10y (2017-2026)", "2017-06-01", "2026-12-23"),
        ("early (2017-2021)", "2017-06-01", "2021-12-31"),
        ("oos (2022-2026)", "2022-01-03", "2026-12-23"),
    ]

    all_rows = []
    for w_label, a, b in windows:
        dates = spy_df.loc[a:b].index
        spy_nav = spy_df.loc[dates, "close"] / spy_df.loc[dates, "close"].iat[0]
        qqq_nav = qqq_df.loc[dates, "close"] / qqq_df.loc[dates, "close"].iat[0]
        shv_nav = shv_df.loc[dates, "close"] / shv_df.loc[dates, "close"].iat[0]
        r_6040 = 0.6 * spy_nav.pct_change().fillna(0.0) + 0.4 * shv_nav.pct_change().fillna(0.0)
        b6040_nav = (1.0 + r_6040).cumprod()

        def _add(group: str, label: str, nav: pd.Series, trades_n: int = 0):
            r = compute_metrics(nav, spy_nav, label, extra={"group": group, "window": w_label, "trades": trades_n})
            all_rows.append(r)

        # Group 1: Buy & Do Nothing
        _add("1_BuyHold", "BH_QQQ (买纳指100不动)", qqq_nav)
        _add("1_BuyHold", "BH_SPY (买标普500不动)", spy_nav)
        _add("1_BuyHold", "BH_60SPY_40SHV (60股40短债不动)", b6040_nav)
        _add("1_BuyHold", "BH_SHV (买美国短债不动)", shv_nav)

        # Group 2: Route A — Filtered Price Action & Ablations (all + SHV idle cash, 2% risk, 5 slots, 1x cap)
        for lbl, tset in [
            ("PA_UNFILT_ALL99 + SHV (原版未过滤)", pa_all),
            ("PA_FILT_ALL99 + SHV (加SPY/VIX/RS过滤)", pa_all_filt),
            ("PA_UNFILT_UNSEEN75 + SHV (75新股未过滤)", pa_uns),
            ("PA_FILT_UNSEEN75 + SHV (75新股加过滤)", pa_uns_filt),
            ("ABL1_DONCHIAN20_ALL99 + SHV (同过滤换20日突破)", don_all),
            ("ABL1_DONCHIAN20_UNSEEN75 + SHV (75新股20日突破)", don_uns),
        ]:
            sub_t = tset[(tset.entry_date >= a) & (tset.entry_date <= b)] if not tset.empty else tset
            nav, st = daily_equity_curve_with_cash(
                sub_t, dates, shv_ret,
                max_slots=5, risk_per_trade=0.02, max_gross=1.0,
                cost_per_side=COST_SIDE, earn_cash_yield=True,
            )
            _add("2_RouteA_PA_Ablation", lbl, nav, trades_n=st["taken"])

        # Ablation 2: Monthly Top-20 Momentum under exact same SPY>200MA & VIX<30 filter (0 K-line patterns!)
        mom_nav_all = simulate_monthly_top_momentum(stock_frames, all_syms, dates, macro_all, mom_all, shv_ret, top_k=20)
        mom_nav_uns = simulate_monthly_top_momentum(stock_frames, unseen_syms, dates, macro_uns, mom_uns, shv_ret, top_k=20)
        _add("2_RouteA_PA_Ablation", "ABL2_TOP20_MOM_ALL99 (同过滤直接拿Top20)", mom_nav_all)
        _add("2_RouteA_PA_Ablation", "ABL2_TOP20_MOM_UNSEEN75 (75新股直接拿Top20)", mom_nav_uns)

        # Group 3: Route B — Classic Survivorship-Bias-Free ETF Quant
        classics = simulate_classic_etf_strategies(spy_df, qqq_df, gld_df, tlt_df, shv_df, dates)
        for lbl, nav in classics.items():
            _add("3_RouteB_ClassicETF", lbl, nav)

    out_df = pd.DataFrame(all_rows)
    out_df.to_csv(args.out / "unified_comparison.csv", index=False)

    cols = ["group", "name", "trades", "total_ret", "cagr", "max_dd", "calmar", "sharpe", "sortino", "corr_spy"]
    pd.set_option("display.max_rows", 200)
    pd.set_option("display.width", 220)
    for w_label, _, _ in windows:
        print(f"\n================ {w_label} ================")
        sub = out_df[out_df.window == w_label][cols]
        print(sub.to_string(index=False, float_format=lambda x: f"{x:.4f}"))


if __name__ == "__main__":
    main()
