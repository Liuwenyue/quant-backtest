"""Commission on each side. Borrow is disabled and is not part of net returns."""

from __future__ import annotations

from engine.constants import BORROW_ANNUAL, COST_GRID, COST_PER_SIDE


def net_of_commission(gross: float, cost_per_side: float = COST_PER_SIDE, borrow_annual: float = BORROW_ANNUAL) -> float:
    """Gross return minus one commission on entry and one on exit.

    `borrow_annual` is accepted only so the switch stays visible. It is
    disabled: any value other than 0 raises, and 0 adds nothing.
    """
    if borrow_annual != 0.0:
        raise ValueError("borrow cost is disabled; leave borrow_annual at 0")
    return gross - 2.0 * cost_per_side


def commission_grid(gross_returns: list[float], rates: tuple[float, ...] = COST_GRID) -> dict[float, float]:
    """Same gross trades, three one-way commission rates. Trade count does not change."""
    return {rate: float(sum(net_of_commission(g, rate) for g in gross_returns)) for rate in rates}


def sensitivity_from_gross_percent(
    gross_pct_sum: float,
    n_trades: int,
    rates: tuple[float, ...] = COST_GRID,
) -> dict[float, float]:
    """Net percent = gross percent − n × 2 × one-way rate × 100.

    This rescales costs on a fixed trade list. It does not change entries.
    """
    return {rate: gross_pct_sum - n_trades * 2.0 * rate * 100.0 for rate in rates}
