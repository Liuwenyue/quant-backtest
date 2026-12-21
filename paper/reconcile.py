"""Local uncommitted audit logging and order fill reconciliation for paper trading."""

from __future__ import annotations

import json
import math
import os
import threading
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from paper.signals import PaperSignal

DEFAULT_LOG_DIR = Path("paper_logs")


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub secret strings from text before writing logs or raising errors."""
    cleaned = str(text)
    candidates = [str(value).strip() for value in secrets if value and str(value).strip()]
    for env_key in ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY"):
        env_val = str(os.environ.get(env_key, "") or "").strip()
        if env_val:
            candidates.append(env_val)
    for secret in sorted(set(candidates), key=len, reverse=True):
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _optional_float(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("expected numeric value, got bool")  # noqa: TRY004 - preserve the validation API
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"expected finite numeric value, got {value!r}")
    return number


@dataclass(frozen=True)
class ReconciliationRow:
    """One reconciliation record comparing intended entry against actual paper fill."""

    signal_timestamp: str
    symbol: str
    side: str
    intended_entry: float | None
    order_id: str
    actual_fill_price: float | None
    actual_qty: float
    status: str
    feed: str
    dataset_sha256: str
    price_diff: float | None
    engine_function: str
    rules: dict[str, object]
    role: str = "not official"


def fill_details(signal, order):
    order_id = str(order.get("id", "")).strip()
    if not order_id:
        raise ValueError("order response missing order id")
    order_symbol = str(order.get("symbol", "") or "").strip().upper()
    if order_symbol and order_symbol != signal.symbol.strip().upper():
        raise ValueError(
            f"order symbol {order_symbol!r} does not match signal symbol {signal.symbol!r}"
        )
    order_side = str(order.get("side", "") or "").strip().lower()
    if order_side and order_side != signal.order_side:
        raise ValueError(
            f"order side {order_side!r} does not match signal order_side {signal.order_side!r}"
        )
    actual_price = _optional_float(order.get("filled_avg_price"))
    if actual_price is not None and actual_price <= 0:
        raise ValueError("filled_avg_price must be positive when present")
    filled_qty = _optional_float(order.get("filled_qty"))
    if filled_qty is None:
        filled_qty = 0.0
    elif filled_qty < 0:
        raise ValueError("filled_qty must be non-negative")
    price_diff = None
    if actual_price is not None and signal.intended_entry is not None:
        price_diff = round(actual_price - signal.intended_entry, 6)
    return order_id, actual_price, filled_qty, price_diff


def build_reconciliation_row(
    signal: PaperSignal,
    order: Mapping[str, object],
) -> ReconciliationRow:
    """Pair a causal engine signal with an Alpaca Paper order response."""
    order_id, actual_price, filled_qty, price_diff = fill_details(signal, order)
    return ReconciliationRow(
        signal_timestamp=signal.signal_timestamp,
        symbol=signal.symbol,
        side=signal.side,
        intended_entry=signal.intended_entry,
        order_id=order_id,
        actual_fill_price=actual_price,
        actual_qty=filled_qty,
        status=str(order.get("status", "unknown")),
        feed=signal.feed,
        dataset_sha256=signal.dataset_sha256,
        price_diff=price_diff,
        engine_function=signal.engine_function,
        rules=dict(signal.rules),
        role=signal.role,
    )


class AuditStore:
    """Append-only local JSONL logger and reconciliation writer with secret redaction."""

    def __init__(self, log_dir: str | Path, *, secrets: Iterable[str] = ()) -> None:
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._secrets = tuple(str(value) for value in secrets if value)
        self._lock = threading.Lock()
        self.events_path = self.log_dir / "events.jsonl"
        self.reconciliation_path = self.log_dir / "reconciliation.jsonl"
        self.reconciliation_csv_path = self.log_dir / "reconciliation.csv"

    def _append_jsonl(self, path: Path, payload: Mapping[str, object]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        safe = redact_secrets(raw, self._secrets)
        with self._lock, path.open("a", encoding="utf-8") as handle:
            handle.write(safe + "\n")

    def log_event(self, event: str, payload: Mapping[str, object]) -> dict[str, object]:
        record: dict[str, object] = {
            "logged_at": datetime.now(UTC).isoformat(),
            "event": event,
            "role": "not official",
            **dict(payload),
        }
        self._append_jsonl(self.events_path, record)
        return record

    def record_reconciliation(self, row) -> dict[str, object]:
        record = asdict(row)
        self._append_jsonl(self.reconciliation_path, record)
        flat = {
            key: (json.dumps(val, sort_keys=True, allow_nan=False) if isinstance(val, dict) else val)
            for key, val in record.items()
        }
        with self._lock:
            needs_header = (
                not self.reconciliation_csv_path.exists()
                or self.reconciliation_csv_path.stat().st_size == 0
            )
            csv_row = pd.DataFrame([flat]).to_csv(index=False, header=needs_header)
            safe_csv = redact_secrets(csv_row, self._secrets)
            with self.reconciliation_csv_path.open("a", encoding="utf-8") as handle:
                handle.write(safe_csv)
        return record


class PaperAuditStore(AuditStore):
    def __init__(self, log_dir=DEFAULT_LOG_DIR, *, secrets=()):
        super().__init__(log_dir, secrets=secrets)
