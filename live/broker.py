"""Alpaca Live broker client with explicit host restriction and confirmation gate.

Separate from ``paper.broker``. Reads ``APCA_API_KEY_ID`` and
``APCA_API_SECRET_KEY`` strictly from environment variables and refuses to
submit any live order without a verified ``LiveConfirmation``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from urllib.parse import urlparse

import pandas as pd
import requests

from live.risk import LiveConfirmation, verify_live_confirmation
from paper.broker import (
    KEY_ENV_VAR,
    PAPER_DATA_URL,
    SECRET_ENV_VAR,
    MissingCredentialsError,
    _build_order_payload,
    _fetch_paginated_iex_bars,
    _perform_alpaca_request,
    _validate_order_id,
    _validate_timeout,
    load_env_credentials,
    validate_data_url,
)

__all__ = [
    'KEY_ENV_VAR',
    'LIVE_DATA_URL',
    'LIVE_TRADING_URL',
    'SECRET_ENV_VAR',
    'AlpacaLiveClient',
    'LiveTradingHostError',
    'MissingCredentialsError',
    'validate_live_trading_url',
]

LIVE_TRADING_URL = "https://api.alpaca.markets"
LIVE_DATA_URL = PAPER_DATA_URL

_LIVE_TRADING_HOST = "api.alpaca.markets"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


class BrokerResponseError(RuntimeError):
    """The remote service returned an unexpected response schema."""


class LiveTradingHostError(ValueError):
    """Raised when a non-live or malformed trading host is passed to AlpacaLiveClient."""


def validate_live_trading_url(url: str, *, allow_loopback_test_server: bool = False) -> str:
    """Allow only Alpaca Live trading host (never paper-api.alpaca.markets)."""
    if not isinstance(url, str) or not url.strip():
        raise LiveTradingHostError("live trading URL must be a non-empty string")
    parsed = urlparse(url.strip())
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise LiveTradingHostError("live trading URL must not contain credentials, query, or fragment")
    if parsed.path not in ("", "/"):
        raise LiveTradingHostError(f"live trading URL must not include a path suffix: {url!r}")
    host = (parsed.hostname or "").lower()
    scheme = parsed.scheme.lower()
    if host == _LIVE_TRADING_HOST and scheme == "https" and parsed.port in (None, 443):
        return f"https://{_LIVE_TRADING_HOST}"
    if allow_loopback_test_server and host in _LOOPBACK_HOSTS and scheme in ("http", "https"):
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        return f"{scheme}://{host}{port_part}"
    raise LiveTradingHostError(
        f"rejected live trading host {url!r}; only https://{_LIVE_TRADING_HOST} is allowed"
    )


class AlpacaLiveClient:
    """Minimal REST client restricted to Alpaca Live trading and IEX data."""

    def __init__(
        self,
        *,
        trading_url: str = LIVE_TRADING_URL,
        data_url: str = LIVE_DATA_URL,
        timeout: float = 30.0,
        allow_loopback_test_server: bool = False,
        env: Mapping[str, str] | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.trading_url = validate_live_trading_url(
            trading_url,
            allow_loopback_test_server=allow_loopback_test_server,
        )
        self.data_url = validate_data_url(
            data_url,
            allow_loopback_test_server=allow_loopback_test_server,
        )
        self._key, self._secret = load_env_credentials(env)
        self.timeout = _validate_timeout(timeout)
        self._session = session if session is not None else requests.Session()

    def __repr__(self) -> str:
        return f"AlpacaLiveClient(trading_url={self.trading_url!r}, data_url={self.data_url!r})"

    def secret_values(self) -> tuple[str, str]:
        """Return active secret strings exclusively for log redaction."""
        return (self._key, self._secret)

    def _headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self._key,
            "APCA-API-SECRET-KEY": self._secret,
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        base_url: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ):
        return _perform_alpaca_request(
            self._session,
            label="Alpaca Live",
            method=method,
            base_url=base_url,
            path=path,
            headers=self._headers(),
            timeout=self.timeout,
            secrets=self.secret_values(),
            params=params,
            json_body=json_body,
        )

    def submit_order(
        self,
        *,
        symbol: str,
        side: str,
        qty: float,
        confirmation: LiveConfirmation | Mapping[str, object] | None,
        order_type: str = "market",
        time_in_force: str = "day",
        limit_price: float | None = None,
        client_order_id: str | None = None,
    ) -> dict:
        sym = str(symbol).strip().upper()
        if not sym:
            raise ValueError("symbol must be non-empty")
        if side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        if isinstance(qty, bool) or not isinstance(qty, (int, float)) or not math.isfinite(float(qty)) or float(qty) <= 0:
            raise ValueError("qty must be a positive finite number")
        verify_live_confirmation(confirmation, symbol=sym, side=side, qty=qty)
        payload = _build_order_payload(
            symbol=sym,
            side=side,
            qty=qty,
            order_type=order_type,
            time_in_force=time_in_force,
            limit_price=limit_price,
            client_order_id=client_order_id,
        )
        data = self._request("POST", self.trading_url, "/v2/orders", json_body=payload)
        if not isinstance(data, dict):
            raise BrokerResponseError("unexpected response payload from POST /v2/orders")
        return data

    def order_by_client_id(self, client_id: str) -> dict:
        data = self._request("GET", self.trading_url, "/v2/orders:by_client_order_id",
                             params={"client_order_id": _validate_order_id(client_id)})
        if not isinstance(data, dict):
            raise BrokerResponseError("Unexpected order lookup response")
        return data

    def get_order(self, order_id: str) -> dict:
        cleaned = _validate_order_id(order_id)
        data = self._request("GET", self.trading_url, f"/v2/orders/{cleaned}")
        if not isinstance(data, dict):
            raise BrokerResponseError("unexpected response payload from GET /v2/orders/{id}")
        return data

    def list_positions(self) -> list[dict]:
        data = self._request("GET", self.trading_url, "/v2/positions")
        if not isinstance(data, list):
            raise BrokerResponseError("unexpected response payload from GET /v2/positions")
        return data

    def list_orders(self, *, status: str = "open", limit: int = 100) -> list[dict]:
        if status not in ("open", "closed", "all"):
            raise ValueError("status must be 'open', 'closed', or 'all'")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
            raise ValueError("limit must be an integer between 1 and 500")
        data = self._request(
            "GET",
            self.trading_url,
            "/v2/orders",
            params={"status": status, "limit": limit},
        )
        if not isinstance(data, list):
            raise BrokerResponseError("unexpected response payload from GET /v2/orders")
        return data

    def cancel_order(self, order_id: str) -> dict:
        cleaned = _validate_order_id(order_id)
        data = self._request("DELETE", self.trading_url, f"/v2/orders/{cleaned}")
        if isinstance(data, dict):
            return data
        return {"id": cleaned, "status": "canceled"}

    def cancel_all_orders(self) -> list[dict]:
        data = self._request("DELETE", self.trading_url, "/v2/orders")
        if data is None:
            return []
        if not isinstance(data, list):
            raise BrokerResponseError("unexpected response payload from DELETE /v2/orders")
        return data

    def fetch_iex_bars(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """Fetch paginated 1-minute IEX bars and stamp snapshot identity."""
        return _fetch_paginated_iex_bars(self._request, self.data_url, symbol, start, end)
