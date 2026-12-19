"""Gated live-trading and risk-operations package over causal engine signals.

Separate from ``paper/``. Every live order requires explicit live confirmation
bound to symbol, side, quantity, and timestamp; a precommitted position-limit
record; an unlatched kill-switch; and single-tape IEX bars from
``engine.backtest`` with locked parameters. API keys are read only from
environment variables and are never written to logs.
"""

from live.broker import (
    LIVE_DATA_URL,
    LIVE_TRADING_URL,
    AlpacaLiveClient,
    LiveTradingHostError,
    validate_live_trading_url,
)
from live.reconcile import (
    DEFAULT_LIVE_LOG_DIR,
    LiveAuditStore,
    LiveReconciliationRow,
    build_live_reconciliation_row,
    validate_signal_bar,
)
from live.risk import (
    DayStateStore,
    KillSwitch,
    KillSwitchState,
    LiveConfirmation,
    LiveGateError,
    PositionLimits,
    PrecommittedBreakerRecord,
    check_position_limits,
    parse_live_confirmation,
    resolve_live_breaker,
    validate_position_limits,
    verify_live_confirmation,
)
from live.runner import LiveSession

__all__ = [
    "AlpacaLiveClient",
    "DEFAULT_LIVE_LOG_DIR",
    "DayStateStore",
    "KillSwitch",
    "KillSwitchState",
    "LIVE_DATA_URL",
    "LIVE_TRADING_URL",
    "LiveAuditStore",
    "LiveConfirmation",
    "LiveGateError",
    "LiveReconciliationRow",
    "LiveSession",
    "LiveTradingHostError",
    "PositionLimits",
    "PrecommittedBreakerRecord",
    "build_live_reconciliation_row",
    "check_position_limits",
    "parse_live_confirmation",
    "resolve_live_breaker",
    "validate_live_trading_url",
    "validate_position_limits",
    "validate_signal_bar",
    "verify_live_confirmation",
]
