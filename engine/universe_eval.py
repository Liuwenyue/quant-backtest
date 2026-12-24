"""Multi-symbol cross-stock OOS evaluation & dynamic capital-pool simulator.

Evaluates the FROZEN strict-library engines (``engine.ict_2022_library`` and
``engine.brooks_library``) with ZERO parameter changes across multi-symbol
US equity & ETF 1-minute datasets cached in ``results/fft-cache/``:

- ``2022h1_39``: 39 liquid symbols (7 ETFs + 32 stocks), 2022-01-03..2022-07-29
  (144 sessions, bear market; 37 strictly unseen OOS symbols).
- ``history_11``: 11 independent Nasdaq mega-caps (>=90% coverage),
  2022-08-02..2024-08-19 (515 sessions; 8 strictly unseen OOS stocks).
- ``bridge_18``: 18 liquid symbols (4 ETFs + 14 stocks), 2024-08-20..2025-03-27
  (151 sessions; 15 strictly unseen OOS symbols).
- ``validation_top9``: 9 highest-coverage stocks in ``validation.parquet``,
  2025-03-28..2026-09-28 (sparse IEX coverage, diagnostic 4th regime).

Also compares static ``1/N`` per-stock capital splits against strictly causal
intraday dynamic slot allocation (pooled cash, capped at 1x or 2x gross) and
fee/slippage sensitivity.
"""

from __future__ import annotations

import argparse
import ast
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from engine.brooks_library import CrossSessionState
from engine.brooks_library import run_day as brooks_run_day
from engine.constants import COST_PER_SIDE
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_compare import session_rows
from engine.fangfangtu_expand import (
    NY,
    PRICE,
    grid,
    portfolio_curve,
    restore_snapshot,
)
from engine.fangfangtu_patterns import RISK, aggregate
from engine.ict_2022_library import daily_bias
from engine.ict_2022_library import run_day as ict_run_day

ORIG_SYMBOLS = set(DEFAULT_SYMBOLS)  # NVDA, AAPL, GOOGL (seen during research)

ETFS = {"SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLK", "TLT", "GLD"}

SYMBOLS_2022H1 = (
    "SPY", "QQQ", "IWM", "XLF", "XLE", "XLK", "TLT",
    "AAPL", "MSFT", "NVDA", "TSLA", "AMD", "INTC", "QCOM", "MU",
    "JPM", "BAC", "WFC", "C", "MS",
    "XOM", "CVX", "OXY", "SLB",
    "WMT", "PFE", "JNJ", "DIS", "BA", "F", "UBER", "PYPL",
    "ORCL", "SBUX", "KO", "T", "VZ", "CSCO", "NKE",
)

# 11 independent >=90%-coverage symbols in history.parquet (excluding GOOG duplicate of GOOGL)
SYMBOLS_HISTORY = (
    "AAPL", "AMZN", "CMCSA", "GILD", "GOOGL", "META", "MSFT", "NVDA", "PEP", "QCOM", "TSLA",
)

SYMBOLS_BRIDGE = (
    "SPY", "QQQ", "IWM", "XLE",
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "TSLA", "AMD", "AVGO",
    "INTC", "MU", "BAC", "XOM", "PLTR", "UBER",
)

# Top-9 liquid symbols in validation.parquet (>=113 complete 390m sessions)
SYMBOLS_VALIDATION_TOP = (
    "NVDA", "AAPL", "AMZN", "TSLA", "NFLX", "GOOGL", "MSFT", "AVGO", "BAC",
)

UNIVERSE_ORDER = ("2022h1_39", "history_11", "bridge_18", "validation_top9")
STRATEGIES = ("ICT_LIB_1R", "ICT_LIB_2R", "BROOKS_RUNNER")


def _clean_ohlcv_frame(raw: pd.DataFrame, symbol: str, ticker_col: str) -> pd.DataFrame:
    sub = raw[raw[ticker_col] == symbol]
    if sub.empty:
        return pd.DataFrame(columns=PRICE)
    df = sub.set_index("timestamp")[PRICE].sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_convert(NY).tz_localize(None)
    return df[~df.index.duplicated(keep=False)]


def load_universe(name: str, cache: Path) -> tuple[list[tuple[str, pd.DataFrame]], dict[str, pd.DatetimeIndex]]:
    cache = Path(cache)
    if name == "2022h1_39":
        cal = grid("2022-01-03", "2022-07-29")
        files = sorted(cache.glob("ohlcv_2022-*.parquet"))
        parts = [
            pd.read_parquet(
                f,
                columns=["ticker", "timestamp", *PRICE],
                filters=[("ticker", "in", list(SYMBOLS_2022H1))],
            )
            for f in files
        ]
        raw = pd.concat(parts, ignore_index=True)
        raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
        frames = [(s, _clean_ohlcv_frame(raw, s, "ticker")) for s in SYMBOLS_2022H1]
        return frames, cal

    if name == "history_11":
        cal = grid("2022-08-02", "2024-08-19")
        path = cache / "history.parquet"
        cols = [
            str(("date", "")),
            *(str((s, f)) for s in SYMBOLS_HISTORY for f in PRICE),
        ]
        q = pd.read_parquet(path, columns=cols)
        q.columns = pd.MultiIndex.from_tuples([ast.literal_eval(c) for c in q.columns])
        q.index = q.pop(("date", ""))
        q = q.sort_index()
        frames = []
        for s in SYMBOLS_HISTORY:
            df = q[s][PRICE].copy()
            # Only NVDA in history.parquet has the 8 pre-split unadjusted days;
            # all other symbols in SYMBOLS_HISTORY are continuous split-adjusted.
            if s == "NVDA":
                df = restore_snapshot(s, df)
            frames.append((s, df))
        return frames, cal

    if name == "bridge_18":
        cal = grid("2024-08-20", "2025-03-27")
        files = sorted(cache.glob("ohlcv_2024-*.parquet")) + sorted(
            cache.glob("ohlcv_2025-*.parquet")
        )
        parts = [
            pd.read_parquet(
                f,
                columns=["ticker", "timestamp", *PRICE],
                filters=[("ticker", "in", list(SYMBOLS_BRIDGE))],
            )
            for f in files
        ]
        raw = pd.concat(parts, ignore_index=True)
        raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
        frames = [(s, _clean_ohlcv_frame(raw, s, "ticker")) for s in SYMBOLS_BRIDGE]
        return frames, cal

    if name == "validation_top9":
        cal = grid("2025-03-28", "2026-09-28")
        raw = pd.read_parquet(
            cache / "validation.parquet",
            columns=["symbol", "timestamp", *PRICE],
            filters=[("symbol", "in", list(SYMBOLS_VALIDATION_TOP))],
        )
        raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
        frames = [(s, _clean_ohlcv_frame(raw, s, "symbol")) for s in SYMBOLS_VALIDATION_TOP]
        return frames, cal

    raise ValueError(f"Unknown universe: {name}")


def _has_split_jump(prev_close: float | None, cur_open: float) -> bool:
    if prev_close is None or prev_close <= 0:
        return False
    ratio = cur_open / prev_close
    return ratio < 0.55 or ratio > 1.80


def run_universe_strategies(
    frames: list[tuple[str, pd.DataFrame]],
    calendar: dict[str, pd.DatetimeIndex],
    universe_name: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Run frozen ICT_LIB_1R, ICT_LIB_2R, and BROOKS_RUNNER across all frames."""
    trade_rows: list[dict] = []
    daily_rows: list[dict] = []

    for symbol, frame in frames:
        ict_hist: list[dict] = []
        ict_prev_bars = None
        brooks_state = CrossSessionState()
        last_close: float | None = None

        for day, rows, reason, reset in session_rows(frame, calendar):
            if reset or reason:
                ict_hist = []
                ict_prev_bars = None
                brooks_state = CrossSessionState()
                last_close = None
            if reason:
                continue

            cur_open = float(rows["open"].iat[0])
            if _has_split_jump(last_close, cur_open):
                # Defensive split guard: never let an unadjusted overnight split
                # jump corrupt cross-session daily bias or continuous EMAs.
                ict_hist = []
                ict_prev_bars = None
                brooks_state = CrossSessionState()

            rows_t = rows.assign(time=rows.index.strftime("%H:%M"))

            # 1. Frozen ICT_LIB_1R and ICT_LIB_2R
            bias, up_d, dn_d = daily_bias(ict_hist)
            for v in ("ICT_LIB_1R", "ICT_LIB_2R"):
                d_trades, d_alt, _ = ict_run_day(
                    rows_t, bias, up_d, dn_d, v, prev_bars=ict_prev_bars
                )
                for r in d_trades:
                    trade_rows.append(
                        dict(
                            r,
                            universe=universe_name,
                            version=v,
                            symbol=symbol,
                            date=day,
                            unseen=symbol not in ORIG_SYMBOLS,
                            asset_class="ETF" if symbol in ETFS else "STOCK",
                        )
                    )
                daily_rows.append(
                    dict(
                        universe=universe_name,
                        version=v,
                        symbol=symbol,
                        date=day,
                        unseen=symbol not in ORIG_SYMBOLS,
                        asset_class="ETF" if symbol in ETFS else "STOCK",
                        trades=len(d_trades),
                        gross=sum(t["gross"] for t in d_trades),
                        net=sum(t["net"] for t in d_trades),
                        one_tick=sum(t["net_tick"] for t in d_trades),
                        low_first=sum(t["net"] for t in d_alt),
                        ambiguous=sum(t["ambiguous"] for t in d_trades),
                    )
                )

            bars_today, _ = aggregate(rows_t)
            ict_hist.append(
                dict(
                    o=bars_today[0].o,
                    h=max(b.h for b in bars_today),
                    l=min(b.l for b in bars_today),
                    c=bars_today[-1].c,
                )
            )
            ict_prev_bars = bars_today

            # 2. Frozen BROOKS_RUNNER
            b_trades, b_alt, _, brooks_state = brooks_run_day(
                rows_t, brooks_state, "BROOKS_RUNNER"
            )
            for r in b_trades:
                trade_rows.append(
                    dict(
                        r,
                        universe=universe_name,
                        version="BROOKS_RUNNER",
                        symbol=symbol,
                        date=day,
                        unseen=symbol not in ORIG_SYMBOLS,
                        asset_class="ETF" if symbol in ETFS else "STOCK",
                    )
                )
            daily_rows.append(
                dict(
                    universe=universe_name,
                    version="BROOKS_RUNNER",
                    symbol=symbol,
                    date=day,
                    unseen=symbol not in ORIG_SYMBOLS,
                    asset_class="ETF" if symbol in ETFS else "STOCK",
                    trades=len(b_trades),
                    gross=sum(t["gross"] for t in b_trades),
                    net=sum(t["net"] for t in b_trades),
                    one_tick=sum(t["net_tick"] for t in b_trades),
                    low_first=sum(t["net"] for t in b_alt),
                    ambiguous=sum(t["ambiguous"] for t in b_trades),
                )
            )
            last_close = float(rows["close"].iat[-1])

    trades_df = pd.DataFrame(trade_rows)
    daily_df = pd.DataFrame(daily_rows)
    return trades_df, daily_df


def summarize_static(
    trades_df: pd.DataFrame,
    daily_df: pd.DataFrame,
    calendar_dates: list[str],
    symbols: list[str],
    version: str,
) -> dict:
    """Compute equal-weight 1/N portfolio stats (same convention as 7-panel eval)."""
    n_syms = len(symbols)
    d = daily_df[(daily_df.version == version) & (daily_df.symbol.isin(symbols))]
    t = (
        trades_df[(trades_df.version == version) & (trades_df.symbol.isin(symbols))]
        if not trades_df.empty
        else pd.DataFrame()
    )
    if d.empty or n_syms == 0:
        return dict(
            trades=0, wins=0, win_rate=0.0, net=0.0, gross=0.0, one_tick=0.0,
            low_first=0.0, drawdown=0.0, ex_top1=0.0, ex_top3=0.0, sharpe=0.0,
            mean_trade_net=0.0, trade_sum_net=0.0,
        )
    curve = portfolio_curve(d, calendar_dates, n_syms)
    net = float(curve.net_nav.iat[-1] - 1)
    gross = float(curve.gross_nav.iat[-1] - 1)
    one_tick = float(curve.one_tick_nav.iat[-1] - 1)
    low_first = float(curve.low_first_nav.iat[-1] - 1)
    dd = float(curve.drawdown.max())
    daily_ret = curve["net"].to_numpy(float)
    std = float(np.std(daily_ret, ddof=1)) if len(daily_ret) > 1 else 0.0
    sharpe = (float(np.mean(daily_ret)) / std * np.sqrt(252)) if std > 0 else 0.0

    n_tr = len(t)
    wins = int((t.net > 0).sum()) if n_tr else 0
    win_rate = wins / n_tr if n_tr else 0.0
    mean_tr = float(t.net.mean()) if n_tr else 0.0
    sum_tr = float(t.net.sum()) if n_tr else 0.0

    # Ex-top1 and ex-top3 portfolio net (removing the 1 or 3 largest winning trades)
    def _ex_top_k(k: int) -> float:
        if n_tr <= k:
            return 0.0
        top_idx = t["net"].nlargest(k).index
        rem = t.drop(index=top_idx)
        by_day = rem.groupby("date")["net"].sum().reindex(calendar_dates, fill_value=0.0) / n_syms
        return float((1.0 + by_day).prod() - 1.0)

    return dict(
        symbols=n_syms,
        sessions=len(calendar_dates),
        trades=n_tr,
        wins=wins,
        win_rate=win_rate,
        gross=gross,
        net=net,
        one_tick=one_tick,
        low_first=low_first,
        drawdown=dd,
        ex_top1=_ex_top_k(1),
        ex_top3=_ex_top_k(3),
        sharpe=sharpe,
        mean_trade_net=mean_tr,
        trade_sum_net=sum_tr,
        ambiguous=int(t["ambiguous"].sum()) if n_tr and "ambiguous" in t else 0,
    )


@dataclass(frozen=True)
class PoolConfig:
    """Strictly causal intraday dynamic capital-pool simulator."""

    name: str
    max_slots: int
    risk_per_trade: float
    max_gross_leverage: float
    cost_per_side: float = COST_PER_SIDE


def simulate_pooled_portfolio(
    trades_df: pd.DataFrame,
    calendar_dates: list[str],
    config: PoolConfig,
) -> dict:
    """Replay trades chronologically through a shared cash pool (zero lookahead).

    Each trade is sized by ``min(risk_per_trade / stop_pct, max_gross_leverage / max_slots)``
    subject to at most ``max_slots`` concurrent intraday open positions and
    total concurrent gross exposure <= ``max_gross_leverage``.
    All positions close before 16:00 ET (intraday-only strategies), so slots
    reset cleanly each session.
    """
    if trades_df.empty:
        return dict(
            config=config.name, taken=0, skipped_full=0, wins=0, win_rate=0.0,
            net=0.0, cagr=0.0, drawdown=0.0, sharpe=0.0, ret_dd=0.0,
            avg_notional=0.0, max_concurrent=0, ex_top1=0.0, ex_top3=0.0,
        )

    ordered = trades_df.sort_values(
        ["date", "entry_time", "symbol", "version"]
    ).reset_index(drop=True)

    daily_pnl: dict[str, float] = {d: 0.0 for d in calendar_dates}
    taken_pnls: list[tuple[str, float]] = []
    skipped_full = 0
    max_conc_seen = 0
    notionals: list[float] = []

    for day, grp in ordered.groupby("date", sort=True):
        if day not in daily_pnl:
            continue
        # Active open positions: list of (exit_time, notional)
        open_pos: list[tuple[str, float]] = []
        for row in grp.itertuples():
            # Release any positions that exited strictly before or at this entry_time
            open_pos = [(et, n) for et, n in open_pos if et > row.entry_time]
            if len(open_pos) >= config.max_slots:
                skipped_full += 1
                continue
            used_gross = sum(n for _, n in open_pos)
            rem_gross = config.max_gross_leverage - used_gross
            if rem_gross <= 1e-9:
                skipped_full += 1
                continue

            stop_pct = abs(row.entry - row.initial_stop) / row.entry
            if stop_pct <= 0:
                continue
            slot_cap = config.max_gross_leverage / config.max_slots
            notional = min(config.risk_per_trade / stop_pct, slot_cap, rem_gross)
            # Reconstruct unscaled gross return from recorded trade (gross = raw_gross * fraction)
            raw_gross = (row.gross / row.fraction) if row.fraction > 0 else 0.0
            trade_net = (raw_gross - 2.0 * config.cost_per_side) * notional

            open_pos.append((row.exit_time, notional))
            max_conc_seen = max(max_conc_seen, len(open_pos))
            notionals.append(notional)
            daily_pnl[day] += trade_net
            taken_pnls.append((day, trade_net))

    rets = np.array([daily_pnl[d] for d in calendar_dates], dtype=float)
    nav = np.cumprod(1.0 + rets)
    peak = np.maximum(np.maximum.accumulate(nav), 1.0)
    dd = float(np.max(1.0 - nav / peak)) if len(nav) else 0.0
    total_net = float(nav[-1] - 1.0) if len(nav) else 0.0
    years = len(calendar_dates) / 252.0
    cagr = float((1.0 + total_net) ** (1.0 / years) - 1.0) if years > 0 and (1.0 + total_net) > 0 else -1.0
    std = float(np.std(rets, ddof=1)) if len(rets) > 1 else 0.0
    sharpe = (float(np.mean(rets)) / std * np.sqrt(252)) if std > 0 else 0.0
    wins = sum(1 for _, p in taken_pnls if p > 0)
    taken = len(taken_pnls)

    def _ex_top(k: int) -> float:
        if taken <= k:
            return 0.0
        sorted_idx = sorted(range(taken), key=lambda idx: taken_pnls[idx][1], reverse=True)
        drop = set(sorted_idx[:k])
        d_map = {d: 0.0 for d in calendar_dates}
        for idx, (d, p) in enumerate(taken_pnls):
            if idx not in drop:
                d_map[d] += p
        arr = np.array([d_map[d] for d in calendar_dates], dtype=float)
        return float(np.prod(1.0 + arr) - 1.0)

    return dict(
        config=config.name,
        sessions=len(calendar_dates),
        taken=taken,
        skipped_full=skipped_full,
        wins=wins,
        win_rate=(wins / taken) if taken else 0.0,
        net=total_net,
        cagr=cagr,
        drawdown=dd,
        ret_dd=(total_net / dd) if dd > 0 else 0.0,
        sharpe=sharpe,
        avg_notional=float(np.mean(notionals)) if notionals else 0.0,
        max_concurrent=max_conc_seen,
        ex_top1=_ex_top(1),
        ex_top3=_ex_top(3),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path, default=Path("results/universe-eval"))
    parser.add_argument(
        "--universes",
        default=",".join(UNIVERSE_ORDER),
        help="Comma-separated universe names",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    universes = [u.strip() for u in args.universes.split(",") if u.strip()]

    all_trades_list = []
    all_daily_list = []
    summary_rows = []
    calendars: dict[str, list[str]] = {}

    for u in universes:
        print(f"\n=== Running universe: {u} ===", flush=True)
        frames, cal = load_universe(u, args.cache)
        cal_dates = sorted(cal.keys())
        calendars[u] = cal_dates
        syms_all = [s for s, _ in frames]
        syms_unseen = [s for s in syms_all if s not in ORIG_SYMBOLS]
        syms_etf = [s for s in syms_all if s in ETFS]
        syms_stock = [s for s in syms_all if s not in ETFS]

        trades_df, daily_df = run_universe_strategies(frames, cal, u)
        all_trades_list.append(trades_df)
        all_daily_list.append(daily_df)

        # Save per-universe trades & daily
        trades_df.to_csv(args.out / f"{u}_trades.csv", index=False)
        daily_df.to_csv(args.out / f"{u}_daily.csv", index=False)

        # Add 50/50 blend (ICT_LIB_1R + BROOKS_RUNNER) daily rows for static summary
        blend_parts = []
        for s in syms_all:
            d_ict = daily_df[(daily_df.version == "ICT_LIB_1R") & (daily_df.symbol == s)].set_index("date")
            d_brk = daily_df[(daily_df.version == "BROOKS_RUNNER") & (daily_df.symbol == s)].set_index("date")
            idx = d_ict.index.union(d_brk.index)
            b = pd.DataFrame(index=idx)
            for col in ("gross", "net", "one_tick", "low_first"):
                b[col] = 0.5 * d_ict[col].reindex(idx, fill_value=0.0) + 0.5 * d_brk[col].reindex(idx, fill_value=0.0)
            b["trades"] = d_ict["trades"].reindex(idx, fill_value=0) + d_brk["trades"].reindex(idx, fill_value=0)
            b["ambiguous"] = d_ict["ambiguous"].reindex(idx, fill_value=0) + d_brk["ambiguous"].reindex(idx, fill_value=0)
            b["universe"] = u
            b["version"] = "BLEND_50_50"
            b["symbol"] = s
            b["unseen"] = s not in ORIG_SYMBOLS
            b["asset_class"] = "ETF" if s in ETFS else "STOCK"
            blend_parts.append(b.reset_index())
        daily_plus = pd.concat([daily_df, *blend_parts], ignore_index=True)

        # Build blend trades (0.5 scaled net for ex-top calculations)
        if not trades_df.empty:
            t_blend = trades_df[trades_df.version.isin(("ICT_LIB_1R", "BROOKS_RUNNER"))].copy()
            t_blend["version"] = "BLEND_50_50"
            for col in ("gross", "net", "net_tick"):
                t_blend[col] = 0.5 * t_blend[col]
            trades_plus = pd.concat([trades_df, t_blend], ignore_index=True)
        else:
            trades_plus = trades_df

        subsets = [("all", syms_all), ("unseen_oos", syms_unseen)]
        if syms_etf:
            subsets.append(("etfs_only", syms_etf))
            subsets.append(("stocks_only", syms_stock))

        for sub_name, syms in subsets:
            if not syms:
                continue
            for v in (*STRATEGIES, "BLEND_50_50"):
                st = summarize_static(trades_plus, daily_plus, cal_dates, syms, v)
                st.update(universe=u, subset=sub_name, version=v)
                summary_rows.append(st)

        # Print compact table for this universe (all vs unseen_oos)
        sub_df = pd.DataFrame([r for r in summary_rows if r["universe"] == u])
        cols_show = ["subset", "version", "symbols", "trades", "win_rate", "gross", "net", "one_tick", "drawdown", "ex_top1", "sharpe"]
        print(sub_df[cols_show].to_string(index=False, float_format=lambda x: f"{x:.4f}"), flush=True)

    summary_df = pd.DataFrame(summary_rows)
    summary_df.to_csv(args.out / "static_summary.csv", index=False)

    all_trades = pd.concat([t for t in all_trades_list if not t.empty], ignore_index=True)
    all_trades.to_csv(args.out / "all_trades.csv", index=False)

    # Pooled capital-utilization simulation on the 3 strict >=90% panels stitched chronologically (2022-01..2025-03 = 810 sessions!)
    strict_universes = [u for u in ("2022h1_39", "history_11", "bridge_18") if u in calendars]
    stitched_dates = []
    for u in strict_universes:
        stitched_dates.extend(calendars[u])
    stitched_dates = sorted(set(stitched_dates))

    strict_trades = all_trades[all_trades.universe.isin(strict_universes)]
    pool_configs = [
        PoolConfig("pool_1x_3slot_0.5pct_3bp", max_slots=3, risk_per_trade=0.005, max_gross_leverage=1.0, cost_per_side=0.0003),
        PoolConfig("pool_1x_5slot_0.5pct_3bp", max_slots=5, risk_per_trade=0.005, max_gross_leverage=1.0, cost_per_side=0.0003),
        PoolConfig("pool_1x_3slot_1.0pct_3bp", max_slots=3, risk_per_trade=0.010, max_gross_leverage=1.0, cost_per_side=0.0003),
        PoolConfig("pool_2x_5slot_1.0pct_3bp", max_slots=5, risk_per_trade=0.010, max_gross_leverage=2.0, cost_per_side=0.0003),
        PoolConfig("pool_1x_3slot_0.5pct_0.5bp", max_slots=3, risk_per_trade=0.005, max_gross_leverage=1.0, cost_per_side=0.00005),
        PoolConfig("pool_2x_5slot_1.0pct_0.5bp", max_slots=5, risk_per_trade=0.010, max_gross_leverage=2.0, cost_per_side=0.00005),
    ]

    pool_rows = []
    for scope_name, t_scope in [
        ("all_symbols", strict_trades),
        ("unseen_oos_only", strict_trades[strict_trades.unseen]),
    ]:
        for strat_name, versions in [
            ("ICT_LIB_1R", ("ICT_LIB_1R",)),
            ("ICT_LIB_2R", ("ICT_LIB_2R",)),
            ("BROOKS_RUNNER", ("BROOKS_RUNNER",)),
            ("COMBINED_ICT1R_BROOKS", ("ICT_LIB_1R", "BROOKS_RUNNER")),
        ]:
            sub_t = t_scope[t_scope.version.isin(versions)]
            for cfg in pool_configs:
                res = simulate_pooled_portfolio(sub_t, stitched_dates, cfg)
                res.update(scope=scope_name, strategy=strat_name)
                pool_rows.append(res)

    pool_df = pd.DataFrame(pool_rows)
    pool_df.to_csv(args.out / "pooled_summary.csv", index=False)
    print("\n=== Pooled Dynamic Capital Simulation (2022-01..2025-03, 810 sessions) ===")
    p_cols = ["scope", "strategy", "config", "taken", "skipped_full", "win_rate", "net", "cagr", "drawdown", "ret_dd", "sharpe", "ex_top1", "ex_top3"]
    print(pool_df[p_cols].to_string(index=False, float_format=lambda x: f"{x:.4f}"), flush=True)


if __name__ == "__main__":
    main()
