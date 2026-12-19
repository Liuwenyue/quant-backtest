"""Fail-closed risk gates for live trading: confirmation, limits, and kill-switch.

None of these gates supply or fit numeric thresholds from the bundled 19-day
NVDA sample. Missing position limits fail closed. Automatic circuit breakers
stay off unless independently precommitted with explicit limits.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading

from engine.breaker import CircuitBreaker, resolve_breaker
from paper.reconcile import redact_secrets

_FORBIDDEN_CONFIRMATION_KEYS = frozenset(
    {
        "checked",
        "shell_confirmed",
        "paper_confirmed",
        "desk",
        "orderType",
        "quantity",
        "api_key",
        "secret_key",
        "apca_api_key_id",
        "apca_api_secret_key",
    }
)
_ALLOWED_CONFIRMATION_KEYS = frozenset(
    {"live", "typed_symbol", "symbol", "side", "qty", "confirmed_at", "operator"}
)


class LiveGateError(ValueError):
    """Raised when any live-order confirmation, limit, or halt gate fails."""


def _positive_finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LiveGateError(f"{name} must be a positive finite number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise LiveGateError(f"{name} must be a positive finite number")
    return number


def _validate_iso_timestamp(value: object, *, field: str = "confirmed_at") -> str:
    if not isinstance(value, str) or not value.strip():
        raise LiveGateError(f"{field} must be a non-empty timezone-aware ISO-8601 timestamp")
    text = value.strip()
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise LiveGateError(f"{field} must be a valid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise LiveGateError(f"{field} must include a timezone offset (for example UTC)")
    return text


@dataclass(frozen=True)
class LiveConfirmation:
    """Explicit operator confirmation bound to symbol, side, qty, and timestamp."""

    live: bool
    typed_symbol: str
    symbol: str
    side: str
    qty: float
    confirmed_at: str
    operator: str = ""


def parse_live_confirmation(payload: LiveConfirmation | Mapping[str, object] | None) -> LiveConfirmation:
    """Validate an incoming live confirmation object or request mapping.

    Rejects the workbench shell payload, paper checkboxes, missing live flag,
    missing typed symbol, and any credential-like fields.
    """
    if payload is None:
        raise LiveGateError("live confirmation is required; paper or shell confirmation cannot submit live orders")
    if isinstance(payload, LiveConfirmation):
        conf = payload
    elif isinstance(payload, Mapping):
        lowered = {str(key).strip().lower(): key for key in payload}
        forbidden = sorted(lowered[key] for key in lowered if key in _FORBIDDEN_CONFIRMATION_KEYS)
        if forbidden:
            raise LiveGateError(
                f"rejected non-live or forbidden confirmation fields: {', '.join(str(k) for k in forbidden)}"
            )
        unknown = sorted(str(key) for key in payload if str(key) not in _ALLOWED_CONFIRMATION_KEYS)
        if unknown:
            raise LiveGateError(
                f"rejected unexpected live confirmation fields: {', '.join(unknown)}"
            )
        required = ("live", "typed_symbol", "symbol", "side", "qty", "confirmed_at")
        missing = [field for field in required if field not in payload]
        if missing:
            raise LiveGateError(f"live confirmation missing required fields: {', '.join(missing)}")
        conf = LiveConfirmation(
            live=payload["live"] is True,
            typed_symbol=str(payload["typed_symbol"]),
            symbol=str(payload["symbol"]),
            side=str(payload["side"]),
            qty=_positive_finite("qty", payload["qty"]),
            confirmed_at=str(payload["confirmed_at"]),
            operator=str(payload.get("operator", "") or ""),
        )
        if payload["live"] is not True:
            raise LiveGateError("live confirmation requires explicit live=True flag")
    else:
        raise LiveGateError("confirmation must be a LiveConfirmation or mapping")
    if conf.live is not True:
        raise LiveGateError("live confirmation requires explicit live=True flag")
    typed = str(conf.typed_symbol).strip().upper()
    sym = str(conf.symbol).strip().upper()
    if not typed or not sym:
        raise LiveGateError("typed_symbol and symbol must be non-empty")
    if typed != sym:
        raise LiveGateError(f"typed_symbol {typed!r} does not match confirmation symbol {sym!r}")
    side = str(conf.side).strip().lower()
    if side not in ("buy", "sell"):
        raise LiveGateError("confirmation side must be 'buy' or 'sell'")
    qty = _positive_finite("qty", conf.qty)
    confirmed_at = _validate_iso_timestamp(conf.confirmed_at)
    return LiveConfirmation(
        live=True,
        typed_symbol=typed,
        symbol=sym,
        side=side,
        qty=qty,
        confirmed_at=confirmed_at,
        operator=str(conf.operator).strip(),
    )


def verify_live_confirmation(
    confirmation: LiveConfirmation | Mapping[str, object] | None,
    *,
    symbol: str,
    side: str,
    qty: int | float,
) -> LiveConfirmation:
    """Verify that confirmation is valid and strictly bound to this live order."""
    conf = parse_live_confirmation(confirmation)
    expected_sym = str(symbol).strip().upper()
    if not expected_sym:
        raise LiveGateError("order symbol must be non-empty")
    if conf.typed_symbol != expected_sym or conf.symbol != expected_sym:
        raise LiveGateError(
            f"typed symbol {conf.typed_symbol!r} does not match order symbol {expected_sym!r}"
        )
    expected_side = str(side).strip().lower()
    if expected_side not in ("buy", "sell"):
        raise LiveGateError("order side must be 'buy' or 'sell'")
    if conf.side != expected_side:
        raise LiveGateError(
            f"confirmation side {conf.side!r} does not match order side {expected_side!r}"
        )
    expected_qty = _positive_finite("qty", qty)
    if not math.isclose(conf.qty, expected_qty, rel_tol=0.0, abs_tol=1e-9):
        raise LiveGateError(
            f"confirmation qty {conf.qty} does not match order qty {expected_qty}"
        )
    return conf


@dataclass(frozen=True)
class PositionLimits:
    """Precommitted live position limits. Missing or incomplete records fail closed."""

    max_shares: float
    max_notional: float
    record_id: str
    precommitted_before_session: bool = False
    independent_of_bundled_window: bool = False


def validate_position_limits(limits: PositionLimits | None) -> PositionLimits:
    """Fail closed when position limits are missing or not independently precommitted."""
    if limits is None:
        raise LiveGateError("position limits record is missing; live orders fail closed")
    if not isinstance(limits, PositionLimits):
        raise LiveGateError("position limits must be a PositionLimits record")
    record_id = str(limits.record_id).strip()
    if not record_id:
        raise LiveGateError("position limits require a non-empty record_id")
    if limits.precommitted_before_session is not True:
        raise LiveGateError("position limits must be explicitly precommitted before the session")
    if limits.independent_of_bundled_window is not True:
        raise LiveGateError(
            "position limits must state they were not derived from NVDA_v3_clean_bars.csv or the 19-day window"
        )
    max_shares = _positive_finite("max_shares", limits.max_shares)
    max_notional = _positive_finite("max_notional", limits.max_notional)
    return PositionLimits(
        max_shares=max_shares,
        max_notional=max_notional,
        record_id=record_id,
        precommitted_before_session=True,
        independent_of_bundled_window=True,
    )


def check_position_limits(
    limits: PositionLimits | None,
    *,
    order_qty: float,
    side: str,
    reference_price: float,
    existing_signed_shares: float = 0.0,
) -> dict[str, float]:
    """Check both single-order and projected post-order exposure against precommitted limits."""
    valid = validate_position_limits(limits)
    qty = _positive_finite("order_qty", order_qty)
    price = _positive_finite("reference_price", reference_price)
    if side not in ("buy", "sell"):
        raise LiveGateError("side must be 'buy' or 'sell'")
    if isinstance(existing_signed_shares, bool) or not math.isfinite(float(existing_signed_shares)):
        raise LiveGateError("existing_signed_shares must be a finite number")
    delta = qty if side == "buy" else -qty
    projected_shares = abs(float(existing_signed_shares) + delta)
    order_notional = qty * price
    projected_notional = projected_shares * price
    if qty > valid.max_shares or projected_shares > valid.max_shares:
        raise LiveGateError(
            f"order breaches max_shares ({valid.max_shares}): "
            f"order_qty={qty}, projected_shares={projected_shares}"
        )
    if order_notional > valid.max_notional or projected_notional > valid.max_notional:
        raise LiveGateError(
            f"order breaches max_notional ({valid.max_notional}): "
            f"order_notional={order_notional:.2f}, projected_notional={projected_notional:.2f}"
        )
    return {
        "order_shares": qty,
        "projected_shares": projected_shares,
        "order_notional": round(order_notional, 6),
        "projected_notional": round(projected_notional, 6),
    }


@dataclass(frozen=True)
class PrecommittedBreakerRecord:
    """Provenance record required before automatic live circuit-breaker switches may turn on."""

    breaker: CircuitBreaker = CircuitBreaker()
    record_id: str = ""
    independent_of_bundled_window: bool = False


def resolve_live_breaker(record: PrecommittedBreakerRecord | None) -> CircuitBreaker:
    """Keep automatic breakers off unless independently precommitted with explicit limits."""
    if record is None:
        return resolve_breaker(None)
    if not isinstance(record, PrecommittedBreakerRecord):
        raise LiveGateError("breaker_record must be a PrecommittedBreakerRecord or None")
    breaker = resolve_breaker(record.breaker)
    if breaker.daily_loss_enabled or breaker.consecutive_stop_enabled:
        if record.independent_of_bundled_window is not True:
            raise LiveGateError(
                "automatic circuit breakers cannot turn on without an independent precommit "
                "stating limits were not chosen from NVDA_v3_clean_bars.csv or the 19-day window"
            )
        if not str(record.record_id).strip():
            raise LiveGateError("enabled automatic circuit breakers require a non-empty record_id")
    return breaker


@dataclass(frozen=True)
class KillSwitchState:
    halted: bool = False
    reason: str | None = None
    operator: str | None = None
    updated_at: str | None = None


class KillSwitch:
    """Manual kill-switch latch persisted locally until explicitly cleared."""

    def __init__(self, state_path: Path, *, secrets: tuple[str, ...] = ()) -> None:
        self.state_path = Path(state_path)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._secrets = secrets
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> KillSwitchState:
        if not self.state_path.exists():
            return KillSwitchState()
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("halted"), bool):
            raise LiveGateError(f"corrupt kill-switch state file: {self.state_path}")
        return KillSwitchState(
            halted=bool(raw["halted"]),
            reason=None if raw.get("reason") is None else str(raw["reason"]),
            operator=None if raw.get("operator") is None else str(raw["operator"]),
            updated_at=None if raw.get("updated_at") is None else str(raw["updated_at"]),
        )

    def _save(self, state: KillSwitchState) -> None:
        raw = json.dumps(asdict(state), ensure_ascii=False, sort_keys=True, indent=2)
        safe = redact_secrets(raw, self._secrets)
        tmp_path = self.state_path.with_suffix(".json.tmp")
        tmp_path.write_text(safe + "\n", encoding="utf-8")
        tmp_path.replace(self.state_path)

    @property
    def state(self) -> KillSwitchState:
        with self._lock:
            return self._state

    @property
    def is_halted(self) -> bool:
        with self._lock:
            return self._state.halted

    def engage(self, *, operator: str, reason: str) -> KillSwitchState:
        clean_op = str(operator).strip()
        clean_reason = str(reason).strip()
        if not clean_op or not clean_reason:
            raise LiveGateError("manual halt requires non-empty operator and reason")
        next_state = KillSwitchState(
            halted=True,
            reason=clean_reason,
            operator=clean_op,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            self._save(next_state)
            self._state = next_state
        return next_state

    def clear(self, *, operator: str, reason: str) -> KillSwitchState:
        clean_op = str(operator).strip()
        clean_reason = str(reason).strip()
        if not clean_op or not clean_reason:
            raise LiveGateError("clearing the manual halt requires non-empty operator and reason")
        next_state = KillSwitchState(
            halted=False,
            reason=clean_reason,
            operator=clean_op,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            self._save(next_state)
            self._state = next_state
        return next_state
