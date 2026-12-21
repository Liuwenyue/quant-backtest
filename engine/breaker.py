"""Daily-loss and consecutive-stop circuit breakers.

Both switches default to off. No precommitted threshold exists, and none is
read from the bundled sample, so the limits stay unset. Turning a switch on
without its limit raises. Supplying a limit while the switch is off does
nothing: a fitted number cannot turn the breaker on by itself.

When a caller passes a limit and turns the switch on, the rules are:

- Daily loss: after the session's realized stop-fill net is at or below
  ``-daily_loss_limit``, no new entry is opened that session. The limit is a
  positive fraction. The net is the same stop-fill net the engine records,
  including the run's commission.
- Consecutive stops: ``stop`` and ``gap_stop`` exits increment a streak.
  A target or time exit resets it. A new session starts at zero. Once the
  streak reaches ``consecutive_stop_limit``, no new entry is opened for the
  rest of that session.

These rules describe the switch. They do not choose the number.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class DayState:
    realized_net: float = 0.0
    consecutive_stops: int = 0


@dataclass(frozen=True)
class CircuitBreaker:
    daily_loss_enabled: bool = False
    daily_loss_limit: float | None = None
    consecutive_stop_enabled: bool = False
    consecutive_stop_limit: int | None = None


def resolve_breaker(breaker: CircuitBreaker | None) -> CircuitBreaker:
    """Return the breaker, or the default-off breaker when none was passed.

    An enabled switch with an unset limit raises. The limit is not filled in.
    """
    breaker = breaker if breaker is not None else CircuitBreaker()
    if not isinstance(breaker.daily_loss_enabled, bool) or not isinstance(breaker.consecutive_stop_enabled, bool):
        raise ValueError("circuit breaker switches must be booleans")
    if breaker.daily_loss_enabled and breaker.daily_loss_limit is None:
        raise ValueError(
            "daily-loss breaker is on but daily_loss_limit is unset; "
            "no precommitted threshold exists, so the breaker cannot turn on "
            "with a value taken from this sample"
        )
    if breaker.consecutive_stop_enabled and breaker.consecutive_stop_limit is None:
        raise ValueError(
            "consecutive-stop breaker is on but consecutive_stop_limit is unset; "
            "no precommitted threshold exists, so the breaker cannot turn on "
            "with a value taken from this sample"
        )
    if breaker.daily_loss_limit is not None:
        limit = breaker.daily_loss_limit
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not math.isfinite(float(limit)) or float(limit) <= 0:
            raise ValueError("daily_loss_limit must be a positive finite fraction when it is set")
    if breaker.consecutive_stop_limit is not None:
        streak = breaker.consecutive_stop_limit
        if isinstance(streak, bool) or not isinstance(streak, int) or streak < 1:
            raise ValueError("consecutive_stop_limit must be a positive integer when it is set")
    return breaker


def blocks_entry(breaker: CircuitBreaker, state: DayState) -> bool:
    """True when an enabled breaker, with its own limit, halts a new entry."""
    if (
        breaker.daily_loss_enabled
        and breaker.daily_loss_limit is not None
        and state.realized_net <= -breaker.daily_loss_limit
    ):
        return True
    if (
        breaker.consecutive_stop_enabled
        and breaker.consecutive_stop_limit is not None
        and state.consecutive_stops >= breaker.consecutive_stop_limit
    ):
        return True
    return False


def note_exit(state: DayState, reason: str, net: float) -> None:
    """Update session state from the stop-fill path. Does not open a trade."""
    state.realized_net += float(net)
    if reason in ("stop", "gap_stop"):
        state.consecutive_stops += 1
    else:
        state.consecutive_stops = 0
