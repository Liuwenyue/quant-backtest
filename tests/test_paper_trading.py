"""Acceptance checks for Section 13 (Alpaca Paper trading adapter)."""

from __future__ import annotations

import ast
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest
import requests

from engine.backtest import run as run_corrected
from engine.constants import CAP_MULTIPLE, HOLD_BARS, STOP, TARGET, THRESH_FLOOR
from engine.data import load_bars
from engine.params import CAP_EXPANDING
from paper.__main__ import main as paper_cli_main
from paper.broker import (
    KEY_ENV_VAR,
    PAPER_TRADING_URL,
    SECRET_ENV_VAR,
    AlpacaPaperClient,
    LiveHostRejectedError,
    MissingCredentialsError,
    validate_trading_url,
)
from paper.runner import PaperSession
from paper.signals import (
    LOCKED_PAPER_RULES,
    PaperSignal,
    causal_signals_from_bars,
    latest_bar_signal,
    validate_paper_bars,
)

FAKE_KEY = "PK_FAKE_TEST_KEY_987654321"
FAKE_SECRET = "SK_FAKE_TEST_SECRET_ABCDEF123456"


def _synthetic_iex_day(n: int = 36, *, day: str = "2026-11-02", signal_bar: int = 24) -> pd.DataFrame:
    times = pd.date_range(f"{day} 09:40", periods=n, freq="min", tz="America/New_York")
    rows = []
    price = 100.0
    for idx, et_ts in enumerate(times):
        open_px = price
        if idx == signal_bar:
            close_px = round(open_px * 1.012, 4)
            high_px = round(close_px + 0.1, 4)
            low_px = round(open_px - 0.05, 4)
            vol = 5000.0
        elif idx == signal_bar + 1:
            open_px = round(price + 0.05, 4)
            high_px = round(open_px * 1.015, 4)
            low_px = round(open_px - 0.02, 4)
            close_px = round(open_px * 1.012, 4)
            vol = 1000.0
        else:
            close_px = round(open_px + 0.01, 4)
            high_px = round(close_px + 0.05, 4)
            low_px = round(open_px - 0.05, 4)
            vol = 1000.0
        price = close_px
        utc_ts = et_ts.tz_convert("UTC")
        rows.append(
            {
                "ts": utc_ts.isoformat(),
                "et": et_ts.isoformat(),
                "date": et_ts.strftime("%Y-%m-%d"),
                "time": et_ts.strftime("%H:%M"),
                "open": open_px,
                "high": high_px,
                "low": low_px,
                "close": close_px,
                "volume": vol,
                "vol_raw": vol,
                "feed": "iex",
                "snapshot_source": "iex",
                "snapshot_sha256": "iex_synthetic_sha256_001",
                "snapshot_timestamp": times[-1].tz_convert("UTC").isoformat(),
            }
        )
    return pd.DataFrame(rows)


class _FakePaperState:
    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.positions: list[dict] = [
            {"symbol": "NVDA", "qty": "5", "side": "long", "avg_entry_price": "101.25"}
        ]
        self.requests: list[dict] = []
        self._counter = 0
        self.echo_secret_on_500 = False

    def next_order_id(self) -> str:
        self._counter += 1
        return f"paper-ord-{self._counter:04d}"


def _start_fake_paper_server(state: _FakePaperState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, body: dict | list | None) -> None:
            if body is None:
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            key = self.headers.get("APCA-API-KEY-ID")
            secret = self.headers.get("APCA-API-SECRET-KEY")
            if key != FAKE_KEY or secret != FAKE_SECRET:
                self._send(401, {"message": "unauthorized"})
                return False
            return True

        def do_GET(self) -> None:
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            state.requests.append({"method": "GET", "path": parsed.path, "query": query})
            if state.echo_secret_on_500:
                self._send(500, {"error": f"bad key {FAKE_KEY} and secret {FAKE_SECRET}"})
                return
            if parsed.path == "/v2/positions":
                self._send(200, state.positions)
                return
            if parsed.path == "/v2/orders":
                status_filter = (query.get("status") or ["open"])[0]
                orders = list(state.orders.values())
                if status_filter == "open":
                    orders = [o for o in orders if o.get("status") not in ("filled", "canceled")]
                elif status_filter == "closed":
                    orders = [o for o in orders if o.get("status") in ("filled", "canceled")]
                self._send(200, orders)
                return
            if parsed.path.startswith("/v2/orders/"):
                order_id = parsed.path.removeprefix("/v2/orders/")
                order = state.orders.get(order_id)
                if order is None:
                    self._send(404, {"message": "not found"})
                    return
                self._send(200, order)
                return
            if parsed.path == "/v2/stocks/bars":
                symbol = (query.get("symbols") or ["NVDA"])[0]
                bars = [
                    {
                        "t": "2026-11-02T14:30:00Z",
                        "o": 100.0,
                        "h": 100.5,
                        "l": 99.8,
                        "c": 100.2,
                        "v": 1500,
                    },
                    {
                        "t": "2026-11-02T14:31:00Z",
                        "o": 100.2,
                        "h": 100.6,
                        "l": 100.1,
                        "c": 100.4,
                        "v": 1600,
                    },
                ]
                self._send(200, {"bars": {symbol: bars}, "next_page_token": None})
                return
            self._send(404, {"message": "unknown route"})

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            parsed = urlparse(self.path)
            state.requests.append({"method": "POST", "path": parsed.path, "body": payload})
            if parsed.path == "/v2/orders":
                order_id = state.next_order_id()
                order = {
                    "id": order_id,
                    "symbol": payload["symbol"],
                    "side": payload["side"],
                    "qty": payload["qty"],
                    "type": payload["type"],
                    "time_in_force": payload["time_in_force"],
                    "status": "filled",
                    "filled_qty": payload["qty"],
                    "filled_avg_price": "101.55",
                }
                state.orders[order_id] = order
                self._send(200, order)
                return
            self._send(404, {"message": "unknown route"})

        def do_DELETE(self) -> None:
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            state.requests.append({"method": "DELETE", "path": parsed.path})
            if parsed.path == "/v2/orders":
                canceled = []
                for oid, order in state.orders.items():
                    if order.get("status") not in ("filled", "canceled"):
                        order["status"] = "canceled"
                        canceled.append({"id": oid, "status": 200})
                self._send(200, canceled)
                return
            if parsed.path.startswith("/v2/orders/"):
                order_id = parsed.path.removeprefix("/v2/orders/")
                if order_id in state.orders:
                    state.orders[order_id]["status"] = "canceled"
                self._send(204, None)
                return
            self._send(404, {"message": "unknown route"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_missing_env_credentials_exit_before_any_http_call(monkeypatch):
    called = []

    def fail_if_called(*args, **kwargs):
        called.append((args, kwargs))
        raise AssertionError("HTTP client must not be called when env vars are missing")

    monkeypatch.setattr(requests.Session, "request", fail_if_called)
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    monkeypatch.delenv(SECRET_ENV_VAR, raising=False)

    with pytest.raises(MissingCredentialsError):
        AlpacaPaperClient()
    with pytest.raises(MissingCredentialsError):
        AlpacaPaperClient(env={KEY_ENV_VAR: FAKE_KEY})
    with pytest.raises(MissingCredentialsError):
        AlpacaPaperClient(env={SECRET_ENV_VAR: FAKE_SECRET})
    with pytest.raises(SystemExit) as excinfo:
        paper_cli_main(["positions"])
    assert KEY_ENV_VAR in str(excinfo.value)
    assert called == []


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://api.alpaca.markets",
        "https://api.alpaca.markets/v2",
        "http://api.alpaca.markets",
        "http://paper-api.alpaca.markets",
        "https://paper-api.alpaca.markets:8443",
        "https://paper-api.alpaca.markets/v2",
        "https://user:pass@paper-api.alpaca.markets",
        "https://paper-api.alpaca.markets?key=abc",
        "https://evil.example.com",
        "",
    ],
)
def test_live_and_non_paper_trading_hosts_are_rejected(bad_url):
    with pytest.raises(LiveHostRejectedError):
        validate_trading_url(bad_url)
    with pytest.raises(LiveHostRejectedError):
        validate_trading_url(bad_url, allow_loopback_test_server=True)
    with pytest.raises(LiveHostRejectedError):
        AlpacaPaperClient(
            trading_url=bad_url,
            env={KEY_ENV_VAR: FAKE_KEY, SECRET_ENV_VAR: FAKE_SECRET},
        )
    assert validate_trading_url(PAPER_TRADING_URL) == PAPER_TRADING_URL
    with pytest.raises(SystemExit) as excinfo:
        paper_cli_main(["--trading-url", "https://api.alpaca.markets", "positions"])
    assert "rejected trading host" in str(excinfo.value)


def test_paper_package_imports_causal_engine_only_and_contains_no_secrets():
    paper_files = sorted(Path("paper").glob("*.py"))
    assert paper_files
    imported_modules: set[str] = set()
    for path in paper_files:
        text = path.read_text(encoding="utf-8")
        assert "api.alpaca.markets" not in text or "paper-api.alpaca.markets" in text
        assert FAKE_KEY not in text and FAKE_SECRET not in text
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
    assert "engine.backtest" in imported_modules
    assert "engine.legacy" not in imported_modules
    assert "alpaca_validate" not in imported_modules


def test_paper_signals_refuse_yahoo_or_mixed_tapes_and_match_causal_engine():
    yahoo_bars = load_bars()
    with pytest.raises(ValueError, match="IEX tape"):
        validate_paper_bars(yahoo_bars)
    with pytest.raises(ValueError, match="IEX tape"):
        causal_signals_from_bars(yahoo_bars, symbol="NVDA")

    iex_bars = _synthetic_iex_day()
    mixed = pd.concat([yahoo_bars.head(2), iex_bars.head(2)], ignore_index=True)
    with pytest.raises(ValueError, match="mixed snapshots"):
        validate_paper_bars(mixed)

    trades = run_corrected(iex_bars, rules=LOCKED_PAPER_RULES)
    signals = causal_signals_from_bars(iex_bars, symbol="NVDA")
    assert len(signals) == len(trades) == 1
    sig = signals[0]
    assert sig.side == trades.iloc[0]["side"] == "long"
    assert sig.order_side == "buy"
    assert sig.intended_entry == pytest.approx(float(trades.iloc[0]["entry"]))
    assert sig.feed == "iex"
    assert sig.role == "not official"
    assert sig.engine_function == "engine.backtest.run"
    assert sig.signal_bar is not None
    assert sig.signal_bar["feed"] == "iex"
    assert sig.signal_bar["snapshot_sha256"] == sig.dataset_sha256
    assert sig.signal_bar["close"] == pytest.approx(float(iex_bars.iloc[sig.signal_idx]["close"]))
    assert sig.rules == {
        "stop": STOP,
        "target": TARGET,
        "hold": HOLD_BARS,
        "threshold": THRESH_FLOOR,
        "cap_multiple": CAP_MULTIPLE,
        "cap_mode": CAP_EXPANDING,
    }

    # Prefix ending exactly on the signal bar emits a causal live signal.
    at_signal = iex_bars.iloc[: sig.signal_idx + 1].copy()
    at_signal.index += 250
    live_sig = latest_bar_signal(at_signal, symbol="NVDA", intended_entry=sig.intended_entry)
    assert live_sig is not None
    assert live_sig.side == sig.side
    assert live_sig.signal_idx == sig.signal_idx
    assert live_sig.engine_function == "engine.backtest.entry_signal"
    assert live_sig.signal_bar is not None
    assert live_sig.signal_bar["ts"] == live_sig.signal_timestamp
    assert latest_bar_signal(at_signal, symbol="NVDA", blackout={sig.date}) is None
    for bad_entry in (0.0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="intended_entry"):
            latest_bar_signal(at_signal, symbol="NVDA", intended_entry=bad_entry)

    # If a signal bar already opened a position that has not exited yet, a subsequent bar must not double-enter.
    still_open = _synthetic_iex_day(n=30, signal_bar=24)
    # Remove target hit on bar 25 so the trade remains open through bar 26 while bar 26 also surges.
    still_open.loc[25, ["open", "high", "low", "close"]] = [101.25, 101.3, 101.2, 101.25]
    still_open.loc[26, ["open", "high", "low", "close", "volume", "vol_raw"]] = [
        101.25, 102.6, 101.2, 102.5, 8000.0, 8000.0
    ]
    assert latest_bar_signal(still_open.iloc[:27].copy(), symbol="NVDA") is None


def test_paper_order_positions_cancel_reconciliation_and_secret_redaction(tmp_path: Path):
    state = _FakePaperState()
    server, base_url = _start_fake_paper_server(state)
    try:
        env = {KEY_ENV_VAR: FAKE_KEY, SECRET_ENV_VAR: FAKE_SECRET}
        client = AlpacaPaperClient(
            trading_url=base_url,
            data_url=base_url,
            allow_loopback_test_server=True,
            env=env,
        )
        assert FAKE_KEY not in repr(client)
        assert FAKE_SECRET not in repr(client)

        fetched = client.fetch_iex_bars("NVDA", "2026-11-02", "2026-11-02")
        assert len(fetched) == 2
        assert fetched["feed"].unique().tolist() == ["iex"]
        assert state.requests[-1]["query"]["feed"] == ["iex"]

        iex_bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(iex_bars, symbol="NVDA")[0]
        session = PaperSession(client, log_dir=tmp_path)

        order = session.submit_signal(signal, qty=3)
        assert order["symbol"] == "NVDA"
        assert order["side"] == "buy"
        assert order["qty"] == "3"

        tampered = PaperSignal(
            **{**signal.__dict__, "rules": {**signal.rules, "stop": STOP * 2}}
        )
        with pytest.raises(ValueError, match="locked engine rule constants"):
            session.submit_signal(tampered, qty=1)

        with pytest.raises(ValueError, match="order_id"):
            client.cancel_order("../positions")

        positions = session.list_positions()
        assert len(positions) == 1 and positions[0]["symbol"] == "NVDA"

        reconciled = session.reconcile_order(signal, order["id"])
        assert reconciled.order_id == order["id"]
        assert reconciled.signal_timestamp == signal.signal_timestamp
        assert reconciled.side == "long"
        assert reconciled.intended_entry == pytest.approx(signal.intended_entry)
        assert reconciled.actual_fill_price == pytest.approx(101.55)
        assert reconciled.actual_qty == pytest.approx(3.0)
        assert reconciled.status == "filled"
        assert reconciled.feed == "iex"
        assert reconciled.dataset_sha256 == signal.dataset_sha256
        assert reconciled.price_diff == pytest.approx(round(101.55 - signal.intended_entry, 6))
        assert reconciled.role == "not official"

        canceled = session.cancel_order(order["id"])
        assert canceled["id"] == order["id"]
        assert canceled["status"] == "canceled"

        state.orders["paper-open-1"] = {"id": "paper-open-1", "symbol": "NVDA", "status": "new"}
        open_orders = session.list_orders(status="open")
        assert [o["id"] for o in open_orders] == ["paper-open-1"]
        canceled_all = session.cancel_all_orders()
        assert len(canceled_all) == 1
        assert state.orders["paper-open-1"]["status"] == "canceled"

        events_text = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
        recon_text = (tmp_path / "reconciliation.jsonl").read_text(encoding="utf-8")
        recon_csv = (tmp_path / "reconciliation.csv").read_text(encoding="utf-8")
        for blob in (events_text, recon_text, recon_csv):
            assert FAKE_KEY not in blob
            assert FAKE_SECRET not in blob

        events = [json.loads(line) for line in events_text.splitlines()]
        submitted_event = next(ev for ev in events if ev["event"] == "paper_order_submitted")
        assert submitted_event["engine_function"].startswith("engine.backtest")
        assert submitted_event["role"] == "not official"
        assert submitted_event["rules"] == {
            "stop": STOP,
            "target": TARGET,
            "hold": HOLD_BARS,
            "threshold": THRESH_FLOOR,
            "cap_multiple": CAP_MULTIPLE,
            "cap_mode": CAP_EXPANDING,
        }

        # Even if the upstream broker echoes secrets inside an error response, the raised error redacts them.
        state.echo_secret_on_500 = True
        with pytest.raises(RuntimeError) as err:
            client.list_positions()
        assert FAKE_KEY not in str(err.value)
        assert FAKE_SECRET not in str(err.value)
        assert "[REDACTED]" in str(err.value)
    finally:
        server.shutdown()
        server.server_close()


def test_paper_client_and_reconciliation_input_validation(tmp_path: Path):
    env = {KEY_ENV_VAR: FAKE_KEY, SECRET_ENV_VAR: FAKE_SECRET}
    for bad_timeout in (0, -5.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="timeout"):
            AlpacaPaperClient(env=env, timeout=bad_timeout)

    client = AlpacaPaperClient(env=env)
    with pytest.raises(ValueError, match="limit_price is only valid"):
        client.submit_order(symbol="NVDA", side="buy", qty=1, order_type="market", limit_price=100.0)
    with pytest.raises(ValueError, match="valid calendar"):
        client.fetch_iex_bars("NVDA", "2026-02-30", "2026-03-01")
    with pytest.raises(ValueError, match="must not be after"):
        client.fetch_iex_bars("NVDA", "2026-11-05", "2026-11-02")
    with pytest.raises(ValueError, match="status"):
        client.list_orders(status="pending")
    with pytest.raises(ValueError, match="limit"):
        client.list_orders(limit=0)

    iex_bars = _synthetic_iex_day()
    sig = causal_signals_from_bars(iex_bars, symbol="NVDA")[0]
    from paper.reconcile import PaperAuditStore, build_reconciliation_row

    with pytest.raises(ValueError, match="finite"):
        build_reconciliation_row(sig, {"id": "ord-1", "filled_avg_price": "nan", "filled_qty": "1"})

    # Empty pre-existing CSV file still gets its header row.
    csv_path = tmp_path / "reconciliation.csv"
    csv_path.write_text("", encoding="utf-8")
    store = PaperAuditStore(log_dir=tmp_path)
    row = build_reconciliation_row(sig, {"id": "ord-2", "filled_avg_price": "101.2", "filled_qty": "1", "status": "filled"})
    store.record_reconciliation(row)
    lines = csv_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and "order_id" in lines[0] and "ord-2" in lines[1]

    session = PaperSession(client, log_dir=tmp_path)
    bad_side = PaperSignal(**{**sig.__dict__, "order_side": "sell"})
    with pytest.raises(ValueError, match="inconsistent signal side"):
        session.submit_signal(bad_side, qty=1)
    with pytest.raises(ValueError, match="inconsistent signal side"):
        session.reconcile_order(bad_side, "ord-2")
    blank_sha = PaperSignal(**{**sig.__dict__, "dataset_sha256": "   "})
    with pytest.raises(ValueError, match="dataset_sha256"):
        session.submit_signal(blank_sha, qty=1)

    with pytest.raises(ValueError, match="symbol"):
        build_reconciliation_row(sig, {"id": "ord-3", "symbol": "AAPL", "side": "buy", "filled_avg_price": "101.0", "filled_qty": "1"})
    with pytest.raises(ValueError, match="side"):
        build_reconciliation_row(sig, {"id": "ord-3", "symbol": "NVDA", "side": "sell", "filled_avg_price": "101.0", "filled_qty": "1"})
    with pytest.raises(ValueError, match="filled_avg_price"):
        build_reconciliation_row(sig, {"id": "ord-3", "symbol": "NVDA", "side": "buy", "filled_avg_price": "0", "filled_qty": "1"})
    with pytest.raises(ValueError, match="filled_qty"):
        build_reconciliation_row(sig, {"id": "ord-3", "symbol": "NVDA", "side": "buy", "filled_avg_price": "101.0", "filled_qty": "-1"})
    with pytest.raises(ValueError, match="limit_price"):
        client.submit_order(symbol="NVDA", side="buy", qty=1, order_type="limit", limit_price="101.5")
    with pytest.raises(ValueError, match="client_order_id"):
        session.submit_signal(sig, qty=1, client_order_id="bad id with space")


def test_paper_client_guards_bad_json_transport_errors_and_pagination_loops(tmp_path: Path):
    env = {KEY_ENV_VAR: FAKE_KEY, SECRET_ENV_VAR: FAKE_SECRET}

    class _FakeResponse:
        def __init__(self, status_code: int, text: str, json_payload=None):
            self.status_code = status_code
            self.text = text
            self.content = text.encode("utf-8")
            self._json = json_payload

        def json(self):
            if self._json is None:
                raise ValueError("not json")
            return self._json

    class _FakeSession:
        def __init__(self, handler):
            self._handler = handler

        def request(self, *args, **kwargs):
            return self._handler(*args, **kwargs)

    # Invalid JSON 200 response still redacts secrets.
    bad_json_client = AlpacaPaperClient(
        env=env,
        session=_FakeSession(lambda *a, **k: _FakeResponse(200, f"<html>{FAKE_KEY} {FAKE_SECRET}</html>")),
    )
    with pytest.raises(RuntimeError, match="invalid JSON") as exc_json:
        bad_json_client.list_positions()
    assert FAKE_KEY not in str(exc_json.value)
    assert FAKE_SECRET not in str(exc_json.value)
    assert "[REDACTED]" in str(exc_json.value)

    # Transport RequestException also redacts secrets.
    def _raise_transport(*args, **kwargs):
        raise requests.ConnectionError(f"failed with {FAKE_SECRET}")

    transport_client = AlpacaPaperClient(env=env, session=_FakeSession(_raise_transport))
    with pytest.raises(RuntimeError, match="HTTP request failed") as exc_net:
        transport_client.list_positions()
    assert FAKE_SECRET not in str(exc_net.value)
    assert "[REDACTED]" in str(exc_net.value)

    # Repeated next_page_token raises instead of looping forever.
    loop_payload = {
        "bars": {"NVDA": [{"t": "2026-11-02T14:30:00Z", "o": 100.0, "h": 100.5, "l": 99.8, "c": 100.2, "v": 1500}]},
        "next_page_token": "stuck-token",
    }
    loop_client = AlpacaPaperClient(
        env=env,
        session=_FakeSession(lambda *a, **k: _FakeResponse(200, json.dumps(loop_payload), loop_payload)),
    )
    with pytest.raises(RuntimeError, match="repeated next_page_token"):
        loop_client.fetch_iex_bars("NVDA", "2026-11-02", "2026-11-02")

    # Missing required IEX bar columns raises ValueError.
    missing_payload = {
        "bars": {"NVDA": [{"t": "2026-11-02T14:30:00Z", "o": 100.0, "c": 100.2}]},
        "next_page_token": None,
    }
    missing_client = AlpacaPaperClient(
        env=env,
        session=_FakeSession(lambda *a, **k: _FakeResponse(200, json.dumps(missing_payload), missing_payload)),
    )
    with pytest.raises(ValueError, match="missing required fields"):
        missing_client.fetch_iex_bars("NVDA", "2026-11-02", "2026-11-02")

    # Valid client_order_id is forwarded and audited.
    state = _FakePaperState()
    server, base_url = _start_fake_paper_server(state)
    try:
        client = AlpacaPaperClient(
            trading_url=base_url,
            data_url=base_url,
            allow_loopback_test_server=True,
            env=env,
        )
        iex_bars = _synthetic_iex_day()
        sig = causal_signals_from_bars(iex_bars, symbol="NVDA")[0]
        session = PaperSession(client, log_dir=tmp_path / "coid_audit")
        order = session.submit_signal(sig, qty=2, client_order_id="paper-coid-001")
        assert order["symbol"] == "NVDA"
        post_reqs = [req for req in state.requests if req["method"] == "POST"]
        assert post_reqs[-1]["body"]["client_order_id"] == "paper-coid-001"
    finally:
        server.shutdown()
        server.server_close()
