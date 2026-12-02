"""Slippage and spread stress on a fixed trade list.

The tiers are the predeclared constants in engine.constants. They are applied
after entries are chosen, so the trade list does not change. Every row is a
stress diagnostic. None of them is a baseline, and the table is not sorted to
promote one tier.
"""

from __future__ import annotations

import pandas as pd

from engine.constants import COST_GRID, STRESS_SPREADS, STRESS_TICKS, TICK_SIZE
from engine.costs import net_of_commission

ROLE = "stress diagnostic, not a baseline"


def adverse_dollars(kind: str, amount: float) -> float:
    """Dollars applied against the position on the entry and again on the exit."""
    if kind == "tick":
        return float(amount) * TICK_SIZE
    if kind == "spread":
        return float(amount) / 2.0
    raise ValueError(f"unknown stress kind {kind!r}")


def adverse_gross(entry: float, exit_px: float, side: int, adverse: float) -> float:
    """Simple return after an adverse price move on both fills.

    ``side`` is +1 for a long and -1 for a short. ``adverse`` is dollars.
    Zero adverse leaves the unstressed return unchanged.
    """
    entry_adj = entry + side * adverse
    exit_adj = exit_px - side * adverse
    if entry_adj <= 0 or exit_adj <= 0:
        raise ValueError("stress moved a fill through zero")
    return side * (exit_adj / entry_adj - 1.0)


def _tiers() -> list[tuple[str, str, float]]:
    rows: list[tuple[str, str, float]] = []
    for ticks in STRESS_TICKS:
        label = "0 ticks" if ticks == 0 else f"{ticks} tick adverse" if ticks == 1 else f"{ticks} ticks adverse"
        rows.append((label, "tick", adverse_dollars("tick", ticks)))
    for spread in STRESS_SPREADS:
        rows.append((f"spread ${spread:.2f}", "spread", adverse_dollars("spread", spread)))
    return rows


def stress_table(trades: pd.DataFrame, rates: tuple[float, ...] = COST_GRID) -> pd.DataFrame:
    """Stop-fill and close-fill nets at every predeclared tier and commission."""
    records: list[dict] = []
    fills = (("stop", "exit_stop"), ("close", "exit_close"))
    empty = trades.empty
    for fill_name, exit_col in fills:
        for label, kind, adverse in _tiers():
            grosses: list[float] = []
            if not empty:
                for row in trades.itertuples(index=False):
                    side = 1 if row.side == "long" else -1
                    grosses.append(adverse_gross(float(row.entry), float(getattr(row, exit_col)), side, adverse))
            for rate in rates:
                total = float(sum(net_of_commission(gross, rate) for gross in grosses))
                records.append(
                    {
                        "fill": fill_name,
                        "tier": label,
                        "kind": kind,
                        "adverse_per_fill": adverse,
                        "commission_per_side": rate,
                        "trades": int(len(grosses)),
                        "sum_net": total,
                        "role": ROLE,
                    }
                )
    return pd.DataFrame(records)
