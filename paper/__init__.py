"""Alpaca Paper trading adapter over the causal engine path.

Educational paper-trading integration only. Signals come strictly from
``engine.backtest`` with locked parameters and are always labeled
``not official``. Live trading hosts are rejected in this package, and API
keys are read exclusively from environment variables.
"""

from paper.broker import (
    KEY_ENV_VAR,
    PAPER_DATA_URL,
    PAPER_TRADING_URL,
    SECRET_ENV_VAR,
    AlpacaPaperClient,
    LiveHostRejectedError,
    MissingCredentialsError,
    load_env_credentials,
    validate_data_url,
    validate_trading_url,
)
from paper.reconcile import PaperAuditStore, ReconciliationRow, build_reconciliation_row, redact_secrets
from paper.runner import PaperSession
from paper.signals import (
    LOCKED_PAPER_RULES,
    PaperSignal,
    causal_signals_from_bars,
    latest_bar_signal,
    locked_rules_dict,
    validate_paper_bars,
)

__all__ = [
    "AlpacaPaperClient",
    "KEY_ENV_VAR",
    "LOCKED_PAPER_RULES",
    "LiveHostRejectedError",
    "MissingCredentialsError",
    "PAPER_DATA_URL",
    "PAPER_TRADING_URL",
    "PaperAuditStore",
    "PaperSession",
    "PaperSignal",
    "ReconciliationRow",
    "SECRET_ENV_VAR",
    "build_reconciliation_row",
    "causal_signals_from_bars",
    "latest_bar_signal",
    "load_env_credentials",
    "locked_rules_dict",
    "redact_secrets",
    "validate_data_url",
    "validate_paper_bars",
    "validate_trading_url",
]
