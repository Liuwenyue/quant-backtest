"""Acceptance checks for Section 14 (gated live trading and risk operations)."""

from __future__ import annotations

import ast
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import pytest
import requests

from engine.breaker import CircuitBreaker
from engine.constants import (
    CAP_MULTIPLE,
    HOLD_BARS,
    ORIGINAL_BLACKOUT,
    STOP,
    TARGET,
    THRESH_FLOOR,
)
from engine.data import TRADES_BLACKOUT, TRADES_NO_BLACKOUT, load_bars, load_trades
from engine.legacy import run_close_stops
from live.__main__ import main as live_cli_main
from live.broker import (
    LIVE_TRADING_URL,
    AlpacaLiveClient,
    LiveTradingHostError,
    validate_live_trading_url,
)
from live.reconcile import build_live_reconciliation_row
from live.risk import (
    KillSwitch,
    LiveConfirmation,
    LiveGateError,
    PositionLimits,
    PrecommittedBreakerRecord,
    parse_live_confirmation,
    resolve_live_breaker,
)
from live.runner import LiveSession
from paper.broker import (
    KEY_ENV_VAR,
    PAPER_TRADING_URL,
    SECRET_ENV_VAR,
    AlpacaPaperClient,
    MissingCredentialsError,
)
from paper.runner import PaperSession
from paper.signals import causal_signals_from_bars, validate_paper_bars

FAKE_LIVE_KEY = "AK_FAKE_LIVE_KEY_1122334455"
FAKE_LIVE_SECRET = "SK_FAKE_LIVE_SECRET_ZZYYXX998877"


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
                "snapshot_sha256": "iex_live_sha256_001",
                "snapshot_timestamp": times[-1].tz_convert("UTC").isoformat(),
            }
        )
    return pd.DataFrame(rows)


def _precommitted_limits(*, max_shares: float = 10, max_notional: float = 2000.0) -> PositionLimits:
    return PositionLimits(
        max_shares=max_shares,
        max_notional=max_notional,
        record_id="precommit-risk-record-001",
        precommitted_before_session=True,
        independent_of_bundled_window=True,
    )


def _confirmation_for(signal, qty: float, *, operator: str = "ops-user") -> LiveConfirmation:
    return LiveConfirmation(
        live=True,
        typed_symbol=signal.symbol,
        symbol=signal.symbol,
        side=signal.order_side,
        qty=qty,
        confirmed_at="2026-12-19T14:30:00Z",
        operator=operator,
    )


class _FakeLiveState:
    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.positions: list[dict] = []
        self.requests: list[dict] = []
        self._counter = 0
        self.echo_secret_on_500 = False

    def next_order_id(self) -> str:
        self._counter += 1
        return f"live-ord-{self._counter:04d}"


def _start_fake_live_server(state: _FakeLiveState):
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

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if not length:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            state.requests.append({"method": "GET", "path": parsed.path})
            if state.echo_secret_on_500:
                self._send(500, {"error": f"leaked {FAKE_LIVE_KEY} / {FAKE_LIVE_SECRET}"})
                return
            if parsed.path == "/v2/positions":
                self._send(200, state.positions)
                return
            if parsed.path == "/v2/orders":
                self._send(200, list(state.orders.values()))
                return
            if parsed.path.startswith("/v2/orders/"):
                order_id = parsed.path.split("/")[-1]
                order = state.orders.get(order_id)
                if order is None:
                    self._send(404, {"message": "not found"})
                    return
                self._send(200, order)
                return
            self._send(404, {"message": "unknown path"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            body = self._read_json()
            state.requests.append({"method": "POST", "path": parsed.path, "body": body})
            if parsed.path == "/v2/orders":
                order_id = state.next_order_id()
                order = {
                    "id": order_id,
                    "symbol": body["symbol"],
                    "side": body["side"],
                    "qty": body["qty"],
                    "type": body["type"],
                    "time_in_force": body["time_in_force"],
                    "status": "filled",
                    "filled_qty": body["qty"],
                    "filled_avg_price": "101.62",
                }
                state.orders[order_id] = order
                self._send(200, order)
                return
            self._send(404, {"message": "unknown path"})

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            state.requests.append({"method": "DELETE", "path": parsed.path})
            if parsed.path == "/v2/orders":
                canceled = []
                for order in state.orders.values():
                    order["status"] = "canceled"
                    canceled.append({"id": order["id"], "status": "canceled"})
                self._send(200, canceled)
                return
            if parsed.path.startswith("/v2/orders/"):
                order_id = parsed.path.split("/")[-1]
                order = state.orders.get(order_id)
                if order is None:
                    self._send(404, {"message": "not found"})
                    return
                order["status"] = "canceled"
                self._send(200, order)
                return
            self._send(404, {"message": "unknown path"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    return server, url


def _make_client(url: str) -> AlpacaLiveClient:
    return AlpacaLiveClient(
        trading_url=url,
        data_url=url,
        allow_loopback_test_server=True,
        env={KEY_ENV_VAR: FAKE_LIVE_KEY, SECRET_ENV_VAR: FAKE_LIVE_SECRET},
    )


def test_live_host_validation_and_missing_env_credentials_block_http(monkeypatch):
    called = []

    def _boom(*args, **kwargs):
        called.append((args, kwargs))
        raise AssertionError("HTTP must not be called when env credentials are missing")

    monkeypatch.setattr(requests.Session, "request", _boom)
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    monkeypatch.delenv(SECRET_ENV_VAR, raising=False)
    with pytest.raises(MissingCredentialsError):
        AlpacaLiveClient()
    with pytest.raises(SystemExit):
        live_cli_main(["positions"])
    assert called == []

    assert validate_live_trading_url(LIVE_TRADING_URL) == LIVE_TRADING_URL
    with pytest.raises(LiveTradingHostError):
        validate_live_trading_url(PAPER_TRADING_URL)
    with pytest.raises(LiveTradingHostError):
        validate_live_trading_url("http://api.alpaca.markets")
    with pytest.raises(LiveTradingHostError):
        validate_live_trading_url("https://api.alpaca.markets/v2")


def test_paper_path_and_shell_payload_cannot_submit_live_order(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        paper_client = AlpacaPaperClient(
            trading_url=url,
            data_url=url,
            allow_loopback_test_server=True,
            env={KEY_ENV_VAR: FAKE_LIVE_KEY, SECRET_ENV_VAR: FAKE_LIVE_SECRET},
        )
        with pytest.raises(LiveGateError):
            LiveSession(paper_client, position_limits=_precommitted_limits(), log_dir=tmp_path)

        assert not hasattr(PaperSession, "submit_live_order")

        client = _make_client(url)
        session = LiveSession(client, position_limits=_precommitted_limits(), log_dir=tmp_path)
        shell_payload = {
            "desk": "live",
            "checked": True,
            "symbol": "NVDA",
            "quantity": 1,
            "orderType": "market",
        }
        with pytest.raises(LiveGateError):
            session.submit_signal(signal, qty=1, confirmation=shell_payload)
        with pytest.raises(LiveGateError):
            parse_live_confirmation(shell_payload)
        assert state.requests == []
    finally:
        server.shutdown()
        server.server_close()


def test_live_order_requires_typed_symbol_live_flag_and_binding(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        client = _make_client(url)
        session = LiveSession(client, position_limits=_precommitted_limits(), log_dir=tmp_path)

        bad_confirmations = [
            None,
            LiveConfirmation(
                live=False,
                typed_symbol="NVDA",
                symbol="NVDA",
                side=signal.order_side,
                qty=2,
                confirmed_at="2026-12-19T14:30:00Z",
            ),
            LiveConfirmation(
                live=True,
                typed_symbol="AAPL",
                symbol="NVDA",
                side=signal.order_side,
                qty=2,
                confirmed_at="2026-12-19T14:30:00Z",
            ),
            LiveConfirmation(
                live=True,
                typed_symbol="",
                symbol="NVDA",
                side=signal.order_side,
                qty=2,
                confirmed_at="2026-12-19T14:30:00Z",
            ),
            LiveConfirmation(
                live=True,
                typed_symbol="NVDA",
                symbol="NVDA",
                side="sell" if signal.order_side == "buy" else "buy",
                qty=2,
                confirmed_at="2026-12-19T14:30:00Z",
            ),
            LiveConfirmation(
                live=True,
                typed_symbol="NVDA",
                symbol="NVDA",
                side=signal.order_side,
                qty=3,
                confirmed_at="2026-12-19T14:30:00Z",
            ),
            LiveConfirmation(
                live=True,
                typed_symbol="NVDA",
                symbol="NVDA",
                side=signal.order_side,
                qty=2,
                confirmed_at="2026-12-19T14:30:00",
            ),
            {
                "live": True,
                "typed_symbol": "NVDA",
                "symbol": "NVDA",
                "side": signal.order_side,
                "qty": 2,
                "confirmed_at": "2026-12-19T14:30:00Z",
                "api_key": FAKE_LIVE_KEY,
            },
            {
                "live": True,
                "typed_symbol": "NVDA",
                "symbol": "NVDA",
                "side": signal.order_side,
                "qty": 2,
                "confirmed_at": "2026-12-19T14:30:00Z",
                "unexpected_extra": "blocked",
            },
        ]
        for bad in bad_confirmations:
            with pytest.raises(LiveGateError):
                session.submit_signal(signal, qty=2, confirmation=bad)
        assert state.requests == []
    finally:
        server.shutdown()
        server.server_close()


def test_position_limits_fail_closed_and_block_share_and_notional_breaches(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        client = _make_client(url)

        no_limits = LiveSession(client, position_limits=None, log_dir=tmp_path / "none")
        with pytest.raises(LiveGateError, match="missing"):
            no_limits.submit_signal(signal, qty=1, confirmation=_confirmation_for(signal, 1))
        assert state.requests == []

        with pytest.raises(LiveGateError, match="19-day window"):
            LiveSession(
                client,
                position_limits=PositionLimits(
                    max_shares=10,
                    max_notional=2000.0,
                    record_id="bad-provenance",
                    precommitted_before_session=True,
                    independent_of_bundled_window=False,
                ),
                log_dir=tmp_path / "bad_prov",
            )

        strict_session = LiveSession(
            client,
            position_limits=_precommitted_limits(max_shares=5, max_notional=450.0),
            log_dir=tmp_path / "strict",
        )
        with pytest.raises(LiveGateError, match="max_shares"):
            strict_session.submit_signal(signal, qty=6, confirmation=_confirmation_for(signal, 6))
        with pytest.raises(LiveGateError, match="max_notional"):
            strict_session.submit_signal(signal, qty=5, confirmation=_confirmation_for(signal, 5))
        assert state.requests == []

        # Existing position pushes projected shares past max_shares before POST /v2/orders.
        state.positions = [{"symbol": "NVDA", "qty": "4", "side": "long"}]
        projected_session = LiveSession(
            client,
            position_limits=_precommitted_limits(max_shares=5, max_notional=2000.0),
            log_dir=tmp_path / "projected",
        )
        with pytest.raises(LiveGateError, match="max_shares"):
            projected_session.submit_signal(signal, qty=2, confirmation=_confirmation_for(signal, 2))
        assert [req["path"] for req in state.requests] == ["/v2/orders", "/v2/positions"]
    finally:
        server.shutdown()
        server.server_close()


def test_manual_halt_cancels_open_orders_latches_and_requires_logged_clear(tmp_path):
    state = _FakeLiveState()
    state.orders["live-open-1"] = {"id": "live-open-1", "symbol": "NVDA", "status": "new"}
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        client = _make_client(url)
        log_dir = tmp_path / "halt_logs"
        session = LiveSession(client, position_limits=_precommitted_limits(), log_dir=log_dir)

        # Automatic breakers default off with unset limits and never invent thresholds.
        assert session.breaker == CircuitBreaker()
        assert session.breaker.daily_loss_enabled is False
        assert session.breaker.daily_loss_limit is None
        assert session.breaker.consecutive_stop_enabled is False
        assert session.breaker.consecutive_stop_limit is None

        with pytest.raises(ValueError):
            resolve_live_breaker(
                PrecommittedBreakerRecord(
                    breaker=CircuitBreaker(daily_loss_enabled=True, daily_loss_limit=None),
                    record_id="r1",
                    independent_of_bundled_window=True,
                )
            )
        with pytest.raises(LiveGateError):
            resolve_live_breaker(
                PrecommittedBreakerRecord(
                    breaker=CircuitBreaker(daily_loss_enabled=True, daily_loss_limit=0.02),
                    record_id="r2",
                    independent_of_bundled_window=False,
                )
            )

        halted = session.manual_halt(operator="risk-ops", reason="unexpected spread spike")
        assert halted["halted"] is True
        assert halted["canceled_count"] == 1
        assert state.orders["live-open-1"]["status"] == "canceled"

        before_count = len(state.requests)
        with pytest.raises(LiveGateError, match="kill-switch"):
            session.submit_signal(signal, qty=2, confirmation=_confirmation_for(signal, 2))
        assert len(state.requests) == before_count

        # Latch persists across a new LiveSession pointing at the same log_dir.
        restarted = LiveSession(client, position_limits=_precommitted_limits(), log_dir=log_dir)
        assert restarted.kill_switch.is_halted is True
        with pytest.raises(LiveGateError, match="kill-switch"):
            restarted.submit_signal(signal, qty=2, confirmation=_confirmation_for(signal, 2))

        cleared = restarted.clear_halt(operator="risk-ops", reason="venue verified healthy")
        assert cleared.halted is False
        order = restarted.submit_signal(signal, qty=2, confirmation=_confirmation_for(signal, 2))
        assert order["symbol"] == "NVDA"

        events = [
            json.loads(line)
            for line in (log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        event_names = [row["event"] for row in events]
        assert "live_manual_halt" in event_names
        assert "live_order_blocked_halt" in event_names
        assert "live_halt_cleared" in event_names
        assert "live_order_submitted" in event_names
    finally:
        server.shutdown()
        server.server_close()


def test_live_order_stores_signal_bar_reconciliation_and_redacts_secrets(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        client = _make_client(url)
        log_dir = tmp_path / "live_audit"
        session = LiveSession(client, position_limits=_precommitted_limits(), log_dir=log_dir)
        conf = _confirmation_for(signal, 2, operator=f"ops-{FAKE_LIVE_KEY}")

        order = session.submit_signal(signal, qty=2, confirmation=conf)
        row = session.reconcile_order(signal, order["id"], confirmation=conf)

        assert row.live is True
        assert row.confirmed_at == "2026-12-19T14:30:00Z"
        assert row.typed_symbol == "NVDA"
        assert row.intended_entry == pytest.approx(signal.intended_entry)
        assert row.actual_fill_price == pytest.approx(101.62)
        assert row.actual_qty == pytest.approx(2.0)
        assert row.price_diff == pytest.approx(round(101.62 - signal.intended_entry, 6))
        assert row.feed == "iex"
        assert row.dataset_sha256 == "iex_live_sha256_001"
        assert row.role == "not official"
        assert set(row.signal_bar) == {
            "ts",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "feed",
            "snapshot_sha256",
        }

        bar_lines = [
            json.loads(line)
            for line in (log_dir / "signal_bars.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert len(bar_lines) == 1
        assert bar_lines[0]["order_id"] == order["id"]
        assert bar_lines[0]["live"] is True
        assert bar_lines[0]["snapshot_sha256"] == "iex_live_sha256_001"
        assert bar_lines[0]["feed"] == "iex"

        # Signal without signal_bar is refused before any HTTP request.
        missing_bar_signal = replace(signal, signal_bar=None)
        with pytest.raises(LiveGateError, match="signal_bar"):
            session.submit_signal(missing_bar_signal, qty=1, confirmation=_confirmation_for(signal, 1))

        # Error redaction removes secret values from raised errors.
        state.echo_secret_on_500 = True
        with pytest.raises(RuntimeError) as exc_info:
            client.list_positions()
        assert FAKE_LIVE_KEY not in str(exc_info.value)
        assert FAKE_LIVE_SECRET not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)
        assert FAKE_LIVE_KEY not in repr(client)
        assert FAKE_LIVE_SECRET not in repr(client)

        # No secret ever appears in any local log file.
        for path in log_dir.glob("*"):
            text = path.read_text(encoding="utf-8")
            assert FAKE_LIVE_KEY not in text
            assert FAKE_LIVE_SECRET not in text
    finally:
        server.shutdown()
        server.server_close()


def test_precommitted_automatic_breaker_and_direct_client_gate(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        client = _make_client(url)

        # Direct AlpacaLiveClient.submit_order also refuses missing confirmation.
        with pytest.raises(LiveGateError):
            client.submit_order(symbol="NVDA", side="buy", qty=1, confirmation=None)
        assert state.requests == []

        record = PrecommittedBreakerRecord(
            breaker=CircuitBreaker(consecutive_stop_enabled=True, consecutive_stop_limit=2),
            record_id="precommit-breaker-001",
            independent_of_bundled_window=True,
        )
        session = LiveSession(
            client,
            position_limits=_precommitted_limits(),
            breaker_record=record,
            log_dir=tmp_path / "breaker_logs",
        )
        session.record_realized_exit(signal.date, "stop", -0.0056)
        session.record_realized_exit(signal.date, "gap_stop", -0.0061)
        with pytest.raises(LiveGateError, match="circuit breaker"):
            session.submit_signal(signal, qty=1, confirmation=_confirmation_for(signal, 1))
        assert state.requests == []
    finally:
        server.shutdown()
        server.server_close()


def test_mixed_yahoo_and_iex_bars_rejected_and_official_baseline_unchanged():
    yahoo_bars = load_bars()
    iex_bars = _synthetic_iex_day()
    mixed = pd.concat([iex_bars.iloc[:5], yahoo_bars.iloc[:5]], ignore_index=True)
    with pytest.raises(ValueError):
        validate_paper_bars(mixed)

    # Live package never imports engine.legacy or modifies locked constants.
    for path in Path("live").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("engine.legacy")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("engine.legacy")

    assert (STOP, TARGET, HOLD_BARS, THRESH_FLOOR, CAP_MULTIPLE) == (0.005, 0.01, 15, 0.004, 5)
    no_bo = run_close_stops(yahoo_bars)
    expected_no_bo = load_trades(TRADES_NO_BLACKOUT)
    assert len(no_bo) == 56
    assert no_bo["net_pct"].sum() == pytest.approx(expected_no_bo["net_pct"].sum(), abs=1e-9)
    bo = run_close_stops(yahoo_bars, set(ORIGINAL_BLACKOUT))
    expected_bo = load_trades(TRADES_BLACKOUT)
    assert len(bo) == 38
    assert bo["net_pct"].sum() == pytest.approx(expected_bo["net_pct"].sum(), abs=1e-9)


def test_kill_switch_reloads_external_halt_and_corrupt_state_fails_closed(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        client = _make_client(url)
        log_dir = tmp_path / "xproc_halt"
        running_session = LiveSession(client, position_limits=_precommitted_limits(), log_dir=log_dir)
        assert running_session.kill_switch.is_halted is False

        # Another process engages the kill-switch via the shared state file.
        external_switch = KillSwitch(log_dir / "kill_switch.json")
        external_switch.engage(operator="cli-ops", reason="external emergency halt")

        assert running_session.kill_switch.is_halted is True
        with pytest.raises(LiveGateError, match="kill-switch"):
            running_session.submit_signal(signal, qty=1, confirmation=_confirmation_for(signal, 1))
        assert state.requests == []

        # Corrupt state file fails closed instead of silently allowing live orders.
        (log_dir / "kill_switch.json").write_text("{corrupt", encoding="utf-8")
        with pytest.raises(LiveGateError, match="corrupt"):
            running_session.submit_signal(signal, qty=1, confirmation=_confirmation_for(signal, 1))
        assert state.requests == []
    finally:
        server.shutdown()
        server.server_close()


def test_manual_halt_still_latches_and_audits_when_cancel_fails(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        client = _make_client(url)
        log_dir = tmp_path / "cancel_fail"
        session = LiveSession(client, position_limits=_precommitted_limits(), log_dir=log_dir)

        def _fail_cancel():
            raise RuntimeError(f"broker timeout with {FAKE_LIVE_KEY}")

        client.cancel_all_orders = _fail_cancel
        with pytest.raises(RuntimeError):
            session.manual_halt(operator="ops", reason="venue outage")

        # Latch stays engaged on disk even though cancel failed.
        assert session.kill_switch.is_halted is True
        events_text = (log_dir / "events.jsonl").read_text(encoding="utf-8")
        assert FAKE_LIVE_KEY not in events_text
        events = [json.loads(line) for line in events_text.splitlines()]
        assert any(ev["event"] == "live_manual_halt_cancel_failed" for ev in events)
    finally:
        server.shutdown()
        server.server_close()


def test_precommitted_breaker_state_persists_across_restarts_and_fails_closed_if_corrupt(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        client = _make_client(url)
        log_dir = tmp_path / "breaker_persist"
        record = PrecommittedBreakerRecord(
            breaker=CircuitBreaker(consecutive_stop_enabled=True, consecutive_stop_limit=2),
            record_id="precommit-breaker-persist-001",
            independent_of_bundled_window=True,
        )
        first = LiveSession(
            client,
            position_limits=_precommitted_limits(),
            breaker_record=record,
            log_dir=log_dir,
        )
        first.record_realized_exit(signal.date, "stop", -0.0056)
        first.record_realized_exit(signal.date, "gap_stop", -0.0061)

        # A restarted session inherits the persisted day-state and stays blocked.
        restarted = LiveSession(
            client,
            position_limits=_precommitted_limits(),
            breaker_record=record,
            log_dir=log_dir,
        )
        with pytest.raises(LiveGateError, match="circuit breaker"):
            restarted.submit_signal(signal, qty=1, confirmation=_confirmation_for(signal, 1))
        assert state.requests == []

        (log_dir / "day_states.json").write_text("not-json", encoding="utf-8")
        with pytest.raises(LiveGateError, match="corrupt"):
            restarted.submit_signal(signal, qty=1, confirmation=_confirmation_for(signal, 1))
        assert state.requests == []
    finally:
        server.shutdown()
        server.server_close()


def test_live_reconciliation_and_client_order_id_validation(tmp_path):
    state = _FakeLiveState()
    server, url = _start_fake_live_server(state)
    try:
        bars = _synthetic_iex_day()
        signal = causal_signals_from_bars(bars, symbol="NVDA")[0]
        conf = _confirmation_for(signal, 2)

        with pytest.raises(ValueError, match="symbol"):
            build_live_reconciliation_row(
                signal,
                {"id": "ord-1", "symbol": "AAPL", "side": "buy", "qty": "2", "filled_avg_price": "101.0", "filled_qty": "2"},
                conf,
            )
        with pytest.raises(ValueError, match="side"):
            build_live_reconciliation_row(
                signal,
                {"id": "ord-1", "symbol": "NVDA", "side": "sell", "qty": "2", "filled_avg_price": "101.0", "filled_qty": "2"},
                conf,
            )
        with pytest.raises(ValueError, match="qty"):
            build_live_reconciliation_row(
                signal,
                {"id": "ord-1", "symbol": "NVDA", "side": "buy", "qty": "5", "filled_avg_price": "101.0", "filled_qty": "5"},
                conf,
            )
        with pytest.raises(ValueError, match="filled_avg_price"):
            build_live_reconciliation_row(
                signal,
                {"id": "ord-1", "symbol": "NVDA", "side": "buy", "qty": "2", "filled_avg_price": "0", "filled_qty": "2"},
                conf,
            )
        with pytest.raises(ValueError, match="filled_qty"):
            build_live_reconciliation_row(
                signal,
                {"id": "ord-1", "symbol": "NVDA", "side": "buy", "qty": "2", "filled_avg_price": "101.0", "filled_qty": "-1"},
                conf,
            )

        client = _make_client(url)
        session = LiveSession(client, position_limits=_precommitted_limits(), log_dir=tmp_path)
        with pytest.raises(ValueError, match="client_order_id"):
            session.submit_signal(signal, qty=2, confirmation=conf, client_order_id="bad id with spaces")
        with pytest.raises(ValueError, match="limit_price"):
            client.submit_order(
                symbol="NVDA",
                side="buy",
                qty=2,
                confirmation=conf,
                order_type="limit",
                limit_price="100.5",
            )

        order = session.submit_signal(
            signal, qty=2, confirmation=conf, client_order_id="coid-001"
        )
        assert order["symbol"] == "NVDA"
        post_reqs = [req for req in state.requests if req["method"] == "POST"]
        assert post_reqs[-1]["body"]["client_order_id"] == "coid-001"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def mock_entry(tmp_path):
    from unittest.mock import Mock

    client = _make_client("http://127.0.0.1:1")
    client._request = Mock(side_effect=AssertionError("No HTTP in unit tests"))
    client.list_orders = Mock(return_value=[])
    client.list_positions = Mock(return_value=[])
    client.submit_order = Mock(return_value={"id": "one", "status": "new"})
    session = LiveSession(
        client,
        position_limits=_precommitted_limits(max_notional=1050),
        log_dir=tmp_path,
    )
    signal = causal_signals_from_bars(_synthetic_iex_day(), symbol="NVDA")[0]

    def send(qty, instance=session, **kwargs):
        return instance.submit_signal(
            signal, qty=qty, confirmation=_confirmation_for(signal, qty), **kwargs
        )

    return session, client, send


def test_pending_concurrent_and_released(mock_entry, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    session, client, send = mock_entry
    second = LiveSession(
        client, position_limits=session.position_limits, log_dir=tmp_path
    )
    order = {
        "id": "one", "symbol": "NVDA", "side": "buy", "qty": "6", "filled_qty": "0", "status": "new"
    }
    client.get_order = Mock(return_value=order)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(send, 6, s) for s in (session, second)]
    assert client.submit_order.call_count == 1
    assert sum(isinstance(f.exception(), LiveGateError) for f in futures) == 1
    order["status"] = "canceled"
    assert send(6)["status"] == "new"


def test_open_partial_and_opposing_orders(mock_entry):
    _session, client, send = mock_entry
    client.list_orders.return_value = [
        {
            "id": "one",
            "symbol": "NVDA",
            "side": "buy",
            "qty": "7",
            "filled_qty": "2",
            "status": "partially_filled",
        },
        {
            "id": "two", "symbol": "NVDA", "side": "sell", "qty": "6", "filled_qty": "0", "status": "new"
        },
    ]
    with pytest.raises(LiveGateError, match="max_shares"):
        send(6)
    assert send(5)["status"] == "new"


def test_limit_and_market_price_guard(mock_entry):
    session, client, send = mock_entry
    with pytest.raises(LiveGateError, match="max_notional"):
        send(10, order_type="limit", limit_price=110)
    session.market_buffer = 0.10
    with pytest.raises(LiveGateError, match="max_notional"):
        send(10)
    client.submit_order.assert_not_called()


def test_partial_halt_and_pending_cancel(mock_entry, tmp_path):
    session, client, _send = mock_entry
    client.cancel_all_orders = lambda: [
        {"id": "one", "status": 200},
        {"id": "two", "status": 500},
    ]
    client.list_orders.return_value = [{"id": "two", "status": "pending_cancel"}]
    with pytest.raises(LiveGateError, match="1 canceled"):
        session.manual_halt(operator="ops", reason="test")
    assert session.kill_switch.is_halted
    log = json.loads((tmp_path / "events.jsonl").read_text().splitlines()[-1])
    assert log["remaining_ids"] == ["two"] and log["canceled_count"] == 1


def test_ambiguous_submit_retains_reservation(mock_entry):
    from unittest.mock import Mock

    _session, client, send = mock_entry
    client.submit_order.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        send(6, client_order_id="unknown")
    client.order_by_client_id = Mock(
        return_value={
            "id": "one",
            "client_order_id": "unknown",
            "symbol": "NVDA",
            "side": "buy",
            "qty": "6",
            "filled_qty": "0",
            "status": "new",
        }
    )
    with pytest.raises(LiveGateError, match="max_shares"):
        send(6)
    assert client.submit_order.call_count == 1
