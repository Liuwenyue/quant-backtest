"""Tests for V15 rule freeze, forward OOS tracker, causal intents, and Alpaca Paper stop orders."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pandas as pd
import pytest

from engine.fangfangtu_context import prior_range
from engine.fangfangtu_expand import grid
from paper.broker import (
    KEY_ENV_VAR,
    SECRET_ENV_VAR,
    AlpacaPaperClient,
    LiveHostRejectedError,
    MissingCredentialsError,
)
from paper.fangfangtu_forward import (
    DEFAULT_CACHE_DIR,
    DEFAULT_RECENT_SHA,
    _load_research_anchor,
    completed_forward_sessions,
    evaluate_preregistered_gates,
    run_forward,
)
from paper.fangfangtu_freeze import (
    DEFAULT_FREEZE_PATH,
    FreezeViolationError,
    build_freeze_manifest,
    verify_freeze,
    write_freeze_manifest,
)
from paper.fangfangtu_v15 import (
    FangfangtuOrderIntent,
    FangfangtuPaperSession,
    evaluate_latest_v15_intent,
    inspect_session_intents,
)

FAKE_KEY = "PK_V15_TEST_KEY_0001"
FAKE_SECRET = "SK_V15_TEST_SECRET_9999"


def _flat_day(day: str) -> pd.DataFrame:
    idx = grid(day, day)[day]
    return pd.DataFrame(100.0, index=idx, columns=["open", "high", "low", "close"])


def test_freeze_manifest_integrity_and_tamper_detection(tmp_path: Path):
    locked = verify_freeze(DEFAULT_FREEZE_PATH)
    assert locked["primary_version"] == "V15"
    assert locked["partial_control"] == "V15.4"
    assert locked["research_end_date"] == "2026-12-17"

    copy_path = tmp_path / "v15_freeze.json"
    written = write_freeze_manifest(copy_path)
    assert written["freeze_sha256"] == locked["freeze_sha256"]
    with pytest.raises(FileExistsError):
        write_freeze_manifest(copy_path)

    # Tamper with an engine hash and re-seal self-hash -> must still fail against live engine.
    tampered = json.loads(copy_path.read_text(encoding="utf-8"))
    tampered["engine_source_sha256"]["fangfangtu_management.py"] = "0" * 64
    copy_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(FreezeViolationError, match="self-hash"):
        verify_freeze(copy_path)

    # Even if self-hash were recomputed, mismatch against live engine trips FreezeViolationError.
    tampered = build_freeze_manifest()
    tampered["risk_budget"] = 0.01
    from paper.fangfangtu_freeze import _canonical_sha256

    body = {k: v for k, v in tampered.items() if k != "freeze_sha256"}
    tampered["freeze_sha256"] = _canonical_sha256(body)
    copy_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(FreezeViolationError, match="risk budget"):
        verify_freeze(copy_path)


def test_completed_forward_sessions_enforces_cutoff_and_market_close():
    with pytest.raises(ValueError, match="strictly after"):
        completed_forward_sessions("2026-12-17", "2026-12-21")

    # Monday 2026-12-21 at 15:00 ET (20:00 UTC): market still open -> only 2026-12-18 closed.
    mid_day = datetime(2026, 12, 21, 20, 0, tzinfo=UTC)
    assert completed_forward_sessions("2026-12-18", "2026-12-21", now_utc=mid_day) == [
        "2026-12-18"
    ]
    # Monday 2026-12-21 at 16:10 ET (21:10 UTC): both closed.
    after_close = datetime(2026, 12, 21, 21, 10, tzinfo=UTC)
    assert completed_forward_sessions(
        "2026-12-18", "2026-12-21", now_utc=after_close
    ) == ["2026-12-18", "2026-12-21"]


def test_forward_runner_incremental_immutability_and_feed_isolation(tmp_path: Path):
    hashes = {}

    def fetcher(symbol, day, _snap_dir):
        sha = hashes.get((symbol, day), f"sha-{symbol}-{day}")
        return _flat_day(day), sha

    out = tmp_path / "fwd"
    m1 = run_forward(
        source="yahoo",
        start_date="2026-12-18",
        end_date="2026-12-18",
        out_dir=out,
        now_utc=datetime(2026, 12, 21, 21, 10, tzinfo=UTC),
        fetcher=fetcher,
    )
    assert m1["audit_verified"] is True
    assert m1["dates"] == ["2026-12-18"]
    assert m1["gates"]["status"] == "accumulating"

    # Append second unseen trading day cleanly.
    m2 = run_forward(
        source="yahoo",
        start_date="2026-12-21",
        end_date="2026-12-21",
        out_dir=out,
        now_utc=datetime(2026, 12, 21, 21, 10, tzinfo=UTC),
        fetcher=fetcher,
    )
    assert m2["dates"] == ["2026-12-18", "2026-12-21"]
    assert m2["audit_verified"] is True

    # Modifying an already-archived snapshot must fail loudly.
    hashes[("NVDA", "2026-12-18")] = "tampered-sha"
    with pytest.raises(ValueError, match="Archived forward snapshot was modified"):
        run_forward(
            source="yahoo",
            start_date="2026-12-21",
            end_date="2026-12-21",
            out_dir=out,
            now_utc=datetime(2026, 12, 21, 21, 10, tzinfo=UTC),
            fetcher=fetcher,
        )

    # Mixing feeds in the same ledger directory must fail loudly.
    hashes.clear()
    with pytest.raises(ValueError, match="Feed mismatch"):
        run_forward(
            source="alpaca",
            start_date="2026-12-21",
            end_date="2026-12-21",
            out_dir=out,
            now_utc=datetime(2026, 12, 21, 21, 10, tzinfo=UTC),
            fetcher=fetcher,
        )


def test_preregistered_gate_transitions():
    criteria = verify_freeze()["preregistered_criteria"]
    summary = pd.DataFrame(
        [
            {
                "version": "V15",
                "symbol": "portfolio",
                "trades": 32,
                "wins": 10,
                "net": 0.015,
                "one_tick": 0.011,
                "drawdown": 0.012,
            },
            {
                "version": "V15.4",
                "symbol": "portfolio",
                "trades": 32,
                "wins": 10,
                "net": 0.010,
                "one_tick": 0.006,
                "drawdown": 0.010,
            },
            {
                "version": "V14",
                "symbol": "portfolio",
                "trades": 32,
                "wins": 10,
                "net": 0.002,
                "one_tick": -0.001,
                "drawdown": 0.014,
            },
        ]
    )
    trades = pd.DataFrame(
        [
            {
                "version": "V15",
                "date": f"2027-01-{i + 1:02d}",
                "symbol": "NVDA",
                "net": 0.003,
            }
            for i in range(15)
        ]
    )
    acc = evaluate_preregistered_gates(summary, trades, 60, criteria)
    assert acc["status"] == "accumulating" and not acc["sample_ready"]

    passed = evaluate_preregistered_gates(summary, trades, 125, criteria)
    assert passed["status"] == "pass_for_review" and all(passed["checks"].values())

    bad_dd = summary.copy()
    bad_dd.loc[bad_dd.version == "V15", "drawdown"] = 0.025
    failed = evaluate_preregistered_gates(bad_dd, trades, 125, criteria)
    assert failed["status"] == "fail" and not failed["checks"]["drawdown_within_limit"]


def test_causal_v15_intent_matches_archived_2026_12_17_nvda_trade():
    snap = DEFAULT_CACHE_DIR / "NVDA_2026-12-14.json"
    if not snap.exists():
        pytest.skip("Pinned Yahoo cache not available")
    day_df = _load_research_anchor(
        "NVDA", "2026-12-17", DEFAULT_CACHE_DIR, DEFAULT_RECENT_SHA
    )
    assert day_df is not None
    # Load 2026-12-16 as previous day from the same pinned cache.
    from paper.fangfangtu_forward import _parse_yahoo_json

    prev_df = _parse_yahoo_json(snap, "NVDA", "2026-12-16")
    prev_idx = grid("2026-12-16", "2026-12-16")["2026-12-16"]
    day_idx = grid("2026-12-17", "2026-12-17")["2026-12-17"]
    day_df = day_df.reindex(day_idx)
    prev_df = prev_df.reindex(prev_idx)
    levels = prior_range(prev_df, "NVDA", "2026-12-17")

    for version in ("V15", "V15.4"):
        intents = inspect_session_intents(
            day_df,
            levels,
            symbol="NVDA",
            version=version,
            equity_allocation=30000.0,
            feed="iex",
            dataset_sha256="pinned-test-sha",
        )
        assert len(intents) == 1
        intent = intents[0]
        assert intent.signal_bar == "12:25"
        assert intent.valid_from == "12:30"
        assert intent.valid_through == "12:34"
        assert intent.side == "long" and intent.order_side == "buy"
        assert intent.pattern == "strict_second"
        assert intent.entry_stop == pytest.approx(135.75)
        assert intent.initial_stop == pytest.approx(135.36)
        assert intent.structure_stop == pytest.approx(135.36)
        assert intent.full_target == pytest.approx(136.64)
        assert intent.fee_breakeven_stop == pytest.approx(135.84)
        assert intent.fraction == pytest.approx(1.0)
        assert intent.qty == int(30000 // 135.75)

    # Cutoff causality: evaluate strictly on 09:30..12:29 (first 180 minutes) alone.
    prefix_intent = evaluate_latest_v15_intent(
        day_df.iloc[:180],
        levels,
        symbol="NVDA",
        version="V15",
        equity_allocation=30000.0,
        feed="iex",
        dataset_sha256="pinned-test-sha",
    )
    assert prefix_intent is not None and prefix_intent.entry_stop == pytest.approx(
        135.75
    )


def test_alpaca_paper_stop_order_submission_and_guards(tmp_path: Path):
    # Fail closed without env credentials and reject live URL.
    with pytest.raises(MissingCredentialsError):
        AlpacaPaperClient(env={})
    with pytest.raises(LiveHostRejectedError):
        AlpacaPaperClient(
            trading_url="https://api.alpaca.markets",
            env={KEY_ENV_VAR: FAKE_KEY, SECRET_ENV_VAR: FAKE_SECRET},
        )

    # Validate stop_price guardrails.
    client_dry = AlpacaPaperClient(
        env={KEY_ENV_VAR: FAKE_KEY, SECRET_ENV_VAR: FAKE_SECRET}
    )
    with pytest.raises(ValueError, match="stop_price must be positive"):
        client_dry.submit_order(symbol="NVDA", side="buy", qty=10, order_type="stop")
    with pytest.raises(ValueError, match="stop_price is only valid"):
        client_dry.submit_order(
            symbol="NVDA", side="buy", qty=10, order_type="market", stop_price=135.75
        )

    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(body)
            resp = json.dumps(
                {"id": "paper-stop-001", "status": "accepted", **body}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, *_args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        client = AlpacaPaperClient(
            trading_url=url,
            data_url=url,
            allow_loopback_test_server=True,
            env={KEY_ENV_VAR: FAKE_KEY, SECRET_ENV_VAR: FAKE_SECRET},
        )
        session = FangfangtuPaperSession(client, log_dir=tmp_path / "logs")
        locked = verify_freeze()
        intent = FangfangtuOrderIntent(
            symbol="NVDA",
            date="2026-12-22",
            version="V15",
            pattern="strict_second",
            regime="broad",
            side="long",
            order_side="buy",
            signal_bar="12:25",
            valid_from="12:30",
            valid_through="12:34",
            entry_stop=135.75,
            initial_stop=135.36,
            structure_stop=135.36,
            full_target=136.64,
            fee_breakeven_stop=135.84,
            fraction=1.0,
            qty=220,
            equity_allocation=30000.0,
            feed="iex",
            dataset_sha256="sha-iex-test",
            freeze_sha256=locked["freeze_sha256"],
        )
        order = session.submit_intent(intent, client_order_id="v15-nvda-1230")
        assert order["id"] == "paper-stop-001"
        assert received == [
            {
                "symbol": "NVDA",
                "side": "buy",
                "qty": "220",
                "type": "stop",
                "time_in_force": "day",
                "stop_price": "135.75",
                "client_order_id": "v15-nvda-1230",
            }
        ]
        log_text = (tmp_path / "logs/events.jsonl").read_text(encoding="utf-8")
        assert "v15_paper_stop_submitted" in log_text
        assert "not official" in log_text
        assert FAKE_KEY not in log_text and FAKE_SECRET not in log_text

        # Non-IEX feed or tampered freeze hash must be rejected before any request.
        bad_feed = FangfangtuOrderIntent(**{**intent.__dict__, "feed": "yahoo"})
        with pytest.raises(ValueError, match="feed='iex'"):
            session.submit_intent(bad_feed)
        bad_freeze = FangfangtuOrderIntent(
            **{**intent.__dict__, "freeze_sha256": "0" * 64}
        )
        with pytest.raises(FreezeViolationError):
            session.submit_intent(bad_freeze)
    finally:
        server.shutdown()
        server.server_close()
