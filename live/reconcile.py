"""Local uncommitted audit logs, signal-bar storage, and reconciliation for live orders."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading

import pandas as pd

from paper.reconcile import _optional_float, redact_secrets
from paper.signals import PaperSignal
from live.risk import LiveConfirmation, LiveGateError

DEFAULT_LIVE_LOG_DIR = Path("live_logs")
REQUIRED_SIGNAL_BAR_KEYS = ("ts", "open", "high", "low", "close", "volume", "feed", "snapshot_sha256")


def validate_signal_bar(signal: PaperSignal) -> dict[str, object]:
    """Require complete bar metadata on every live signal before order submission."""
    bar = signal.signal_bar
    if not isinstance(bar, Mapping):
        raise LiveGateError("live orders require signal_bar metadata (ts, OHLCV, feed, snapshot_sha256)")
    missing = [key for key in REQUIRED_SIGNAL_BAR_KEYS if key not in bar or bar[key] is None]
    if missing:
        raise LiveGateError(f"signal_bar missing required fields: {', '.join(missing)}")
    if not str(bar["ts"]).strip():
        raise LiveGateError("signal_bar ts must be non-empty")
    if str(bar["feed"]).strip().lower() != "iex" or str(bar["feed"]).strip().lower() != signal.feed:
        raise LiveGateError("signal_bar feed must match single-tape 'iex'")
    if str(bar["snapshot_sha256"]).strip() != signal.dataset_sha256:
        raise LiveGateError("signal_bar snapshot_sha256 must match signal dataset_sha256")
    clean: dict[str, object] = {
        "ts": str(bar["ts"]),
        "feed": "iex",
        "snapshot_sha256": str(bar["snapshot_sha256"]),
    }
    for key in ("open", "high", "low", "close", "volume"):
        val = bar[key]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise LiveGateError(f"signal_bar {key} must be a finite number")
        clean[key] = float(val)
    if clean["low"] <= 0 or clean["volume"] < 0 or not (clean["low"] <= clean["open"] <= clean["high"]) or not (clean["low"] <= clean["close"] <= clean["high"]):
        raise LiveGateError("signal_bar contains invalid OHLCV values")
    return clean


@dataclass(frozen=True)
class LiveReconciliationRow:
    """One live fill reconciliation record including confirmation metadata and signal bar."""

    live: bool
    confirmed_at: str
    typed_symbol: str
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
    signal_bar: dict[str, object]
    engine_function: str
    rules: dict[str, object]
    role: str = "not official"


def build_live_reconciliation_row(
    signal: PaperSignal,
    order: Mapping[str, object],
    confirmation: LiveConfirmation,
) -> LiveReconciliationRow:
    """Pair a causal engine signal, its live confirmation, and broker order response."""
    bar = validate_signal_bar(signal)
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
    order_qty = _optional_float(order.get("qty"))
    if order_qty is not None:
        if order_qty <= 0:
            raise ValueError("order qty must be positive")
        if not math.isclose(order_qty, confirmation.qty, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(
                f"order qty {order_qty} does not match confirmation qty {confirmation.qty}"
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
    return LiveReconciliationRow(
        live=True,
        confirmed_at=confirmation.confirmed_at,
        typed_symbol=confirmation.typed_symbol,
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
        signal_bar=bar,
        engine_function=signal.engine_function,
        rules=dict(signal.rules),
        role=signal.role,
    )


class LiveAuditStore:
    """Append-only local JSONL/CSV logger for live orders, bars, and fills with redaction."""

    def __init__(self, log_dir: str | Path = DEFAULT_LIVE_LOG_DIR, *, secrets: Iterable[str] = ()) -> None:
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._secrets = tuple(str(value) for value in secrets if value)
        self._lock = threading.Lock()
        self.events_path = self.log_dir / "events.jsonl"
        self.signal_bars_path = self.log_dir / "signal_bars.jsonl"
        self.reconciliation_path = self.log_dir / "reconciliation.jsonl"
        self.reconciliation_csv_path = self.log_dir / "reconciliation.csv"

    def _append_jsonl(self, path: Path, payload: Mapping[str, object]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        safe = redact_secrets(raw, self._secrets)
        with self._lock:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(safe + "\n")

    def log_event(self, event: str, payload: Mapping[str, object]) -> dict[str, object]:
        record: dict[str, object] = {
            "logged_at": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "live": True,
            "role": "not official",
            **dict(payload),
        }
        self._append_jsonl(self.events_path, record)
        return record

    def record_signal_bar(
        self,
        *,
        order_id: str,
        symbol: str,
        signal_timestamp: str,
        confirmed_at: str,
        signal_bar: Mapping[str, object],
    ) -> dict[str, object]:
        record: dict[str, object] = {
            "logged_at": datetime.now(timezone.utc).isoformat(),
            "live": True,
            "order_id": str(order_id),
            "symbol": str(symbol),
            "signal_timestamp": str(signal_timestamp),
            "confirmed_at": str(confirmed_at),
            "role": "not official",
            **dict(signal_bar),
        }
        self._append_jsonl(self.signal_bars_path, record)
        return record

    def record_reconciliation(self, row: LiveReconciliationRow) -> dict[str, object]:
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
