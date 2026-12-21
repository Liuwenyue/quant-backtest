"""Serialize risk checks and persist orders still awaiting broker visibility."""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing, contextmanager
from functools import wraps

from live.risk import LiveGateError, _atomic_write_json, check_position_limits

TERMINAL = {"filled", "canceled", "expired", "rejected"}
ORDER_LIMIT = 500


def serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.book.lock():
            return method(self, *args, **kwargs)

    return wrapped


def number(value, field):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise LiveGateError(f"Invalid broker {field}") from exc
    if isinstance(value, bool) or not math.isfinite(result):
        raise LiveGateError(f"Invalid broker {field}")
    return result


def price_bound(signal, close, limit, buffer):
    prices = [close]
    for price in (signal.intended_entry, limit):
        if price is not None:
            if number(price, "reference price") <= 0:
                raise LiveGateError("Non-positive risk reference")
            prices.append(float(price))
    price = max(prices)
    return (
        price
        if limit is not None and signal.order_side == "buy"
        else price * (1 + buffer)
    )


def open_orders(client):
    rows = client.list_orders(status="open", limit=ORDER_LIMIT)
    if len(rows) >= ORDER_LIMIT:
        raise LiveGateError("Open order snapshot may be truncated")
    result = {}
    for order in rows:
        key = order.get("id")
        if not key or key in result or not order.get("status"):
            raise LiveGateError("Incomplete or duplicate broker order")
        if order["status"] not in TERMINAL:
            result[key] = order
    return result


def projected(limits, symbol, side, qty, price, existing, orders):
    """Buy-only and sell-only fills bound every possible order of execution."""
    pending = {"buy": 0.0, "sell": 0.0}
    for order in orders:
        if not order.get("symbol"):
            raise LiveGateError("Missing broker order symbol")
        if order["symbol"].upper() != symbol.upper():
            continue
        direction = order.get("side")
        total = number(order.get("qty"), "qty")
        filled = number(order.get("filled_qty"), "filled_qty")
        if direction not in pending or total <= 0 or not 0 <= filled <= total:
            raise LiveGateError("Invalid open order exposure")
        pending[direction] += total - filled
        for field in ("limit_price", "stop_price", "reserved_price"):
            if order.get(field) is not None:
                value = number(order[field], field)
                if value <= 0:
                    raise LiveGateError("Invalid open order price")
                price = max(price, value)
    pending[side] += qty
    long_end = existing + pending["buy"]
    short_end = existing - pending["sell"]
    worst = max((long_end, short_end), key=abs)
    delta = qty if side == "buy" else -qty
    result = check_position_limits(
        limits,
        order_qty=qty,
        side=side,
        reference_price=price,
        existing_signed_shares=worst - delta,
    )
    return dict(
        result,
        max_signed_shares=long_end,
        min_signed_shares=short_end,
        reference_price=price,
    )


class OrderBook:
    """Use one local risk directory per account across workers and restarts."""

    def __init__(self, directory, client):
        self.client = client
        self.path = directory / "reservations.json"

    @contextmanager
    def lock(self):
        # SQLite arbitrates threads and processes on both POSIX and Windows.
        with closing(
            sqlite3.connect(self.path.with_suffix(".sqlite"), timeout=120)
        ) as db:
            db.execute("BEGIN IMMEDIATE")
            yield

    def save(self):
        _atomic_write_json(self.path, self.entries, self.client.secret_values())

    def snapshot(self):
        self.entries = json.loads(self.path.read_text()) if self.path.exists() else {}
        orders = open_orders(self.client)
        for cid, local in list(self.entries.items()):
            key = local["id"]
            row = orders.get(key)
            if row is None:
                row = (
                    self.client.get_order(key)
                    if key
                    else self.client.order_by_client_id(cid)
                )
            if (
                not row.get("id")
                or (key and key != row["id"])
                or (not key and row.get("client_order_id") != cid)
                or row.get("symbol") != local["symbol"]
                or row.get("side") != local["side"]
                or number(row.get("qty"), "qty") != local["qty"]
                or not row.get("status")
            ):
                raise LiveGateError("Unresolved local reservation")
            if row["status"] in TERMINAL:
                del self.entries[cid]
            else:
                orders[row["id"]] = dict(row, reserved_price=local["price"])
        return orders.values()

    def reserve(self, cid, symbol, side, qty, price):
        if cid in self.entries:
            raise LiveGateError("Duplicate pending client_order_id")
        self.entries[cid] = dict(
            symbol=symbol, side=side, qty=qty, price=price, id=None
        )
        self.save()

    def acknowledge(self, cid, order):
        if not order.get("id"):
            raise LiveGateError(
                "Order acknowledgement missing id, reservation retained"
            )
        self.entries[cid]["id"] = order["id"]
        self.save()


def cancel_report(client):
    responses = client.cancel_all_orders()
    remaining = open_orders(client)
    canceled, failed = [], []
    for row in responses:
        status = str(row.get("status", "")).lower()
        key = row.get("id")
        if key and status in ("200", "204", "canceled") and key not in remaining:
            canceled.append(row)
        else:
            failed.append(row)
    return dict(
        canceled_count=len(canceled),
        canceled_orders=canceled,
        failed_orders=failed,
        remaining_ids=sorted(remaining),
        complete=not failed and not remaining,
    )
