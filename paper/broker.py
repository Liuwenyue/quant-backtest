"""Alpaca Paper broker client. Rejects live trading hosts and reads keys only from env."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlparse

import numpy as np
import pandas as pd
import requests

from engine.snapshot import assert_snapshot_identity
from paper.reconcile import redact_secrets

PAPER_TRADING_URL = "https://paper-api.alpaca.markets"
PAPER_DATA_URL = "https://data.alpaca.markets"
KEY_ENV_VAR = "APCA_API_KEY_ID"
SECRET_ENV_VAR = "APCA_API_SECRET_KEY"

_PAPER_TRADING_HOST = "paper-api.alpaca.markets"
_PAPER_DATA_HOST = "data.alpaca.markets"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
_ORDER_ID_RE = re.compile(r"[A-Za-z0-9._-]+")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REQUIRED_IEX_FIELDS = ("t", "o", "h", "l", "c", "v")


class MissingCredentialsError(RuntimeError):
    """Raised before any HTTP call when required Alpaca env vars are missing."""


class LiveHostRejectedError(ValueError):
    """Raised whenever a live or non-paper trading host is supplied."""


def _validate_base_url(
    url: str,
    *,
    allowed_host: str,
    label: str,
    allow_loopback_test_server: bool = False,
) -> str:
    if not isinstance(url, str) or not url.strip():
        raise LiveHostRejectedError(f"{label} URL must be a non-empty string")
    parsed = urlparse(url.strip())
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise LiveHostRejectedError(f"{label} URL must not contain credentials, query, or fragment")
    if parsed.path not in ("", "/"):
        raise LiveHostRejectedError(f"{label} URL must not include a path suffix: {url!r}")
    host = (parsed.hostname or "").lower()
    scheme = parsed.scheme.lower()
    if host == allowed_host and scheme == "https" and parsed.port in (None, 443):
        return f"https://{allowed_host}"
    if allow_loopback_test_server and host in _LOOPBACK_HOSTS and scheme in ("http", "https"):
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        return f"{scheme}://{host}{port_part}"
    raise LiveHostRejectedError(
        f"rejected {label} host {url!r}; only https://{allowed_host} is allowed in paper trading"
    )


def validate_trading_url(url: str, *, allow_loopback_test_server: bool = False) -> str:
    """Allow only Alpaca Paper trading host (never api.alpaca.markets)."""
    return _validate_base_url(
        url,
        allowed_host=_PAPER_TRADING_HOST,
        label="trading",
        allow_loopback_test_server=allow_loopback_test_server,
    )


def validate_data_url(url: str, *, allow_loopback_test_server: bool = False) -> str:
    """Allow only Alpaca market data host for IEX bars."""
    return _validate_base_url(
        url,
        allowed_host=_PAPER_DATA_HOST,
        label="data",
        allow_loopback_test_server=allow_loopback_test_server,
    )


def load_env_credentials(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Read Alpaca paper keys strictly from environment variables."""
    source = os.environ if env is None else env
    key = str(source.get(KEY_ENV_VAR, "") or "").strip()
    secret = str(source.get(SECRET_ENV_VAR, "") or "").strip()
    if not key or not secret:
        raise MissingCredentialsError(
            f"Missing {KEY_ENV_VAR} / {SECRET_ENV_VAR}. No request was sent. "
            "Export a Paper key pair in the environment. Do not put keys in the repo, UI, logs, or chat."
        )
    return key, secret


def _validate_timeout(timeout: object) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(float(timeout))
        or float(timeout) <= 0
    ):
        raise ValueError("timeout must be a positive finite number")
    return float(timeout)


def _validate_order_id(value: str, *, field: str = "order_id") -> str:
    cleaned = str(value).strip()
    if not cleaned or not _ORDER_ID_RE.fullmatch(cleaned):
        raise ValueError(f"{field} must contain only letters, digits, '.', '_', or '-'")
    return cleaned


def _build_order_payload(
    *,
    symbol: str,
    side: str,
    qty: int | float,
    order_type: str = "market",
    time_in_force: str = "day",
    limit_price: float | None = None,
    stop_price: float | None = None,
    client_order_id: str | None = None,
) -> dict[str, object]:
    sym = str(symbol).strip().upper()
    if not sym:
        raise ValueError("symbol must be non-empty")
    if side not in ("buy", "sell"):
        raise ValueError("side must be 'buy' or 'sell'")
    if isinstance(qty, bool) or not isinstance(qty, (int, float)) or not math.isfinite(float(qty)) or float(qty) <= 0:
        raise ValueError("qty must be a positive finite number")
    if order_type not in ("market", "limit", "stop"):
        raise ValueError("order_type must be 'market', 'limit', or 'stop'")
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
    if order_type == "stop":
        if (
            stop_price is None
            or isinstance(stop_price, bool)
            or not isinstance(stop_price, (int, float))
            or not math.isfinite(float(stop_price))
            or float(stop_price) <= 0
        ):
            raise ValueError("stop_price must be positive for stop orders")
        payload["stop_price"] = str(float(stop_price))
    elif stop_price is not None:
        raise ValueError("stop_price is only valid for stop orders")
    if client_order_id is not None:
        payload["client_order_id"] = _validate_order_id(client_order_id, field="client_order_id")
    return payload


def _perform_alpaca_request(
    session: requests.Session,
    *,
    label: str,
    method: str,
    base_url: str,
    path: str,
    headers: Mapping[str, str],
    timeout: float,
    secrets: tuple[str, str],
    params: dict | None = None,
    json_body: dict | None = None,
):
    url = f"{base_url}{path}"
    try:
        response = session.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json_body,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        detail = redact_secrets(str(exc), secrets)
        raise RuntimeError(f"{label} HTTP request failed on {method} {path}: {detail}") from exc
    if response.status_code >= 400:
        body = redact_secrets(response.text[:300], secrets)
        raise RuntimeError(f"{label} API error {response.status_code} on {method} {path}: {body}")
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        body = redact_secrets(response.text[:300], secrets)
        raise RuntimeError(f"{label} API returned invalid JSON on {method} {path}: {body}") from exc


def _validate_iex_date_range(start: str, end: str) -> None:
    if not _DATE_RE.fullmatch(str(start)) or not _DATE_RE.fullmatch(str(end)):
        raise ValueError("start and end must be YYYY-MM-DD dates")
    try:
        start_dt = datetime.strptime(str(start), "%Y-%m-%d").date()
        end_dt = datetime.strptime(str(end), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("start and end must be valid calendar YYYY-MM-DD dates") from exc
    if start_dt > end_dt:
        raise ValueError("start date must not be after end date")


def _fetch_paginated_iex_bars(requester, data_url: str, symbol: str, start: str, end: str) -> pd.DataFrame:
    sym = str(symbol).strip().upper()
    if not sym:
        raise ValueError("symbol must be non-empty")
    _validate_iex_date_range(start, end)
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
        data = requester("GET", data_url, "/v2/stocks/bars", params=params)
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
    missing_cols = [col for col in _REQUIRED_IEX_FIELDS if col not in df.columns]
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


class AlpacaPaperClient:
    """Minimal REST client restricted to Alpaca Paper trading and IEX data."""

    def __init__(
        self,
        *,
        trading_url: str = PAPER_TRADING_URL,
        data_url: str = PAPER_DATA_URL,
        timeout: float = 30.0,
        allow_loopback_test_server: bool = False,
        env: Mapping[str, str] | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.trading_url = validate_trading_url(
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
        return f"AlpacaPaperClient(trading_url={self.trading_url!r}, data_url={self.data_url!r})"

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
            label="Alpaca Paper",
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
        qty: int | float,
        order_type: str = "market",
        time_in_force: str = "day",
        limit_price: float | None = None,
        stop_price: float | None = None,
        client_order_id: str | None = None,
    ) -> dict:
        payload = _build_order_payload(
            symbol=symbol,
            side=side,
            qty=qty,
            order_type=order_type,
            time_in_force=time_in_force,
            limit_price=limit_price,
            stop_price=stop_price,
            client_order_id=client_order_id,
        )
        data = self._request("POST", self.trading_url, "/v2/orders", json_body=payload)
        if not isinstance(data, dict):
            raise RuntimeError("unexpected response payload from POST /v2/orders")
        return data

    def get_order(self, order_id: str) -> dict:
        cleaned = _validate_order_id(order_id)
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
            raise RuntimeError("unexpected response payload from DELETE /v2/orders")
        return data

    def fetch_iex_bars(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """Fetch paginated 1-minute IEX bars and stamp snapshot identity."""
        return _fetch_paginated_iex_bars(self._request, self.data_url, symbol, start, end)
