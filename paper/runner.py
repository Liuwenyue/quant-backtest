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

    def _validate_signal(self, signal: PaperSignal) -> None:
        if not isinstance(signal, PaperSignal):
            raise ValueError("paper orders require a causal PaperSignal from engine.backtest")
        if not str(signal.symbol).strip():
            raise ValueError("signal symbol must be non-empty")
        if not str(signal.dataset_sha256).strip():
            raise ValueError("signal dataset_sha256 must be non-empty")
        if not str(signal.signal_timestamp).strip():
            raise ValueError("signal_timestamp must be non-empty")
        expected_order_side = "buy" if signal.side == "long" else "sell" if signal.side == "short" else ""
        if not expected_order_side or signal.order_side != expected_order_side:
            raise ValueError(f"inconsistent signal side {signal.side!r} and order_side {signal.order_side!r}")
        if signal.feed != "iex":
            raise ValueError(f"paper orders require feed='iex'; got {signal.feed!r}")
        if not signal.engine_function.startswith("engine.backtest"):
            raise ValueError("paper orders only accept signals from engine.backtest")
        if signal.role != ROLE_NOT_OFFICIAL:
            raise ValueError("paper orders must remain labeled 'not official'")
        if dict(signal.rules) != locked_rules_dict():
            raise ValueError("paper orders require locked engine rule constants")

    def submit_signal(
        self,
        signal: PaperSignal,
        *,
        qty: int | float,
        order_type: str = "market",
        time_in_force: str = "day",
        limit_price: float | None = None,
        client_order_id: str | None = None,
    ) -> dict:
        self._validate_signal(signal)
        order = self.client.submit_order(
            symbol=signal.symbol,
            side=signal.order_side,
            qty=qty,
            order_type=order_type,
            time_in_force=time_in_force,
            limit_price=limit_price,
            client_order_id=client_order_id,
        )
        self.audit.log_event(
            "paper_order_submitted",
            {
                "order_id": str(order.get("id", "")),
                "client_order_id": client_order_id,
                "symbol": signal.symbol,
                "side": signal.side,
                "order_side": signal.order_side,
                "qty": qty,
                "status": str(order.get("status", "unknown")),
                "signal_timestamp": signal.signal_timestamp,
                "intended_entry": signal.intended_entry,
                "feed": signal.feed,
                "dataset_sha256": signal.dataset_sha256,
                "signal_bar": dict(signal.signal_bar) if signal.signal_bar is not None else None,
                "engine_function": signal.engine_function,
                "rules": dict(signal.rules),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return order

    def reconcile_order(self, signal: PaperSignal, order_id: str) -> ReconciliationRow:
        self._validate_signal(signal)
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

    def list_orders(self, *, status: str = "open", limit: int = 100) -> list[dict]:
        orders = self.client.list_orders(status=status, limit=limit)
        self.audit.log_event(
            "paper_orders_listed",
            {
                "status_filter": status,
                "order_count": len(orders),
                "order_ids": [str(order.get("id", "")) for order in orders],
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return orders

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

    def cancel_all_orders(self) -> list[dict]:
        results = self.client.cancel_all_orders()
        self.audit.log_event(
            "paper_all_orders_canceled",
            {
                "canceled_count": len(results),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return results
