"""Commission on each side. Borrow is disabled and is not part of net returns."""

from __future__ import annotations

import math

from engine.constants import BORROW_ANNUAL, COST_GRID, COST_PER_SIDE


def validate_commission(rate: float) -> None:
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(float(rate)) or float(rate) < 0:
        raise ValueError("commission must be a finite non-negative fraction")


def net_of_commission(gross: float, cost_per_side: float = COST_PER_SIDE, borrow_annual: float = BORROW_ANNUAL) -> float:
    """Gross return minus one commission on entry and one on exit.

    `borrow_annual` is accepted only so the switch stays visible. It is
    disabled: any value other than 0 raises, and 0 adds nothing.
    """
    validate_commission(cost_per_side)
    if (
        isinstance(borrow_annual, bool)
        or not isinstance(borrow_annual, (int, float))
        or not math.isfinite(float(borrow_annual))
        or float(borrow_annual) != 0.0
    ):
        raise ValueError("borrow cost is disabled; leave borrow_annual at 0")
    return gross - 2.0 * cost_per_side


def commission_grid(gross_returns: list[float], rates: tuple[float, ...] = COST_GRID) -> dict[float, float]:
    """Same gross trades, three one-way commission rates. Trade count does not change."""
    for rate in rates:
        validate_commission(rate)
    return {rate: float(sum(net_of_commission(g, rate) for g in gross_returns)) for rate in rates}


def sensitivity_from_gross_percent(
    gross_pct_sum: float,
    n_trades: int,
    rates: tuple[float, ...] = COST_GRID,
) -> dict[float, float]:
    """Net percent = gross percent − n × 2 × one-way rate × 100.

    This rescales costs on a fixed trade list. It does not change entries.
    """
    if isinstance(gross_pct_sum, bool) or not isinstance(gross_pct_sum, (int, float)) or not math.isfinite(float(gross_pct_sum)):
        raise ValueError("gross_pct_sum must be a finite number")
    if isinstance(n_trades, bool) or not isinstance(n_trades, int) or n_trades < 0:
        raise ValueError("n_trades must be a non-negative integer")
    for rate in rates:
        validate_commission(rate)
    return {rate: gross_pct_sum - n_trades * 2.0 * rate * 100.0 for rate in rates}
