"""Causal paper-trading signals delegated directly to ``engine.backtest``.

Nothing in this module reimplements momentum, ATR thresholds, VWAP, volume
filtering, stops, targets, or hold windows. ``engine.legacy`` is never called.
All outputs are marked ``not official``.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import pandas as pd

from engine.backtest import add_features, entry_signal, run
from engine.constants import (
    CAP_MULTIPLE,
    HOLD_BARS,
    MAX_COMPLETED_TRADES_PER_DAY,
    STOP,
    TARGET,
    THRESH_FLOOR,
)
from engine.params import CAP_EXPANDING, RuleParams
from engine.session import session_ends
from engine.snapshot import assert_snapshot_identity, tape_of

LOCKED_PAPER_RULES = RuleParams(
    stop=STOP,
    target=TARGET,
    hold=HOLD_BARS,
    threshold=THRESH_FLOOR,
    cap_multiple=CAP_MULTIPLE,
    cap_mode=CAP_EXPANDING,
)

ROLE_NOT_OFFICIAL = "not official"


def locked_rules_dict() -> dict[str, object]:
    """Frozen rule constants passed to ``engine.backtest``."""
    return {
        "stop": LOCKED_PAPER_RULES.stop,
        "target": LOCKED_PAPER_RULES.target,
        "hold": LOCKED_PAPER_RULES.hold,
        "threshold": LOCKED_PAPER_RULES.threshold,
        "cap_multiple": LOCKED_PAPER_RULES.cap_multiple,
        "cap_mode": LOCKED_PAPER_RULES.cap_mode,
    }


@dataclass(frozen=True)
class PaperSignal:
    """One causal signal from ``engine.backtest`` ready for paper submission."""

    symbol: str
    signal_timestamp: str
    date: str
    signal_time: str
    side: str
    order_side: str
    signal_idx: int
    intended_entry: float | None
    feed: str
    dataset_sha256: str
    engine_function: str
    rules: dict[str, object]
    role: str = ROLE_NOT_OFFICIAL
    signal_bar: dict[str, object] | None = None


def validate_paper_bars(bars: pd.DataFrame) -> tuple[str, str]:
    """Require a single-tape IEX snapshot; refuse Yahoo or mixed tapes."""
    assert_snapshot_identity(bars)
    feed_tape = tape_of(str(bars["feed"].iloc[0]))
    source_tape = tape_of(str(bars["snapshot_source"].iloc[0]))
    if feed_tape != "iex" or source_tape != "iex":
        raise ValueError(
            f"paper trading requires a single IEX tape; got feed={feed_tape!r}, source={source_tape!r}"
        )
    return feed_tape, str(bars["snapshot_sha256"].iloc[0])


def _clean_symbol(symbol: str) -> str:
    cleaned = str(symbol).strip().upper()
    if not cleaned:
        raise ValueError("symbol must be a non-empty string")
    return cleaned


def _timestamp_at(bars: pd.DataFrame, position: int) -> str:
    row = bars.iloc[position]
    if "ts" in bars.columns and not pd.isna(row["ts"]):
        return str(row["ts"])
    return f"{row['date']} {row['time']}"


def _signal_bar_record(bars: pd.DataFrame, position: int, feed: str, digest: str) -> dict[str, object]:
    row = bars.iloc[position]
    raw_vol = row["vol_raw"] if "vol_raw" in bars.columns and not pd.isna(row["vol_raw"]) else row["volume"]
    record = {
        "ts": _timestamp_at(bars, position),
        "open": float(row["open"]),
        "high": float(row["high"]),
        "low": float(row["low"]),
        "close": float(row["close"]),
        "volume": float(raw_vol),
        "feed": feed,
        "snapshot_sha256": digest,
    }
    for key in ("open", "high", "low", "close", "volume"):
        if not math.isfinite(float(record[key])):
            raise ValueError(f"signal bar contains non-finite {key}")
    return record


def _validate_intended_entry(value: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0:
        raise ValueError("intended_entry must be a positive finite number when provided")
    return float(value)


def causal_signals_from_bars(
    bars: pd.DataFrame,
    *,
    symbol: str,
    blackout: set[str] | None = None,
) -> list[PaperSignal]:
    """Extract causal signals and intended next-open prices via ``engine.backtest.run``."""
    sym = _clean_symbol(symbol)
    feed, digest = validate_paper_bars(bars)
    trades = run(bars, blackout=blackout, rules=LOCKED_PAPER_RULES)
    rules = locked_rules_dict()
    signals: list[PaperSignal] = []
    for row in trades.itertuples(index=False):
        sig_idx = int(row.signal_idx)
        side = str(row.side)
        signals.append(
            PaperSignal(
                symbol=sym,
                signal_timestamp=_timestamp_at(bars, sig_idx),
                date=str(row.date),
                signal_time=str(row.signal_time),
                side=side,
                order_side="buy" if side == "long" else "sell",
                signal_idx=sig_idx,
                intended_entry=float(row.entry),
                feed=feed,
                dataset_sha256=digest,
                engine_function="engine.backtest.run",
                rules=dict(rules),
                role=ROLE_NOT_OFFICIAL,
                signal_bar=_signal_bar_record(bars, sig_idx, feed, digest),
            )
        )
    return signals


def latest_bar_signal(
    bars: pd.DataFrame,
    *,
    symbol: str,
    blackout: set[str] | None = None,
    intended_entry: float | None = None,
) -> PaperSignal | None:
    """Evaluate the final closed bar causally through ``engine.backtest.entry_signal``."""
    sym = _clean_symbol(symbol)
    entry_px = _validate_intended_entry(intended_entry)
    feed, digest = validate_paper_bars(bars)
    frame = add_features(
        bars,
        partial_warmup=False,
        threshold=LOCKED_PAPER_RULES.threshold,
        cap_multiple=LOCKED_PAPER_RULES.cap_multiple,
        cap_mode=LOCKED_PAPER_RULES.cap_mode,
    )
    last_idx = len(frame) - 1
    last_row = frame.iloc[last_idx]
    day = str(last_row["date"])
    if blackout and day in blackout:
        return None
    ends = session_ends(frame["date"], frame["time"])
    day_end = ends.get(day, "00:00")
    direction = entry_signal(
        last_row,
        day_end,
        position=last_idx,
        enforce_warmup=True,
    )
    if direction == 0:
        return None
    prior_trades = run(bars, blackout=blackout, rules=LOCKED_PAPER_RULES)
    last_done_exit = -1
    if not prior_trades.empty:
        day_trades = prior_trades[prior_trades["date"].astype(str) == day]
        if len(day_trades) >= MAX_COMPLETED_TRADES_PER_DAY:
            return None
        if not day_trades.empty:
            last_done_exit = int(
                max(day_trades["exit_idx"].max(), day_trades["close_exit_idx"].max())
            )
            if last_done_exit >= last_idx:
                return None
    for sig_idx in range(max(last_done_exit + 1, 0), last_idx):
        row = frame.iloc[sig_idx]
        if str(row["date"]) != day:
            continue
        if entry_signal(row, day_end, position=sig_idx, enforce_warmup=True) != 0:
            return None
    side = "long" if direction == 1 else "short"
    return PaperSignal(
        symbol=sym,
        signal_timestamp=_timestamp_at(bars, last_idx),
        date=day,
        signal_time=str(last_row["time"]),
        side=side,
        order_side="buy" if direction == 1 else "sell",
        signal_idx=last_idx,
        intended_entry=entry_px,
        feed=feed,
        dataset_sha256=digest,
        engine_function="engine.backtest.entry_signal",
        rules=locked_rules_dict(),
        role=ROLE_NOT_OFFICIAL,
        signal_bar=_signal_bar_record(bars, last_idx, feed, digest),
    )
