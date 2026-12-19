"""Orchestrate causal signal submission, positions, cancels, and reconciliation."""

from __future__ import annotations

from pathlib import Path

from paper.broker import AlpacaPaperClient
from paper.reconcile import DEFAULT_LOG_DIR, PaperAuditStore, ReconciliationRow, build_reconciliation_row
from paper.signals import ROLE_NOT_OFFICIAL, PaperSignal, locked_rules_dict


class PaperSession:
    """Connect ``engine.backtest`` signals to ``AlpacaPaperClient`` with local audit logs."""

    def __init__(
        self,
        client: AlpacaPaperClient,
        *,
        log_dir: str | Path = DEFAULT_LOG_DIR,
    ) -> None:
        self.client = client
        self.audit = PaperAuditStore(log_dir=log_dir, secrets=client.secret_values())

    def submit_signal(
        self,
        signal: PaperSignal,
        *,
        qty: int | float,
        order_type: str = "market",
        time_in_force: str = "day",
        limit_price: float | None = None,
    ) -> dict:
        if signal.feed != "iex":
            raise ValueError(f"paper orders require feed='iex'; got {signal.feed!r}")
        if not signal.engine_function.startswith("engine.backtest"):
            raise ValueError("paper orders only accept signals from engine.backtest")
        if signal.role != ROLE_NOT_OFFICIAL:
            raise ValueError("paper orders must remain labeled 'not official'")
        if dict(signal.rules) != locked_rules_dict():
            raise ValueError("paper orders require locked engine rule constants")
        order = self.client.submit_order(
            symbol=signal.symbol,
            side=signal.order_side,
            qty=qty,
            order_type=order_type,
            time_in_force=time_in_force,
            limit_price=limit_price,
        )
        self.audit.log_event(
            "paper_order_submitted",
            {
                "order_id": str(order.get("id", "")),
                "symbol": signal.symbol,
                "side": signal.side,
                "order_side": signal.order_side,
                "qty": qty,
                "status": str(order.get("status", "unknown")),
                "signal_timestamp": signal.signal_timestamp,
                "intended_entry": signal.intended_entry,
                "feed": signal.feed,
                "dataset_sha256": signal.dataset_sha256,
                "engine_function": signal.engine_function,
                "rules": dict(signal.rules),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return order

    def reconcile_order(self, signal: PaperSignal, order_id: str) -> ReconciliationRow:
        order = self.client.get_order(order_id)
        row = build_reconciliation_row(signal, order)
        self.audit.record_reconciliation(row)
        self.audit.log_event(
            "paper_order_reconciled",
            {
                "order_id": row.order_id,
                "symbol": row.symbol,
                "side": row.side,
                "status": row.status,
                "intended_entry": row.intended_entry,
                "actual_fill_price": row.actual_fill_price,
                "actual_qty": row.actual_qty,
                "price_diff": row.price_diff,
                "feed": row.feed,
                "dataset_sha256": row.dataset_sha256,
                "engine_function": row.engine_function,
                "rules": dict(row.rules),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return row

    def list_positions(self) -> list[dict]:
        positions = self.client.list_positions()
        self.audit.log_event(
            "paper_positions_listed",
            {
                "position_count": len(positions),
                "symbols": sorted(str(pos.get("symbol", "")) for pos in positions),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return positions

    def cancel_order(self, order_id: str) -> dict:
        result = self.client.cancel_order(order_id)
        self.audit.log_event(
            "paper_order_canceled",
            {
                "order_id": str(result.get("id", order_id)),
                "status": str(result.get("status", "canceled")),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return result
