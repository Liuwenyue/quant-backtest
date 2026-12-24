"""Tests for S&P 100 buy-and-hold comparison and daily swing freeze/scanner."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from engine.sp100_daily_eval import daily_equity_curve_with_cash
from paper.swing_daily_scanner import (
    DEFAULT_SWING_FREEZE_PATH,
    SwingFreezeViolationError,
    verify_swing_freeze,
    write_swing_freeze,
)


def test_swing_daily_freeze_lock_and_tamper_detection(tmp_path):
    locked = verify_swing_freeze(DEFAULT_SWING_FREEZE_PATH)
    assert locked["schema"] == "swing_daily_freeze_v1"
    assert locked["timeframe"] == "1d"

    copy_path = tmp_path / "swing_daily_freeze.json"
    written = write_swing_freeze(copy_path)
    assert written["freeze_sha256"] == locked["freeze_sha256"]
    with pytest.raises(FileExistsError):
        write_swing_freeze(copy_path)

    tampered = json.loads(copy_path.read_text(encoding="utf-8"))
    tampered["cost_per_side"] = 0.0
    copy_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(SwingFreezeViolationError):
        verify_swing_freeze(copy_path)


def test_daily_equity_curve_idle_cash_yield_accounting():
    dates = pd.bdate_range("2024-01-02", periods=5)
    shv_ret = pd.Series(0.001, index=dates)  # 0.1%/day synthetic T-bill
    # No trades -> idle cash = 100% every day
    nav_zero, st_zero = daily_equity_curve_with_cash(
        pd.DataFrame(), dates, shv_ret, earn_cash_yield=False
    )
    nav_shv, st_shv = daily_equity_curve_with_cash(
        pd.DataFrame(), dates, shv_ret, earn_cash_yield=True
    )
    assert pytest.approx(st_zero["total_ret"], abs=1e-12) == 0.0
    assert pytest.approx(st_shv["total_ret"], abs=1e-12) == (1.001 ** 5) - 1.0
    assert st_shv["avg_invested"] == 0.0
