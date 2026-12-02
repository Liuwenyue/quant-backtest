"""Optional rule parameters. Defaults are the locked constants.

The workbench can pass a stop, a take-profit (``target``), a hold, a
threshold floor, a volume-cap multiple, and a cap mode. Omitting them, or
passing the locked values, keeps the current book. Nothing here searches
the bundled sample for a better number.

``threshold`` is the floor in ``max(threshold, 1.5 × ATR%)``. It does not
replace the ATR term. ``cap_multiple`` is the volume cap (locked at 5), not
the 1.2 signal filter. ``cap_mode`` is either ``same_session`` (the official
full-session median, which uses later bars) or ``expanding`` (the causal
median through the current bar).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from engine.constants import CAP_MULTIPLE, HOLD_BARS, STOP, TARGET, THRESH_FLOOR

CAP_SAME_SESSION = "same_session"
CAP_EXPANDING = "expanding"
CAP_MODES = (CAP_SAME_SESSION, CAP_EXPANDING)


@dataclass(frozen=True)
class RuleParams:
    """One set of optional overrides. Unset fields keep the locked constants.

    ``cap_mode`` left as None means the engine's own default: the corrected
    engine stays on the causal expanding cap, and the legacy replay keeps
    the volume column already on the frame.
    """

    stop: float = STOP
    target: float = TARGET
    hold: int = HOLD_BARS
    threshold: float = THRESH_FLOOR
    cap_multiple: float = CAP_MULTIPLE
    cap_mode: str | None = None


def resolve_rules(
    rules: RuleParams | None = None,
    *,
    stop: float | None = None,
    target: float | None = None,
    hold: int | None = None,
    threshold: float | None = None,
    cap_multiple: float | None = None,
    cap_mode: str | None = None,
    default_cap_mode: str | None = None,
) -> RuleParams:
    """Merge ``rules`` with explicit keywords. Keywords win. Then validate.

    A None keyword means the caller did not pass it. ``default_cap_mode``
    fills a cap mode that is still unset. The legacy replay passes None so
    an omitted cap mode keeps using the frame's stored volume.
    """
    base = rules if rules is not None else RuleParams()
    chosen_mode = base.cap_mode if cap_mode is None else cap_mode
    if chosen_mode is None:
        chosen_mode = default_cap_mode
    chosen = RuleParams(
        stop=base.stop if stop is None else stop,
        target=base.target if target is None else target,
        hold=base.hold if hold is None else hold,
        threshold=base.threshold if threshold is None else threshold,
        cap_multiple=base.cap_multiple if cap_multiple is None else cap_multiple,
        cap_mode=chosen_mode,
    )
    _validate(chosen)
    return chosen


def _validate(rules: RuleParams) -> None:
    if rules.cap_mode is not None and rules.cap_mode not in CAP_MODES:
        raise ValueError(
            f"cap_mode must be one of {CAP_MODES}; "
            "same_session is the official full-session median and "
            "expanding is the causal median"
        )
    _positive("stop", rules.stop)
    _positive("target", rules.target)
    _positive("threshold", rules.threshold)
    _positive("cap_multiple", rules.cap_multiple)
    if isinstance(rules.hold, bool) or not isinstance(rules.hold, int) or rules.hold < 1:
        raise ValueError("hold must be a positive integer number of bars")


def _positive(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0:
        raise ValueError(f"{name} must be a positive finite number")
