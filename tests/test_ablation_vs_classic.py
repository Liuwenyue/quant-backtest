"""Causality and correctness tests for Route A ablations and Route B classic ETF strategies."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from engine.ablation_vs_classic import (
    build_macro_and_rs_tables,
    simulate_classic_etf_strategies,
    simulate_donchian_ablation,
    simulate_monthly_top_momentum,
)


def _synth_series(n: int, seed: int, drift: float = 0.0004, vol: float = 0.012) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2018-01-02", periods=n)
    r = rng.normal(drift, vol, size=n)
    c = 100.0 * np.cumprod(1.0 + r)
    o = np.concatenate([[100.0], c[:-1] * (1.0 + rng.normal(0, 0.002, size=n - 1))])
    h = np.maximum(o, c) * (1.0 + np.abs(rng.normal(0, 0.004, size=n)))
    l = np.minimum(o, c) * (1.0 - np.abs(rng.normal(0, 0.004, size=n)))
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=idx)


def test_classic_etf_strategies_strict_future_shock_causality():
    n = 600
    spy = _synth_series(n, 1, 0.0005, 0.012)
    qqq = _synth_series(n, 2, 0.0007, 0.016)
    gld = _synth_series(n, 3, 0.0003, 0.009)
    tlt = _synth_series(n, 4, 0.0001, 0.010)
    shv = _synth_series(n, 5, 0.0001, 0.0003)

    eval_dates = spy.index[260:]
    cut_pos = 180
    cut_dt = eval_dates[cut_pos]

    base = simulate_classic_etf_strategies(spy, qqq, gld, tlt, shv, eval_dates)

    # Violently shock every asset strictly AFTER cut_dt
    spy_s, qqq_s, gld_s, tlt_s, shv_s = (d.copy() for d in (spy, qqq, gld, tlt, shv))
    for d in (spy_s, qqq_s, gld_s, tlt_s, shv_s):
        d.loc[d.index > cut_dt] *= 2.5

    shocked = simulate_classic_etf_strategies(spy_s, qqq_s, gld_s, tlt_s, shv_s, eval_dates)

    for name in base:
        np.testing.assert_allclose(
            base[name].loc[:cut_dt].to_numpy(),
            shocked[name].loc[:cut_dt].to_numpy(),
            atol=1e-12,
            rtol=0,
            err_msg=f"Future leak detected in {name}",
        )


def test_route_a_macro_donchian_and_momentum_causality():
    n = 420
    spy = _synth_series(n, 10, 0.0006, 0.010)
    vix = _synth_series(n, 11, 0.0, 0.03)
    vix[["open", "high", "low", "close"]] = 18.0  # VIX < 30
    shv = _synth_series(n, 12, 0.0001, 0.0002)
    stocks = {f"S{k}": _synth_series(n, 100 + k, 0.0004 + k * 0.0001, 0.015) for k in range(6)}
    syms = sorted(stocks)
    dates = spy.index[210:]
    cut_dt = dates[100]

    macro_b, mom_b = build_macro_and_rs_tables(spy, vix, stocks, syms)
    nav_b = simulate_monthly_top_momentum(
        stocks, syms, dates, macro_b, mom_b, shv["close"].pct_change().fillna(0.0), top_k=3
    )
    don_b = simulate_donchian_ablation(
        stocks, syms, macro_b, mom_b, start_date=str(dates[0].date()), top_k=3
    )

    # Shock strictly after cut_dt
    spy_s = spy.copy()
    spy_s.loc[spy_s.index > cut_dt] *= 0.4
    stocks_s = {k: v.copy() for k, v in stocks.items()}
    for v in stocks_s.values():
        v.loc[v.index > cut_dt] *= 2.2
    macro_s, mom_s = build_macro_and_rs_tables(spy_s, vix, stocks_s, syms)
    nav_s = simulate_monthly_top_momentum(
        stocks_s, syms, dates, macro_s, mom_s, shv["close"].pct_change().fillna(0.0), top_k=3
    )
    don_s = simulate_donchian_ablation(
        stocks_s, syms, macro_s, mom_s, start_date=str(dates[0].date()), top_k=3
    )

    np.testing.assert_allclose(nav_b.loc[:cut_dt].to_numpy(), nav_s.loc[:cut_dt].to_numpy(), atol=1e-12, rtol=0)
    cut_str = str(cut_dt.date())
    b_pre = don_b[don_b.exit_date <= cut_str].reset_index(drop=True) if not don_b.empty else pd.DataFrame()
    s_pre = don_s[don_s.exit_date <= cut_str].reset_index(drop=True) if not don_s.empty else pd.DataFrame()
    if b_pre.empty and s_pre.empty:
        assert True
    else:
        pd.testing.assert_frame_equal(b_pre, s_pre)
