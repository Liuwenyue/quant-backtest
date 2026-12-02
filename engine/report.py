"""Print the frozen comparison. Numbers are sample outcomes, not a forecast."""

from __future__ import annotations

from engine.backtest import run
from engine.breaker import CircuitBreaker
from engine.calendar import PINNED_EXCHANGE_CALENDARS, is_session, session_close_hhmm
from engine.constants import COST_GRID, ORIGINAL_BLACKOUT, SESSION_BLACKOUT
from engine.costs import sensitivity_from_gross_percent
from engine.data import (
    TRADES_BLACKOUT,
    TRADES_NO_BLACKOUT,
    load_bars,
    load_trades,
    trade_summary,
)
from engine.diagnostics import cap_diagnostics
from engine.evaluate import by_regime, chronological_split, describe_performance
from engine.lookahead import assert_no_lookahead, grid_positions, lookahead_report
from engine.session import signal_end_for_day
from engine.stress import stress_table
from engine.warmup import startup_comparison


def _pct(x: float) -> str:
    return f"{100.0 * x:.4f}%"


def _print_grid(title: str, gross_pct: float, n: int) -> None:
    print(title)
    for rate, total in sensitivity_from_gross_percent(gross_pct, n, COST_GRID).items():
        print(f"  {100 * rate:.2f}% per side -> {total:.3f}%")


def main() -> None:
    bars = load_bars()
    official = trade_summary(load_trades(TRADES_NO_BLACKOUT))
    official_bo = trade_summary(load_trades(TRADES_BLACKOUT))
    locked = load_trades(TRADES_NO_BLACKOUT)
    aaoi_csv = load_trades("AAOI_v2_trades.csv")
    print("Educational sample only. Not a trading signal and not a forecast.")
    print(
        f"Locked baseline, v3 close-stop, no blackout: {official['trades']} trades, "
        f"sum of stored net_pct {official['total_net_pct']:.3f}"
    )
    print(
        f"Locked baseline, v3 close-stop, handover blackout: {official_bo['trades']} trades, "
        f"sum of stored net_pct {official_bo['total_net_pct']:.3f}"
    )
    print("Those two sums use a same-day volume cap and close-based stops. They stay the baseline.")
    _print_grid(
        "Cost sensitivity on the locked 56-trade gross (same trades, not a new rule):",
        float(locked["gross_pct"].sum()),
        len(locked),
    )
    print(
        "AAOI v2 trade file sums to "
        f"{aaoi_csv['net_pct'].sum():.3f}% over {len(aaoi_csv)} trades. "
        "Replaying v2 on the bundled AAOI_1m_bars.csv does not reproduce that file. "
        "The CSV is not a replay of the bars that are in the package."
    )
    _print_grid(
        "AAOI v2 file, commission only, no borrow (the rate is not locked):",
        float(aaoi_csv["gross_pct"].sum()),
        len(aaoi_csv),
    )
    raw = load_bars("NVDA_v2_expanded_bars.csv")
    diag = cap_diagnostics(raw)
    exp_net = float(f"{diag['expanding']['net_pct'].sum():.2f}")
    prior_net = float(f"{diag['prior_day']['net_pct'].sum():.2f}")
    print(
        "Diagnostics only, not baselines and not optimization results: "
        f"expanding-median cap {exp_net:.2f}% ({len(diag['expanding'])} trades); "
        f"prior-day-median cap {prior_net:.2f}% ({len(diag['prior_day'])} trades). "
        "The locked figure remains +0.03%."
    )
    corrected = run(bars)
    print(
        "Corrected mechanics on this one sample (causal cap, isolated spike, "
        "entry-bar high/low stops, early-close window) are not a replacement baseline: "
        f"{len(corrected)} trades, stop-fill sum {_pct(corrected['net_stop'].sum())}, "
        f"close-fill sum {_pct(corrected['net_close'].sum())} at 0.03% per side."
    )
    print("A close can be past the stop when the bar gaps or trades through it.")
    print("Session-calendar blackout keeps 2026-11-17 (earnings were after the close):")
    session = run(bars, blackout=set(SESSION_BLACKOUT))
    print(f"  {len(session)} trades, sum of net returns {_pct(session['net_stop'].sum())}")
    print("Handover calendar also drops 2026-11-17. That file is the historical control, not a new rule search:")
    historical = run(bars, blackout=set(ORIGINAL_BLACKOUT))
    print(f"  {len(historical)} trades, sum of net returns {_pct(historical['net_stop'].sum())}")
    print("Regime buckets use the finished session return. They do not change entries.")
    print(by_regime(bars, corrected).to_string(index=False))
    split = chronological_split(bars, corrected)
    print(
        f"Chronological split, rules not refit: train {split['train_trades']} trades "
        f"{_pct(split['train_net'])}, held-out {split['test_trades']} trades {_pct(split['test_net'])}"
    )
    print("The vectorbt prefilter file is a different rule. Do not read it as this engine.")
    _print_engine_checks(bars, corrected)


def _print_engine_checks(bars, corrected) -> None:
    """Diagnostics added with the seven checks. None of these is a new baseline."""
    print("Checks below are diagnostics. The locked baseline remains +0.03% on 56 trades.")
    stamp = bars.iloc[0]
    print(
        "Bar snapshot "
        f"sha256={stamp['snapshot_sha256']} "
        f"source={stamp['snapshot_source']} "
        f"timestamp={stamp['snapshot_timestamp']}"
    )
    spike = bars.index[(bars["date"] == "2026-11-10") & (bars["time"].isin(["12:59", "13:00", "13:01"]))]
    positions = sorted(set(grid_positions(bars, stride=30)).union(int(i) for i in spike))
    look = lookahead_report(bars, positions)
    assert_no_lookahead(look)
    cutoffs = int(look["spike_cutoff"].sum())
    print(
        f"Truncation check on {len(look)} cuts: residuals are inside the predeclared "
        f"range (exact 0, except {cutoffs} isolated-spike cutoff cut(s) where the next "
        "close is missing). This is not a new baseline."
    )
    print("Startup window, with the ATR(14) and volume SMA(20) guard versus without it:")
    print(startup_comparison(bars).to_string(index=False))
    perf = describe_performance(bars, corrected)
    print(
        "Performance is not a single total. "
        f"Buy-and-hold {_pct(perf['buy_and_hold'])}. "
        f"Sum of session open-to-close {_pct(perf['sum_of_session_returns'])}. "
        f"Sum of trade nets {_pct(perf['trade_net_sum'])}. "
        f"{perf['difference_note']}"
    )
    print(perf["by_regime"].to_string(index=False))
    print(perf["by_side"].to_string(index=False))
    overall = perf["overall"]
    print(
        f"Trade-level dispersion: n={overall['trades']} "
        f"expectancy={_pct(overall['expectancy'])} "
        f"std={_pct(overall['std'])} se={_pct(overall['se'])}. "
        "That is the spread of this sample's trades, not a forecast."
    )
    print(
        f"NYSE calendar is exchange_calendars {PINNED_EXCHANGE_CALENDARS}. "
        f"2026-11-26 session={is_session('2026-11-26')}. "
        f"2026-11-27 close={session_close_hhmm('2026-11-27')} "
        f"signal_end={signal_end_for_day('2026-11-27')}. "
        f"2026-12-24 close={session_close_hhmm('2026-12-24')} "
        f"signal_end={signal_end_for_day('2026-12-24')}."
    )
    print("Slippage and spread stress. Every row is a stress diagnostic, not a baseline:")
    print(stress_table(corrected).to_string(index=False))
    off = CircuitBreaker()
    print(
        "Circuit breakers default off "
        f"(daily_loss_enabled={off.daily_loss_enabled}, daily_loss_limit={off.daily_loss_limit}, "
        f"consecutive_stop_enabled={off.consecutive_stop_enabled}, "
        f"consecutive_stop_limit={off.consecutive_stop_limit}). "
        "No precommitted threshold exists, so none is filled in from this sample."
    )


if __name__ == "__main__":
    main()
