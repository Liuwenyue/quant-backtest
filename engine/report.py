"""Print the frozen comparison. Numbers are sample outcomes, not a forecast."""

from __future__ import annotations

from engine.backtest import run
from engine.constants import COST_GRID, ORIGINAL_BLACKOUT, SESSION_BLACKOUT
from engine.costs import commission_grid
from engine.data import TRADES_BLACKOUT, TRADES_NO_BLACKOUT, load_bars, load_trades, trade_summary
from engine.evaluate import by_regime, chronological_split


def _pct(x: float) -> str:
    return f"{100.0 * x:.4f}%"


def main() -> None:
    bars = load_bars()
    official = trade_summary(load_trades(TRADES_NO_BLACKOUT))
    official_bo = trade_summary(load_trades(TRADES_BLACKOUT))
    corrected = run(bars)
    gross = corrected["gross_stop"].tolist()
    grid = commission_grid(gross, COST_GRID)
    print("Educational sample only. Not a trading signal and not a forecast.")
    print(
        f"Bundled v3 close-stop, no blackout: {official['trades']} trades, "
        f"sum of stored net_pct {official['total_net_pct']:.3f}"
    )
    print(
        f"Bundled v3 close-stop, handover blackout: {official_bo['trades']} trades, "
        f"sum of stored net_pct {official_bo['total_net_pct']:.3f}"
    )
    print(
        "Those two sums are the locked baseline. They use a same-day volume cap "
        "and close-based stops. They are not comparable to the corrected rows below."
    )
    print(
        f"Corrected engine, no blackout, fill at stop, 0.03% per side: "
        f"{len(corrected)} trades, sum of net returns {_pct(corrected['net_stop'].sum())}"
    )
    print(
        f"Same trades, fill at close: {_pct(corrected['net_close'].sum())}. "
        "A close can be past the stop when the bar gaps or trades through it."
    )
    print("Commission sensitivity (one way, same gross stop-fills, not a search):")
    for rate, total in grid.items():
        print(f"  {100 * rate:.2f}% per side -> {_pct(total)}")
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


if __name__ == "__main__":
    main()
