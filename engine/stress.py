"""Slippage and spread stress on a fixed trade list.

The tiers are the predeclared constants in engine.constants. They are applied
after entries are chosen, so the trade list does not change. Every row is a
stress diagnostic. None of them is a baseline, and the table is not sorted to
promote one tier.
"""

from __future__ import annotations

import math

import pandas as pd

from engine.constants import COST_GRID, STRESS_SPREADS, STRESS_TICKS, TICK_SIZE
from engine.costs import net_of_commission, validate_commission

ROLE = "stress diagnostic, not a baseline"


def _non_negative_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return float(value)


def adverse_dollars(kind: str, amount: float) -> float:
    """Dollars applied against the position on the entry and again on the exit."""
    clean = _non_negative_finite("amount", amount)
    if kind == "tick":
        return clean * TICK_SIZE
    if kind == "spread":
        return clean / 2.0
    raise ValueError(f"unknown stress kind {kind!r}")


def adverse_gross(entry: float, exit_px: float, side: int, adverse: float) -> float:
    """Simple return after an adverse price move on both fills.

    ``side`` is +1 for a long and -1 for a short. ``adverse`` is dollars.
    Zero adverse leaves the unstressed return unchanged.
    """
    if isinstance(side, bool) or side not in (-1, 1):
        raise ValueError("side must be +1 (long) or -1 (short)")
    if isinstance(entry, bool) or not isinstance(entry, (int, float)) or not math.isfinite(float(entry)) or float(entry) <= 0:
        raise ValueError("entry must be a positive finite price")
    if isinstance(exit_px, bool) or not isinstance(exit_px, (int, float)) or not math.isfinite(float(exit_px)) or float(exit_px) <= 0:
        raise ValueError("exit_px must be a positive finite price")
    move = _non_negative_finite("adverse", adverse)
    entry_adj = float(entry) + side * move
    exit_adj = float(exit_px) - side * move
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
    for rate in rates:
        validate_commission(rate)
    records: list[dict] = []
    fills = (("stop", "exit_stop"), ("close", "exit_close"))
    empty = trades.empty
    tiers = _tiers()
    if not empty:
        entries = [float(val) for val in trades["entry"].to_numpy(dtype=float)]
        sides = [1 if val == "long" else -1 for val in trades["side"].tolist()]
    else:
        entries = []
        sides = []
    for fill_name, exit_col in fills:
        exits = [] if empty else [float(val) for val in trades[exit_col].to_numpy(dtype=float)]
        for label, kind, adverse in tiers:
            grosses: list[float] = []
            if not empty:
                for entry, exit_px, side in zip(entries, exits, sides):
                    grosses.append(adverse_gross(entry, exit_px, side, adverse))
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
