"""Full S&P 100 10-year Daily Swing OOS Evaluation vs Buy-and-Hold Benchmarks.

Evaluates the FROZEN textbook rules in ``engine/swing_library.py``
(``BROOKS_SWING_2R``, ``ICT_SWING_1R``, ``ICT_SWING_2R``, and their combined
portfolio) across ~95 current S&P 100 large-cap US equities (2017-06..2026-12),
explicitly separating:

- ``seen_24``: the 24 stocks already inspected in ``swing_library.py``
- ``unseen_sp100``: ~71 brand-new S&P 100 stocks (pure cross-stock OOS!)
- ``all_sp100``: full ~95-stock universe
- ``early_17_21`` vs ``oos_22_26`` chronological halves

Compares directly against realistic "Buy & Do Nothing" benchmarks over the
exact same dates:
- ``SPY`` (S&P 500 ETF, dividend-reinvested ``adjclose``)
- ``QQQ`` (Nasdaq-100 ETF)
- ``SHV`` (Short US Treasury / Risk-Free T-Bill ETF)
- ``EQ_SP100`` (Equal-weight Buy-and-Hold of the exact same S&P 100 stocks;
  note survivorship bias caveat is reported explicitly!)
- ``60_40`` (60% SPY + 40% TLT Buy-and-Hold)
- ``SWING_PLUS_SHV`` (Idle cash earns real daily ``SHV`` T-Bill return)
- ``CORE80_SWING20`` (80% SPY buy-and-hold + 20% dedicated swing sleeve;
  and 100% cash-backed ``SPY + SWING`` correlation/drawdown check)
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu_batch import digest
from engine.swing_data import STOCK_SYMBOLS_1D, fetch_yahoo_series
from engine.swing_library import simulate_brooks_swing, simulate_ict_swing

SEEN_24 = set(STOCK_SYMBOLS_1D)

# 95 liquid S&P 100 large-cap stocks with full 2016-2026 Yahoo daily history
# (excludes recent spin-offs/IPOs lacking 10y history like PLTR, ABNB, GEHC, KVUE, SOLV)
SP100_UNIVERSE = (
    # Seen 24
    "NVDA", "AAPL", "GOOGL", "MSFT", "AMZN", "META", "TSLA", "AMD",
    "AVGO", "NFLX", "JPM", "BAC", "GS", "XOM", "CVX", "WMT",
    "COST", "JNJ", "UNH", "LLY", "HD", "DIS", "BA", "CAT",
    # Brand-new unseen ~71 S&P 100 large caps
    "ABBV", "ABT", "ACN", "ADBE", "AIG", "AMGN", "AMT", "AXP",
    "BK", "BKNG", "BLK", "BMY", "BRK-B", "C", "CHTR", "CL",
    "CMCSA", "COF", "COP", "CRM", "CSCO", "CVS", "DE", "DHR",
    "DUK", "EMR", "F", "FDX", "GD", "GE", "GILD", "GM",
    "HON", "IBM", "INTC", "INTU", "ISRG", "KO", "LIN", "LMT",
    "LOW", "MA", "MCD", "MDLZ", "MDT", "MET", "MMM", "MO",
    "MRK", "MS", "NEE", "NKE", "NOW", "ORCL", "PEP", "PFE",
    "PG", "PM", "PYPL", "QCOM", "RTX", "SBUX", "SCHW", "SO",
    "SPG", "T", "TGT", "TMO", "TMUS", "TXN", "UNP", "UPS",
    "USB", "V", "VZ", "WFC",
)

BENCHMARK_ETFS = ("SPY", "QQQ", "TLT", "SHV")


def prefetch_sp100(
    cache_dir: Path = Path("results/swing-cache"),
    max_workers: int = 6,
) -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
    """Fetch & pin 10y daily Yahoo JSONs for all S&P 100 stocks and benchmarks."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    symbols = list(dict.fromkeys((*SP100_UNIVERSE, *BENCHMARK_ETFS)))
    frames: dict[str, pd.DataFrame] = {}
    manifest: dict[str, str] = {}

    def _job(sym: str):
        local_m: dict[str, str] = {}
        df = fetch_yahoo_series(sym, "1d", "10y", cache_dir, local_m)
        return sym, df, local_m

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_job, s): s for s in symbols}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                s, df, lm = fut.result()
                frames[s] = df
                manifest.update(lm)
            except Exception as exc:
                print(f"[WARN] failed to fetch {sym}: {exc}", flush=True)

    (cache_dir / "sp100_1d_sha256.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return frames, manifest


def daily_equity_curve_with_cash(
    trades_df: pd.DataFrame,
    dates: pd.DatetimeIndex,
    shv_daily_ret: pd.Series,
    *,
    max_slots: int = 8,
    risk_per_trade: float = 0.01,
    max_gross: float = 1.0,
    cost_per_side: float = 0.0003,
    earn_cash_yield: bool = False,
) -> tuple[pd.Series, dict]:
    """Causal daily NAV curve (realized-on-exit PnL + exact daily idle-cash SHV yield).

    Tracks daily active capital ``used_gross[d]`` so idle cash ``max(0, 1 - used_gross[d])``
    earns ``shv_daily_ret[d]`` when ``earn_cash_yield=True`` (zero magic assumptions).
    """
    date_strs = [str(d.date()) for d in dates]
    date_to_idx = {s: i for i, s in enumerate(date_strs)}
    n_days = len(date_strs)
    strat_pnl = np.zeros(n_days, dtype=float)
    used_notional_day = np.zeros(n_days, dtype=float)

    taken_pnls: list[tuple[int, float, float, float]] = []
    skipped = 0

    if not trades_df.empty:
        ordered = trades_df.sort_values(["entry_date", "symbol", "version"]).reset_index(drop=True)
        open_pos: list[tuple[str, float]] = []  # (exit_date, notional)
        for row in ordered.itertuples():
            open_pos = [(ed, n) for ed, n in open_pos if ed > row.entry_date]
            if len(open_pos) >= max_slots:
                skipped += 1
                continue
            used = sum(n for _, n in open_pos)
            rem = max_gross - used
            if rem <= 1e-9:
                skipped += 1
                continue
            stop_pct = abs(row.entry - row.initial_stop) / row.entry
            if stop_pct <= 0:
                continue
            slot_cap = max_gross / max_slots
            notional = min(risk_per_trade / stop_pct, slot_cap, rem)
            net_pnl = (row.raw_gross - 2.0 * cost_per_side) * notional
            open_pos.append((row.exit_date, notional))

            # Map entry/exit indices to trading calendar
            e_idx = date_to_idx.get(row.entry_date)
            if e_idx is None:
                e_idx = int(np.searchsorted(date_strs, row.entry_date))
            x_idx = date_to_idx.get(row.exit_date)
            if x_idx is None:
                x_idx = min(n_days - 1, int(np.searchsorted(date_strs, row.exit_date)))
            e_idx = min(e_idx, n_days - 1)
            x_idx = min(max(x_idx, e_idx), n_days - 1)

            used_notional_day[e_idx : x_idx + 1] += notional
            strat_pnl[x_idx] += net_pnl
            taken_pnls.append((x_idx, net_pnl, row.raw_gross, row.r_mult))

    shv_arr = shv_daily_ret.reindex(dates).fillna(0.0).to_numpy(float)
    idle_frac = np.clip(1.0 - used_notional_day, 0.0, 1.0)
    daily_ret = strat_pnl + (idle_frac * shv_arr if earn_cash_yield else 0.0)
    nav = pd.Series(np.cumprod(1.0 + daily_ret), index=dates)

    # Metrics
    peak = nav.cummax().clip(lower=1.0)
    max_dd = float((1.0 - nav / peak).max())
    total_ret = float(nav.iat[-1] - 1.0)
    years = max(n_days / 252.0, 1e-6)
    cagr = float((1.0 + total_ret) ** (1.0 / years) - 1.0) if (1.0 + total_ret) > 0 else -1.0
    std = float(np.std(daily_ret, ddof=1)) if n_days > 1 else 0.0
    sharpe = (float(np.mean(daily_ret)) / std * np.sqrt(252)) if std > 0 else 0.0
    calmar = (cagr / max_dd) if max_dd > 0 else 0.0
    taken = len(taken_pnls)
    wins = sum(1 for r in taken_pnls if r[1] > 0)

    def _ex_top(k: int) -> float:
        if taken <= k:
            return 0.0
        drop = set(sorted(range(taken), key=lambda idx: taken_pnls[idx][1], reverse=True)[:k])
        pnl_copy = np.zeros(n_days, dtype=float)
        for idx, rec in enumerate(taken_pnls):
            if idx not in drop:
                pnl_copy[rec[0]] += rec[1]
        r_copy = pnl_copy + (idle_frac * shv_arr if earn_cash_yield else 0.0)
        return float(np.prod(1.0 + r_copy) - 1.0)

    stats = dict(
        taken=taken,
        skipped=skipped,
        wins=wins,
        win_rate=(wins / taken) if taken else 0.0,
        avg_raw_bp=float(np.mean([r[2] for r in taken_pnls]) * 10000) if taken else 0.0,
        avg_invested=float(np.mean(np.minimum(used_notional_day, max_gross))),
        total_ret=total_ret,
        cagr=cagr,
        max_dd=max_dd,
        calmar=calmar,
        sharpe=sharpe,
        ex_top1=_ex_top(1),
        ex_top3=_ex_top(3),
    )
    return nav, stats


def _bench_stats(nav: pd.Series, name: str, dates: pd.DatetimeIndex) -> dict:
    sub = nav.reindex(dates).ffill().dropna()
    sub = sub / sub.iat[0]
    rets = sub.pct_change().dropna()
    total_ret = float(sub.iat[-1] - 1.0)
    years = max(len(sub) / 252.0, 1e-6)
    cagr = float((1.0 + total_ret) ** (1.0 / years) - 1.0)
    max_dd = float((1.0 - sub / sub.cummax()).max())
    sharpe = float(rets.mean() / rets.std() * np.sqrt(252)) if rets.std() > 0 else 0.0
    calmar = (cagr / max_dd) if max_dd > 0 else 0.0
    return dict(
        name=name,
        taken=0,
        win_rate=np.nan,
        avg_raw_bp=np.nan,
        avg_invested=1.0,
        total_ret=total_ret,
        cagr=cagr,
        max_dd=max_dd,
        calmar=calmar,
        sharpe=sharpe,
        ex_top1=np.nan,
        ex_top3=np.nan,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("results/swing-cache"))
    parser.add_argument("--out", type=Path, default=Path("results/sp100-daily-eval"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    print("Fetching / loading 10y daily Yahoo data for S&P 100 + benchmarks...", flush=True)
    frames, _ = prefetch_sp100(args.cache)

    spy_df = frames["SPY"]
    qqq_df = frames["QQQ"]
    tlt_df = frames["TLT"]
    shv_df = frames["SHV"]
    shv_ret = shv_df["close"].pct_change().fillna(0.0)

    # Keep only S&P 100 stocks with full 2017-01..2026-12 coverage (>= 2400 trading days)
    eligible = sorted(
        s for s in SP100_UNIVERSE if s in frames and len(frames[s]) >= 2400
    )
    unseen_syms = [s for s in eligible if s not in SEEN_24]
    seen_syms = [s for s in eligible if s in SEEN_24]
    print(f"Eligible S&P 100 stocks (>=2400d): {len(eligible)} (seen_24={len(seen_syms)}, unseen_oos={len(unseen_syms)})", flush=True)

    # Simulate frozen BROOKS_SWING_2R, ICT_SWING_1R, ICT_SWING_2R across all eligible stocks
    all_trades: list[dict] = []
    for sym in eligible:
        df = frames[sym]
        for tr in simulate_brooks_swing(df, sym, "1d", "BROOKS_SWING_2R", cost_per_side=0.0003, conservative=True, start_date="2017-06-01"):
            tr["unseen"] = sym not in SEEN_24
            all_trades.append(tr)
        for v in ("ICT_SWING_1R", "ICT_SWING_2R"):
            for tr in simulate_ict_swing(df, sym, "1d", v, cost_per_side=0.0003, conservative=True, start_date="2017-06-01"):
                tr["unseen"] = sym not in SEEN_24
                all_trades.append(tr)

    tdf = pd.DataFrame(all_trades)
    tdf.to_csv(args.out / "sp100_trades.csv", index=False)

    # Equal-weight Buy-and-Hold of the exact same S&P 100 stocks (day-1 equal weight, do nothing!)
    close_mat = pd.DataFrame({s: frames[s]["close"] for s in eligible}).loc["2017-06-01":"2026-12-23"].ffill()

    windows = [
        ("10y (2017-2026)", "2017-06-01", "2026-12-23"),
        ("early (2017-2021)", "2017-06-01", "2021-12-31"),
        ("oos (2022-2026)", "2022-01-03", "2026-12-23"),
    ]

    summary_rows = []
    for w_label, w_start, w_end in windows:
        dates = spy_df.loc[w_start:w_end].index
        sub_t = tdf[(tdf.entry_date >= w_start) & (tdf.entry_date <= w_end)]

        # 1. Buy-and-Hold Benchmarks ("买了不做任何操作")
        spy_nav = spy_df.loc[dates, "close"] / spy_df.loc[dates, "close"].iat[0]
        qqq_nav = qqq_df.loc[dates, "close"] / qqq_df.loc[dates, "close"].iat[0]
        shv_nav = shv_df.loc[dates, "close"] / shv_df.loc[dates, "close"].iat[0]
        tlt_nav = tlt_df.loc[dates, "close"] / tlt_df.loc[dates, "close"].iat[0]
        b6040_nav = 0.6 * spy_nav + 0.4 * tlt_nav

        sub_mat = close_mat.loc[dates]
        eq_all_nav = (sub_mat / sub_mat.iloc[0]).mean(axis=1)
        eq_unseen_nav = (sub_mat[unseen_syms] / sub_mat[unseen_syms].iloc[0]).mean(axis=1)

        for b_name, b_nav in [
            ("BH_SPY (买标普500不动)", spy_nav),
            ("BH_QQQ (买纳指100不动)", qqq_nav),
            ("BH_60_40 (60%SPY+40%TLT不动)", b6040_nav),
            (f"BH_EQ_SP100 ({len(eligible)}股等权不动*)", eq_all_nav),
            (f"BH_EQ_UNSEEN ({len(unseen_syms)}新股等权不动*)", eq_unseen_nav),
            ("BH_SHV (买美国短债吃利息)", shv_nav),
        ]:
            row = _bench_stats(b_nav, b_name, dates)
            row["window"] = w_label
            row["corr_spy"] = float(b_nav.pct_change().corr(spy_nav.pct_change()))
            summary_rows.append(row)

        # 2. Pure Strategy & Cash/Equity Overlays
        cases = [
            ("ALL_BROOKS_2R (1%r, 0%cash)", sub_t[sub_t.version == "BROOKS_SWING_2R"], 8, 0.01, False),
            ("ALL_ICT_1R (1%r, 0%cash)", sub_t[sub_t.version == "ICT_SWING_1R"], 8, 0.01, False),
            ("ALL_COMB (1%r, 0%cash)", sub_t[sub_t.version.isin(["BROOKS_SWING_2R", "ICT_SWING_1R"])], 8, 0.01, False),
            ("UNSEEN_71_BROOKS_2R (1%r)", sub_t[(sub_t.unseen) & (sub_t.version == "BROOKS_SWING_2R")], 8, 0.01, False),
            ("UNSEEN_71_ICT_1R (1%r)", sub_t[(sub_t.unseen) & (sub_t.version == "ICT_SWING_1R")], 8, 0.01, False),
            ("UNSEEN_71_COMB (1%r, 0%cash)", sub_t[(sub_t.unseen) & (sub_t.version.isin(["BROOKS_SWING_2R", "ICT_SWING_1R"]))], 8, 0.01, False),
            ("ALL_COMB_2pctRisk (2%r, 1x)", sub_t[sub_t.version.isin(["BROOKS_SWING_2R", "ICT_SWING_1R"])], 5, 0.02, False),
            ("ALL_COMB + SHV短债 (1%r)", sub_t[sub_t.version.isin(["BROOKS_SWING_2R", "ICT_SWING_1R"])], 8, 0.01, True),
            ("ALL_COMB + SHV短债 (2%r)", sub_t[sub_t.version.isin(["BROOKS_SWING_2R", "ICT_SWING_1R"])], 5, 0.02, True),
            ("UNSEEN_71_COMB + SHV短债 (2%r)", sub_t[(sub_t.unseen) & (sub_t.version.isin(["BROOKS_SWING_2R", "ICT_SWING_1R"]))], 5, 0.02, True),
        ]
        comb_nav_2r = None
        for label, df_sub, slots, rpt, earn_shv in cases:
            nav, st = daily_equity_curve_with_cash(
                df_sub, dates, shv_ret,
                max_slots=slots, risk_per_trade=rpt, max_gross=1.0,
                cost_per_side=0.0003, earn_cash_yield=earn_shv,
            )
            if label == "ALL_COMB + SHV短债 (2%r)":
                comb_nav_2r = nav
            st["name"] = label
            st["window"] = w_label
            st["corr_spy"] = float(nav.pct_change().corr(spy_nav.pct_change()))
            summary_rows.append(st)

        # 3. Practical Portfolio Overlay: 80% SPY + 20% Swing+SHV vs 60% SPY + 40% Swing+SHV
        if comb_nav_2r is not None:
            for w_spy, lbl in [(0.8, "BLEND_80SPY_20SWING"), (0.6, "BLEND_60SPY_40SWING")]:
                bl_ret = w_spy * spy_nav.pct_change().fillna(0.0) + (1.0 - w_spy) * comb_nav_2r.pct_change().fillna(0.0)
                bl_nav = (1.0 + bl_ret).cumprod()
                row = _bench_stats(bl_nav, lbl, dates)
                row["window"] = w_label
                row["corr_spy"] = float(bl_nav.pct_change().corr(spy_nav.pct_change()))
                summary_rows.append(row)

    res_df = pd.DataFrame(summary_rows)
    res_df.to_csv(args.out / "sp100_vs_buyhold.csv", index=False)

    cols = ["name", "taken", "win_rate", "avg_raw_bp", "avg_invested", "total_ret", "cagr", "max_dd", "calmar", "sharpe", "ex_top1", "corr_spy"]
    pd.set_option("display.max_rows", 200)
    pd.set_option("display.width", 220)
    for w_label, _, _ in windows:
        print(f"\n================ {w_label} ================")
        sub = res_df[res_df.window == w_label][cols]
        print(sub.to_string(index=False, float_format=lambda x: f"{x:.4f}"))


if __name__ == "__main__":
    main()
