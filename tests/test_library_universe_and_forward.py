"""Tests for multi-symbol OOS simulator, library freeze lock, and forward tracker."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from engine.fangfangtu_expand import grid
from engine.universe_eval import (
    PoolConfig,
    _has_split_jump,
    simulate_pooled_portfolio,
)
from paper.library_forward import run_library_forward
from paper.library_freeze import (
    DEFAULT_LIBRARY_FREEZE_PATH,
    LibraryFreezeViolationError,
    build_library_freeze,
    verify_library_freeze,
    write_library_freeze,
)


def _flat_day(day: str, price: float = 100.0) -> pd.DataFrame:
    idx = grid(day, day)[day]
    return pd.DataFrame(price, index=idx, columns=["open", "high", "low", "close"])


def test_library_freeze_passes_and_detects_tampering(tmp_path):
    locked = verify_library_freeze(DEFAULT_LIBRARY_FREEZE_PATH)
    assert locked["schema"] == "library_strict_freeze_v1"
    assert locked["blend_weights"] == {"ICT_LIB_1R": 0.5, "BROOKS_RUNNER": 0.5}

    copy_path = tmp_path / "library_freeze.json"
    written = write_library_freeze(copy_path)
    assert written["freeze_sha256"] == locked["freeze_sha256"]
    with pytest.raises(FileExistsError):
        write_library_freeze(copy_path)

    # Tamper with a field without updating self-hash -> must fail
    tampered = json.loads(copy_path.read_text(encoding="utf-8"))
    tampered["risk_budget"] = 0.02
    copy_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(LibraryFreezeViolationError):
        verify_library_freeze(copy_path)

    # Tamper with a field AND recompute self-hash -> must still fail against live code
    fresh = build_library_freeze()
    fresh["cost_per_side"] = 0.00001
    copy_path.write_text(json.dumps(fresh), encoding="utf-8")
    with pytest.raises(LibraryFreezeViolationError):
        verify_library_freeze(copy_path)


def test_split_jump_detector():
    assert _has_split_jump(None, 100.0) is False
    assert _has_split_jump(100.0, 105.0) is False
    assert _has_split_jump(100.0, 80.0) is False
    # 10:1 split (e.g. NFLX 1112 -> 111) or 3:1 split (300 -> 100)
    assert _has_split_jump(1112.0, 111.0) is True
    assert _has_split_jump(300.0, 100.0) is True
    # Reverse split 1:5 (20 -> 100)
    assert _has_split_jump(20.0, 100.0) is True


def test_pooled_portfolio_enforces_slots_leverage_and_chronology():
    cal = ["2024-01-02", "2024-01-03"]
    # 3 trades on 2024-01-02:
    # A: 09:40-10:30, B: 09:50-10:20 (overlaps A), C: 10:00-10:15 (overlaps both -> skipped at max_slots=2)
    # D: 10:30-11:00 (starts right when A exits -> allowed!)
    trades = pd.DataFrame(
        [
            dict(
                date="2024-01-02", symbol="AAPL", version="ICT_LIB_1R",
                entry_time="09:40", exit_time="10:30",
                entry=100.0, initial_stop=99.5, fraction=1.0, gross=0.01,
            ),
            dict(
                date="2024-01-02", symbol="MSFT", version="ICT_LIB_1R",
                entry_time="09:50", exit_time="10:20",
                entry=100.0, initial_stop=99.5, fraction=1.0, gross=0.01,
            ),
            dict(
                date="2024-01-02", symbol="META", version="ICT_LIB_1R",
                entry_time="10:00", exit_time="10:15",
                entry=100.0, initial_stop=99.5, fraction=1.0, gross=0.10,
            ),
            dict(
                date="2024-01-02", symbol="NVDA", version="BROOKS_RUNNER",
                entry_time="10:30", exit_time="11:00",
                entry=100.0, initial_stop=99.5, fraction=1.0, gross=-0.005,
            ),
        ]
    )
    cfg = PoolConfig(
        name="test_1x_2slot",
        max_slots=2,
        risk_per_trade=0.005,
        max_gross_leverage=1.0,
        cost_per_side=0.0003,
    )
    res = simulate_pooled_portfolio(trades, cal, cfg)
    assert res["taken"] == 3
    assert res["skipped_full"] == 1
    assert res["max_concurrent"] == 2
    # Each slot is capped at 1.0/2 = 0.50 notional (since 0.005/0.005 = 1.0 > 0.50).
    # Taken raw gross: +0.01, +0.01, -0.005; round-trip fee = 0.0006 each.
    expected = ((0.01 - 0.0006) + (0.01 - 0.0006) + (-0.005 - 0.0006)) * 0.5
    assert pytest.approx(res["net"], abs=1e-12) == expected
    assert pytest.approx(res["avg_notional"], abs=1e-12) == 0.5


def test_library_forward_replay_with_custom_fetcher(tmp_path):
    out = tmp_path / "lib-fwd"

    def fake_fetcher(sym, day, snap_dir):
        return _flat_day(day, 100.0), f"sha_{sym}_{day}"

    manifest = run_library_forward(
        symbols=("NVDA", "AAPL", "GOOGL"),
        start_date="2026-12-18",
        end_date="2026-12-21",
        out_dir=out,
        shared_snap_dir=tmp_path / "empty_shared",
        now_utc=datetime(2026, 12, 22, 22, tzinfo=UTC),
        fetcher=fake_fetcher,
    )
    assert manifest["dates"] == ["2026-12-18", "2026-12-21"]
    assert manifest["forward_sessions"] == 2
    assert all(v == 14 for v in manifest["warmup_sessions_per_symbol"].values())
    summary = pd.read_csv(out / "forward_summary.csv")
    daily = pd.read_csv(out / "forward_daily.csv")
    # Warmup dates must never leak into forward daily records
    assert set(daily["date"].unique()) == {"2026-12-18", "2026-12-21"}
    assert set(summary["version"].unique()) == {
        "ICT_LIB_1R",
        "ICT_LIB_2R",
        "BROOKS_RUNNER",
        "BLEND_50_50",
    }
