"""Alpaca Live broker client with explicit host restriction and confirmation gate.

Separate from ``paper.broker``. Reads ``APCA_API_KEY_ID`` and
``APCA_API_SECRET_KEY`` strictly from environment variables and refuses to
submit any live order without a verified ``LiveConfirmation``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import hashlib
import json
import math
import re
from urllib.parse import urlparse

import numpy as np
import pandas as pd
import requests

from engine.snapshot import assert_snapshot_identity
from live.risk import LiveConfirmation, verify_live_confirmation
from paper.broker import (
    KEY_ENV_VAR,
    PAPER_DATA_URL,
    SECRET_ENV_VAR,
    MissingCredentialsError,
    load_env_credentials,
    validate_data_url,
)
from paper.reconcile import redact_secrets

LIVE_TRADING_URL = "https://api.alpaca.markets"
LIVE_DATA_URL = PAPER_DATA_URL

_LIVE_TRADING_HOST = "api.alpaca.markets"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
_ORDER_ID_RE = re.compile(r"[A-Za-z0-9._-]+")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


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
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or float(timeout) <= 0
        ):
            raise ValueError("timeout must be a positive finite number")
        self.timeout = float(timeout)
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
        url = f"{base_url}{path}"
        try:
            response = self._session.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=json_body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            detail = redact_secrets(str(exc), self.secret_values())
            raise RuntimeError(f"Alpaca Live HTTP request failed on {method} {path}: {detail}") from exc
        if response.status_code >= 400:
            body = redact_secrets(response.text[:300], self.secret_values())
            raise RuntimeError(f"Alpaca Live API error {response.status_code} on {method} {path}: {body}")
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            body = redact_secrets(response.text[:300], self.secret_values())
            raise RuntimeError(f"Alpaca Live API returned invalid JSON on {method} {path}: {body}") from exc

    def submit_order(
        self,
        *,
        symbol: str,
        side: str,
        qty: int | float,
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
        if order_type not in ("market", "limit"):
            raise ValueError("order_type must be 'market' or 'limit'")
        if time_in_force not in ("day", "ioc", "gtc"):
            raise ValueError("time_in_force must be 'day', 'ioc', or 'gtc'")
        payload: dict[str, object] = {
            "symbol": sym,
            "side": side,
            "qty": str(qty),
            "type": order_type,
            "time_in_force": time_in_force,
        }
        if order_type == "limit":
            if (
                limit_price is None
                or isinstance(limit_price, bool)
                or not isinstance(limit_price, (int, float))
                or not math.isfinite(float(limit_price))
                or float(limit_price) <= 0
            ):
                raise ValueError("limit_price must be positive for limit orders")
            payload["limit_price"] = str(float(limit_price))
        elif limit_price is not None:
            raise ValueError("limit_price is only valid for limit orders")
        if client_order_id is not None:
            cleaned_coid = str(client_order_id).strip()
            if not cleaned_coid or not _ORDER_ID_RE.fullmatch(cleaned_coid):
                raise ValueError("client_order_id must contain only letters, digits, '.', '_', or '-'")
            payload["client_order_id"] = cleaned_coid
        data = self._request("POST", self.trading_url, "/v2/orders", json_body=payload)
        if not isinstance(data, dict):
            raise RuntimeError("unexpected response payload from POST /v2/orders")
        return data

    def get_order(self, order_id: str) -> dict:
        cleaned = str(order_id).strip()
        if not cleaned or not _ORDER_ID_RE.fullmatch(cleaned):
            raise ValueError("order_id must contain only letters, digits, '.', '_', or '-'")
        data = self._request("GET", self.trading_url, f"/v2/orders/{cleaned}")
        if not isinstance(data, dict):
            raise RuntimeError("unexpected response payload from GET /v2/orders/{id}")
        return data

    def list_positions(self) -> list[dict]:
        data = self._request("GET", self.trading_url, "/v2/positions")
        if not isinstance(data, list):
            raise RuntimeError("unexpected response payload from GET /v2/positions")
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
            raise RuntimeError("unexpected response payload from GET /v2/orders")
        return data

    def cancel_order(self, order_id: str) -> dict:
        cleaned = str(order_id).strip()
        if not cleaned or not _ORDER_ID_RE.fullmatch(cleaned):
            raise ValueError("order_id must contain only letters, digits, '.', '_', or '-'")
        data = self._request("DELETE", self.trading_url, f"/v2/orders/{cleaned}")
        if isinstance(data, dict):
            return data
        return {"id": cleaned, "status": "canceled"}

    def cancel_all_orders(self) -> list[dict]:
        data = self._request("DELETE", self.trading_url, "/v2/orders")
        if data is None:
            return []
        if not isinstance(data, list):
            raise RuntimeError("unexpected response payload from DELETE /v2/orders")
        return data

    def fetch_iex_bars(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """Fetch paginated 1-minute IEX bars and stamp snapshot identity."""
        sym = str(symbol).strip().upper()
        if not sym:
            raise ValueError("symbol must be non-empty")
        if not _DATE_RE.fullmatch(str(start)) or not _DATE_RE.fullmatch(str(end)):
            raise ValueError("start and end must be YYYY-MM-DD dates")
        try:
            start_dt = datetime.strptime(str(start), "%Y-%m-%d").date()
            end_dt = datetime.strptime(str(end), "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError("start and end must be valid calendar YYYY-MM-DD dates") from exc
        if start_dt > end_dt:
            raise ValueError("start date must not be after end date")
        params: dict[str, object] = {
            "symbols": sym,
            "timeframe": "1Min",
            "start": f"{start}T00:00:00Z",
            "end": f"{end}T23:59:59Z",
            "limit": 10000,
            "feed": "iex",
            "sort": "asc",
        }
        rows: list[dict] = []
        seen_tokens: set[str] = set()
        while True:
            data = self._request("GET", self.data_url, "/v2/stocks/bars", params=params)
            if not isinstance(data, dict):
                raise RuntimeError("unexpected response payload from /v2/stocks/bars")
            rows.extend(data.get("bars", {}).get(sym, []))
            token = data.get("next_page_token")
            if not token:
                break
            token_str = str(token)
            if token_str in seen_tokens:
                raise RuntimeError(f"repeated next_page_token while fetching IEX bars for {sym}")
            seen_tokens.add(token_str)
            params["page_token"] = token
        if not rows:
            raise ValueError(f"no IEX bars returned for {sym} between {start} and {end}")
        digest = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        df = pd.DataFrame(rows)
        missing_cols = [col for col in ("t", "o", "h", "l", "c", "v") if col not in df.columns]
        if missing_cols:
            raise ValueError(f"IEX bar payload for {sym} missing required fields {missing_cols}")
        df["ts"] = pd.to_datetime(df["t"], utc=True)
        df = df.rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
        df = df[["ts", "open", "high", "low", "close", "volume"]].sort_values("ts").reset_index(drop=True)
        if df["ts"].isna().any() or df["ts"].duplicated().any():
            raise ValueError(f"IEX bars for {sym} contain missing or duplicate timestamps")
        ohlcv = ["open", "high", "low", "close", "volume"]
        df[ohlcv] = df[ohlcv].apply(pd.to_numeric, errors="raise")
        valid = (
            np.isfinite(df[ohlcv]).all(axis=1)
            & (df["low"] > 0)
            & (df["volume"] >= 0)
            & df["open"].between(df["low"], df["high"])
            & df["close"].between(df["low"], df["high"])
        )
        if not valid.all():
            raise ValueError(f"invalid OHLCV in IEX bars for {sym} at {df.loc[~valid, 'ts'].iloc[0]}")
        et = df["ts"].dt.tz_convert("America/New_York")
        df["et"] = et
        df["date"] = et.dt.strftime("%Y-%m-%d")
        df["time"] = et.dt.strftime("%H:%M")
        df["vol_raw"] = df["volume"]
        df["feed"] = "iex"
        df["snapshot_source"] = "iex"
        df["snapshot_sha256"] = digest
        df["snapshot_timestamp"] = df["ts"].iloc[-1].isoformat()
        assert_snapshot_identity(df)
        return df
