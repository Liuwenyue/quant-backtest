"""Rolling five-minute decisions for V9. Only completed bars enter updates."""

from __future__ import annotations

from dataclasses import dataclass

from engine.constants import COST_PER_SIDE
from engine.fangfangtu_context import regime
from engine.fangfangtu_patterns import CENT, SCALE
from engine.fangfangtu_timing import good_signal

STAGES = {"V9.1": 1, "V9.2": 2, "V9.3": 3, "V9.4": 4, "V9.5": 5, "V9_cross": 5}
DYNAMIC = ("V7", "V8", "V8_cost", *STAGES)
FILTERED = {"V8_cost", "V9.5", "V9_cross"}


def cost_screen(info, plan, side):
    """Proxy for a successful trade at order submission, including both legs."""
    entry = side * round(info["entry_stop"] * SCALE)
    risk = entry - side * round(info["initial_stop"] * SCALE)
    target = (
        plan.full
        if plan.full is not None
        else side * round(info["target"] * SCALE) // CENT * CENT
    )
    first = plan.half if plan.half is not None else target
    # Compare twice the expected distance with twice the downside in integer units.
    fee = round(2 * COST_PER_SIDE * SCALE)
    cost = fee * abs(entry) + 2 * CENT * SCALE
    gain = (first + target - 2 * entry) * SCALE - 2 * cost
    loss = 2 * (risk * SCALE + cost)
    return {"net_room_r": gain / loss, "cost_ok": gain >= loss}


@dataclass
class Rolling:
    stage: int
    touched: int | None = None
    confirmed: int | None = None
    checks: int = 0
    strong_checks: int = 0
    last_regime: str = "initial"
    trail: bool = False
    regimes: dict | None = None

    def update(self, window, side, entry, level, i, initial):
        """Call before block i with exactly the preceding twelve closed bars."""
        if self.regimes is None:
            kind, direction = regime(window)
        else:
            if i not in self.regimes:
                self.regimes[i] = regime(window)
            kind, direction = self.regimes[i]
        self.checks += 1
        self.last_regime = f"{kind}/{direction * side}"
        trend = kind in ("tight", "breakout")
        self.trail = trend and direction == side
        self.strong_checks += int(self.trail)
        if trend and direction == -side:
            return "opposite_trend"
        a, b = (x.oriented(side) for x in window[-2:])
        if self.touched is not None and self.confirmed is None:
            if b.c <= level:
                return "failed_level"
            if i >= self.touched + 2:
                if not (
                    a.c > level
                    and b.c > a.c
                    and good_signal(a, 1)
                    and good_signal(b, 1)
                ):
                    return "weak_follow"
                self.confirmed = i
        if self.stage >= 4:
            if self.confirmed is not None and b.c <= level:
                return "lost_level"
            if i >= initial + 2 and a.c > entry and b.c < entry and good_signal(b, -1):
                return "failed_entry"
        return None

    def fields(self, times):
        return {
            "reviews": self.checks,
            "strong_reviews": self.strong_checks,
            "last_regime": self.last_regime,
            "touch_bar": times[self.touched * 5] if self.touched is not None else None,
            "confirmed_at": times[self.confirmed * 5]
            if self.confirmed is not None
            else None,
        }
