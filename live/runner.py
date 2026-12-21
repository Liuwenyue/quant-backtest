"""Orchestrate gated live order submission, position limits, kill-switch, and reconciliation."""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

from engine.breaker import DayState, blocks_entry
from live.broker import AlpacaLiveClient
from live.exposure import (
    OrderBook,
    cancel_report,
    number,
    price_bound,
    projected,
    serialized,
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
from paper.broker import _validate_order_id
from paper.reconcile import redact_secrets
from paper.signals import ROLE_NOT_OFFICIAL, PaperSignal, locked_rules_dict


def _signed_position_shares(positions: list[dict], symbol: str) -> float:
    target = symbol.strip().upper()
    total = 0.0
    for pos in positions:
        if str(pos.get("symbol", "")).strip().upper() != target:
            continue
        raw_qty = pos.get("qty")
        if isinstance(raw_qty, bool):
            raise LiveGateError("Invalid position qty")
        try:
            qty = float(raw_qty)
        except (TypeError, ValueError) as exc:
            raise LiveGateError(f"broker returned non-numeric position qty for {target}: {raw_qty!r}") from exc
        if not math.isfinite(qty):
            raise LiveGateError(f"broker returned non-finite position qty for {target}")
        side = str(pos.get("side", "")).strip().lower()
        if side == "short":
            total -= abs(qty)
        elif side == "long":
            total += abs(qty)
        else:
            total += qty
    return total


class LiveSession:
    """Connect causal ``engine.backtest`` signals to ``AlpacaLiveClient`` with fail-closed gates."""

    def __init__(
        self,
        client: AlpacaLiveClient,
        *,
        position_limits: PositionLimits | None = None,
        breaker_record: PrecommittedBreakerRecord | None = None,
        market_buffer: float = 0.01,
        log_dir: str | Path = DEFAULT_LIVE_LOG_DIR,
    ) -> None:
        if not isinstance(client, AlpacaLiveClient):
            raise LiveGateError("LiveSession requires an AlpacaLiveClient instance")
        self.client = client
        self.market_buffer = number(market_buffer, 'market buffer')
        if self.market_buffer < 0:
            raise LiveGateError('Market buffer cannot be negative')
        self.book = OrderBook(Path(log_dir), client)
        self.position_limits = (
            validate_position_limits(position_limits) if position_limits is not None else None
        )
        self.breaker = resolve_live_breaker(breaker_record)
        self.breaker_record = breaker_record
        self.audit = LiveAuditStore(log_dir=log_dir, secrets=client.secret_values())
        self.kill_switch = KillSwitch(
            Path(log_dir) / "kill_switch.json",
            secrets=client.secret_values(),
        )
        self._day_states = DayStateStore(
            Path(log_dir) / "day_states.json",
            secrets=client.secret_values(),
        )

    def _validate_signal(self, signal: PaperSignal) -> dict[str, object]:
        if not isinstance(signal, PaperSignal):
            raise LiveGateError("live orders require a causal PaperSignal from engine.backtest")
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
            raise ValueError(f"live orders require single-tape feed='iex'; got {signal.feed!r}")
        if not signal.engine_function.startswith("engine.backtest"):
            raise ValueError("live orders only accept signals from engine.backtest")
        if signal.role != ROLE_NOT_OFFICIAL:
            raise ValueError("live orders must remain labeled 'not official'")
        if dict(signal.rules) != locked_rules_dict():
            raise ValueError("live orders require locked engine rule constants")
        return validate_signal_bar(signal)

    @serialized
    def record_realized_exit(self, date: str, reason: str, net: float) -> DayState:
        """Update per-session realized stop/net state for any precommitted automatic breaker."""
        day = str(date).strip()
        if not day:
            raise ValueError("date must be non-empty")
        if isinstance(net, bool) or not isinstance(net, (int, float)) or not math.isfinite(float(net)):
            raise ValueError("net must be a finite number")
        state = self._day_states.record_exit(day, str(reason), float(net))
        self.audit.log_event(
            "live_exit_recorded",
            {
                "date": day,
                "reason": str(reason),
                "net": float(net),
                "realized_net": state.realized_net,
                "consecutive_stops": state.consecutive_stops,
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return state

    @serialized
    def submit_signal(
        self,
        signal: PaperSignal,
        *,
        qty: float,
        confirmation: LiveConfirmation | Mapping[str, object] | None,
        order_type: str = "market",
        time_in_force: str = "day",
        limit_price: float | None = None,
        client_order_id: str | None = None,
    ) -> dict:
        signal_bar = self._validate_signal(signal)
        verified = verify_live_confirmation(
            confirmation,
            symbol=signal.symbol,
            side=signal.order_side,
            qty=qty,
        )
        state = self.kill_switch.state
        if state.halted:
            self.audit.log_event(
                "live_order_blocked_halt",
                {
                    "symbol": signal.symbol,
                    "side": signal.side,
                    "qty": verified.qty,
                    "confirmed_at": verified.confirmed_at,
                    "halt_reason": state.reason,
                    "halted_by": state.operator,
                    "role": ROLE_NOT_OFFICIAL,
                },
            )
            raise LiveGateError(
                f"manual kill-switch latch is active ({state.reason}); clear the halt before submitting new entries"
            )
        day_state = self._day_states.get(signal.date)
        if blocks_entry(self.breaker, day_state):
            self.audit.log_event(
                "live_order_blocked_breaker",
                {
                    "symbol": signal.symbol,
                    "date": signal.date,
                    "realized_net": day_state.realized_net,
                    "consecutive_stops": day_state.consecutive_stops,
                    "role": ROLE_NOT_OFFICIAL,
                },
            )
            raise LiveGateError(
                f"precommitted automatic circuit breaker halted new entries for {signal.date}"
            )
        limits = validate_position_limits(self.position_limits)
        if order_type not in ("market", "limit"):
            raise ValueError("order_type must be 'market' or 'limit'")
        if time_in_force not in ("day", "ioc", "gtc"):
            raise ValueError("time_in_force must be 'day', 'ioc', or 'gtc'")
        if order_type == "limit":
            if (
                limit_price is None
                or isinstance(limit_price, bool)
                or not isinstance(limit_price, (int, float))
                or not math.isfinite(float(limit_price))
                or float(limit_price) <= 0
            ):
                raise ValueError("limit_price must be positive for limit orders")
        elif limit_price is not None:
            raise ValueError("limit_price is only valid for limit orders")
        client_order_id = (uuid4().hex if client_order_id is None else
                           _validate_order_id(client_order_id, field='client_order_id'))
        ref_price = price_bound(signal, signal_bar['close'], limit_price, self.market_buffer)
        check_position_limits(
            limits,
            order_qty=verified.qty,
            side=signal.order_side,
            reference_price=ref_price,
            existing_signed_shares=0.0,
        )
        orders = self.book.snapshot()
        # Fills can move from orders into positions while the first request is in flight.
        existing_shares = _signed_position_shares(self.client.list_positions(), signal.symbol)
        exposure = projected(limits, signal.symbol, signal.order_side, verified.qty,
                             ref_price, existing_shares, orders)
        if self.kill_switch.is_halted:
            raise LiveGateError('Manual kill-switch active')
        self.book.reserve(client_order_id, signal.symbol, signal.order_side, verified.qty, ref_price)
        order = self.client.submit_order(
            symbol=signal.symbol,
            side=signal.order_side,
            qty=verified.qty,
            confirmation=verified,
            order_type=order_type,
            time_in_force=time_in_force,
            limit_price=limit_price,
            client_order_id=client_order_id,
        )
        self.book.acknowledge(client_order_id, order)
        order_id = str(order.get("id", ""))
        self.audit.record_signal_bar(
            order_id=order_id,
            symbol=signal.symbol,
            signal_timestamp=signal.signal_timestamp,
            confirmed_at=verified.confirmed_at,
            signal_bar=signal_bar,
        )
        self.audit.log_event(
            "live_order_submitted",
            {
                "order_id": order_id,
                "client_order_id": client_order_id,
                "symbol": signal.symbol,
                "side": signal.side,
                "order_side": signal.order_side,
                "qty": verified.qty,
                "status": str(order.get("status", "unknown")),
                "live": True,
                "typed_symbol": verified.typed_symbol,
                "confirmed_at": verified.confirmed_at,
                "operator": verified.operator,
                "limits_record_id": limits.record_id,
                "exposure": exposure,
                "signal_timestamp": signal.signal_timestamp,
                "intended_entry": signal.intended_entry,
                "feed": signal.feed,
                "dataset_sha256": signal.dataset_sha256,
                "signal_bar": signal_bar,
                "engine_function": signal.engine_function,
                "rules": dict(signal.rules),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return order

    def reconcile_order(
        self,
        signal: PaperSignal,
        order_id: str,
        *,
        confirmation: LiveConfirmation | Mapping[str, object] | None,
    ) -> LiveReconciliationRow:
        self._validate_signal(signal)
        parsed = parse_live_confirmation(confirmation)
        verified = verify_live_confirmation(
            parsed,
            symbol=signal.symbol,
            side=signal.order_side,
            qty=parsed.qty,
        )
        order = self.client.get_order(order_id)
        row = build_live_reconciliation_row(signal, order, verified)
        self.audit.record_reconciliation(row)
        self.audit.log_event(
            "live_order_reconciled",
            {
                "live": True,
                "confirmed_at": row.confirmed_at,
                "typed_symbol": row.typed_symbol,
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
                "signal_bar": dict(row.signal_bar),
                "engine_function": row.engine_function,
                "rules": dict(row.rules),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return row

    @serialized
    def manual_halt(self, *, operator: str, reason: str) -> dict[str, object]:
        """Cancel all open orders and latch the kill-switch until explicitly cleared."""
        state = self.kill_switch.engage(operator=operator, reason=reason)
        try:
            report = cancel_report(self.client)
        except Exception as exc:
            self.audit.log_event(
                "live_manual_halt_cancel_failed",
                {
                    "operator": state.operator,
                    "reason": state.reason,
                    "updated_at": state.updated_at,
                    "error": redact_secrets(str(exc), self.client.secret_values()),
                    "role": ROLE_NOT_OFFICIAL,
                },
            )
            raise
        record = {
            "halted": state.halted,
            "operator": state.operator,
            "reason": state.reason,
            "updated_at": state.updated_at,
            **report,
        }
        self.audit.log_event(
            "live_manual_halt" if report["complete"] else "live_manual_halt_cancel_failed",
            {
                "operator": state.operator,
                "reason": state.reason,
                "updated_at": state.updated_at,
                **report,
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        if not report['complete']:
            raise LiveGateError(f"Halt latched. Cancellation incomplete: {report['canceled_count']} canceled, "
                                f"{len(report['failed_orders'])} failed, still open: {report['remaining_ids']}")
        return record

    @serialized
    def clear_halt(self, *, operator: str, reason: str) -> KillSwitchState:
        """Explicitly clear the manual kill-switch latch and log the operator action."""
        state = self.kill_switch.clear(operator=operator, reason=reason)
        self.audit.log_event(
            "live_halt_cleared",
            {
                "operator": state.operator,
                "reason": state.reason,
                "updated_at": state.updated_at,
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return state

    def list_positions(self) -> list[dict]:
        positions = self.client.list_positions()
        self.audit.log_event(
            "live_positions_listed",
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
            "live_orders_listed",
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
            "live_order_canceled",
            {
                "order_id": str(result.get("id", order_id)),
                "status": str(result.get("status", "canceled")),
                "role": ROLE_NOT_OFFICIAL,
            },
        )
        return result

    @serialized
    def cancel_all_orders(self) -> list[dict]:
        report = cancel_report(self.client)
        self.audit.log_event('live_all_orders_canceled' if report['complete'] else
                             'live_order_cancel_incomplete', report)
        if not report['complete']:
            raise LiveGateError('Cancellation incomplete. Inspect remaining orders.')
        return report['canceled_orders']
