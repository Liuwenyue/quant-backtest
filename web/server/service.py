"""Local adapter. Every backtest figure comes from the engine package.

This module loads bundled CSVs, calls engine entry points, and shapes JSON
for the workbench. It does not reimplement volume cleaning, fills, or the
signal loop. Parameters the engine does not accept are rejected.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(__file__).resolve().parents[1]
for entry in (WEB / ".pydeps", ROOT):
    text = str(entry)
    if entry.exists() and text not in sys.path:
        sys.path.insert(0, text)

import math

import pandas as pd

from engine.backtest import add_features, run
from engine.constants import (
    BORROW_ANNUAL,
    COST_GRID,
    COST_PER_SIDE,
    ORIGINAL_BLACKOUT,
    SESSION_BLACKOUT,
    STOP,
    TARGET,
)
from engine.costs import commission_grid, net_of_commission
from engine.data import load_bars, load_trades, trade_summary
from engine.diagnostics import cap_diagnostics, old_loop_with_cap
from engine.evaluate import buy_and_hold, by_regime, chronological_split
from engine.legacy import run_close_stops

BARS_FILE = "NVDA_v3_clean_bars.csv"
PRICE_TOL = 0.006
BLACKOUTS = ("none", "session", "handover")

# Historical files the workbench is allowed to summarize.
# The vectorbt prefilter file is intentionally absent.
ARCHIVE_BOOKS = (
    {
        "id": "nvda-v1",
        "file": "nvda_1m_trades.csv",
        "bars": "nvda_1m_bars.csv",
        "symbol": "NVDA",
        "unreproducible": False,
    },
    {
        "id": "nvda-v1-08",
        "file": "nvda_1m_08_trades.csv",
        "bars": "nvda_1m_bars.csv",
        "symbol": "NVDA",
        "unreproducible": False,
    },
    {
        "id": "nvda-v2",
        "file": "NVDA_v2_trades.csv",
        "bars": "nvda_1m_bars.csv",
        "symbol": "NVDA",
        "unreproducible": False,
    },
    {
        "id": "aaoi-v1",
        "file": "AAOI_1m_trades.csv",
        "bars": "AAOI_1m_bars.csv",
        "symbol": "AAOI",
        "unreproducible": False,
    },
    {
        "id": "aaoi-v2",
        "file": "AAOI_v2_trades.csv",
        "bars": "AAOI_1m_bars.csv",
        "symbol": "AAOI",
        "unreproducible": True,
    },
)

_LOCK = threading.RLock()
_CACHE: dict = {}


def cost_key(rate: float) -> str:
    return f"{rate:.4f}"


def blackout_set(name: str) -> set[str] | None:
    if name == "none":
        return None
    if name == "session":
        return set(SESSION_BLACKOUT)
    if name == "handover":
        return set(ORIGINAL_BLACKOUT)
    raise ValueError(f"blackout must be one of {BLACKOUTS}")


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _round(value, digits: int = 4):
    number = _finite(value)
    if number is None:
        return None
    return round(number, digits)


def _dates(name: str) -> list[str]:
    if name == "none":
        return []
    if name == "session":
        return sorted(SESSION_BLACKOUT)
    return sorted(ORIGINAL_BLACKOUT)


def _warmup_flag(value) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    if value in (1, "1", "true", "True"):
        return True
    if value in (0, "0", "false", "False"):
        return False
    raise ValueError("enforce_warmup must be a boolean")


def _call_corrected(name: str, enforce_warmup: bool = True) -> str:
    block = {
        "none": "None",
        "session": "set(engine.constants.SESSION_BLACKOUT)",
        "handover": "set(engine.constants.ORIGINAL_BLACKOUT)",
    }[name]
    return (
        "engine.backtest.run(engine.data.load_bars("
        f"'{BARS_FILE}'), blackout={block}, "
        "cost_per_side=engine.constants.COST_PER_SIDE, "
        f"enforce_warmup={enforce_warmup})"
    )


def _call_legacy(name: str) -> str:
    block = {
        "none": "None",
        "session": "set(engine.constants.SESSION_BLACKOUT)",
        "handover": "set(engine.constants.ORIGINAL_BLACKOUT)",
    }[name]
    return (
        "engine.legacy.run_close_stops(engine.data.load_bars("
        f"'{BARS_FILE}'), blackout={block})"
    )


def _bars_frame() -> pd.DataFrame:
    with _LOCK:
        if "bars" not in _CACHE:
            _CACHE["bars"] = load_bars(BARS_FILE)
        return _CACHE["bars"]


def _features() -> pd.DataFrame:
    with _LOCK:
        if "features" not in _CACHE:
            _CACHE["features"] = add_features(_bars_frame())
        return _CACHE["features"]


def _legacy_frame(name: str) -> pd.DataFrame:
    with _LOCK:
        key = f"legacy:{name}"
        if key not in _CACHE:
            _CACHE[key] = run_close_stops(_bars_frame(), blackout_set(name))
        return _CACHE[key]


def _corrected_frame(name: str, enforce_warmup: bool = True) -> pd.DataFrame:
    with _LOCK:
        key = f"corrected:{name}:{int(bool(enforce_warmup))}"
        if key not in _CACHE:
            _CACHE[key] = run(
                _bars_frame(),
                blackout=blackout_set(name),
                cost_per_side=COST_PER_SIDE,
                enforce_warmup=bool(enforce_warmup),
            )
        return _CACHE[key]


def _archive_frame(book_id: str) -> tuple[dict, pd.DataFrame]:
    book = next((item for item in ARCHIVE_BOOKS if item["id"] == book_id), None)
    if book is None:
        raise ValueError(f"unknown archive id {book_id}")
    with _LOCK:
        key = f"archive:{book_id}"
        if key not in _CACHE:
            _CACHE[key] = load_trades(book["file"])
        return book, _CACHE[key]


def _summarize(nets: list[float], grosses: list[float]) -> dict:
    frame = pd.DataFrame({"net_pct": nets, "gross_pct": grosses})
    summary = trade_summary(frame, "net_pct")
    trades = int(summary["trades"])
    if trades == 0:
        return {
            "trades": 0,
            "wins": 0,
            "win_rate": None,
            "gross_pct": 0.0,
            "net_pct": 0.0,
            "net_pct_2dp": 0.0,
            "fees_pct": 0.0,
            "worst_pct": None,
        }
    gross = float(frame["gross_pct"].sum())
    net = float(summary["total_net_pct"])
    return {
        "trades": trades,
        "wins": int(summary["wins"]),
        "win_rate": float(summary["win_rate"]),
        "gross_pct": round(gross, 4),
        "net_pct": round(net, 4),
        "net_pct_2dp": round(net, 2),
        "fees_pct": round(gross - net, 4),
        "worst_pct": round(float(summary["worst_net_pct"]), 4),
    }


def _equity(dates, times, nets: list[float]) -> tuple[list[dict], float]:
    cumulative = 0.0
    peak = 0.0
    points = []
    max_dd = 0.0
    for index, net in enumerate(nets):
        cumulative += net
        peak = max(peak, cumulative)
        drawdown = cumulative - peak
        max_dd = min(max_dd, drawdown)
        points.append(
            {
                "i": index + 1,
                "date": dates[index],
                "time": times[index],
                "net": round(net, 4),
                "cum": round(cumulative, 4),
                "dd": round(drawdown, 4),
            }
        )
    return points, round(max_dd, 4)


def _fill_views(grosses: list[float], dates, times) -> dict:
    """Fee rows from engine.costs, on one unchanged gross list."""
    by_cost = {}
    equity = {}
    grid_rows = []
    raw_grid = commission_grid(grosses, COST_GRID)
    for rate in COST_GRID:
        key = cost_key(rate)
        nets = [net_of_commission(gross, rate) * 100.0 for gross in grosses]
        gross_pct = [gross * 100.0 for gross in grosses]
        summary = _summarize(nets, gross_pct)
        curve, max_dd = _equity(dates, times, nets)
        summary["max_drawdown_pct"] = max_dd
        summary["cost_per_side"] = rate
        summary["cost_pct"] = round(rate * 100.0, 2)
        by_cost[key] = summary
        equity[key] = curve
        engine_sum = round(float(raw_grid[rate]) * 100.0, 4)
        grid_rows.append(
            {
                "key": key,
                "cost_per_side": rate,
                "cost_pct": round(rate * 100.0, 2),
                "trades": summary["trades"],
                "wins": summary["wins"],
                "win_rate": summary["win_rate"],
                "net_pct": summary["net_pct"],
                "net_pct_2dp": summary["net_pct_2dp"],
                "engine_grid_pct": engine_sum,
                "gross_pct": summary["gross_pct"],
                "fees_pct": summary["fees_pct"],
                "max_drawdown_pct": max_dd,
            }
        )
    return {"by_cost": by_cost, "equity": equity, "grid": grid_rows}


def _rule_levels(side: str, entry: float) -> dict:
    """Chart annotation of the frozen constants. Not a fill.

    Fills stay on exit_stop and exit_close from engine.backtest.run.
    """
    if side == "long":
        stop_level = entry * (1.0 - STOP)
        target_level = entry * (1.0 + TARGET)
    else:
        stop_level = entry * (1.0 + STOP)
        target_level = entry * (1.0 - TARGET)
    return {
        "stop_level": round(stop_level, 6),
        "target_level": round(target_level, 6),
    }


def _sample_payload(bars: pd.DataFrame) -> dict:
    first = bars.iloc[0]
    last = bars.iloc[-1]
    first_close = float(first["close"])
    last_close = float(last["close"])
    held = buy_and_hold(bars) * 100.0
    dates = list(dict.fromkeys(bars["date"].astype(str).tolist()))
    return {
        "bars_file": BARS_FILE,
        "start": str(first["date"]),
        "end": str(last["date"]),
        "start_time": str(first["time"]),
        "end_time": str(last["time"]),
        "sessions": len(dates),
        "session_dates": dates,
        "bars": int(len(bars)),
        "first_open": round(float(first["open"]), 6),
        "first_close": round(first_close, 6),
        "last_close": round(last_close, 6),
        "buy_hold_pct": round(held, 4),
        "buy_hold_2dp": round(held, 2),
        "buy_hold_definition": "engine.evaluate.buy_and_hold",
    }


def _official_payload(name: str) -> dict:
    frame = _legacy_frame(name)
    filename = {
        "none": "NVDA_v3_clean_noblackout_trades.csv",
        "handover": "NVDA_v3_clean_blackout_trades.csv",
    }.get(name)
    replay_matches = None
    stored = None
    if filename:
        stored = load_trades(filename)
        replay_matches = (
            list(frame["signal_time"]) == list(stored["signal_time"])
            and list(frame["net_pct"]) == list(stored["net_pct"])
            and list(frame["side"]) == list(stored["side"])
        )
    dates = [str(value) for value in frame["date"]]
    times = [str(value) for value in frame["signal_time"]]
    nets = [float(value) for value in frame["net_pct"]]
    grosses = [float(value) for value in frame["gross_pct"]]
    summary = _summarize(nets, grosses)
    curve, max_dd = _equity(dates, times, nets)
    summary["max_drawdown_pct"] = max_dd
    rows = []
    stored_rows = stored.to_dict(orient="records") if stored is not None and replay_matches else None
    for index, rec in enumerate(frame.itertuples(index=False)):
        extra = stored_rows[index] if stored_rows else {}
        rows.append(
            {
                "date": str(rec.date),
                "signal_time": str(rec.signal_time),
                "side": rec.side,
                "reason": rec.reason,
                "entry": round(float(rec.entry), 6),
                "exit": round(float(rec.exit), 6),
                "entry_idx": int(rec.entry_idx),
                "exit_idx": int(rec.exit_idx),
                "gross_pct": round(float(rec.gross_pct), 4),
                "net_pct": round(float(rec.net_pct), 4),
                "mom15_pct": _round(extra.get("mom15_pct")) if extra else None,
                "thresh_pct": _round(extra.get("thresh_pct")) if extra else None,
                "cum": curve[index]["cum"],
            }
        )
    book_id = "official-none" if name == "none" else "official-handover"
    return {
        "id": book_id,
        "official": True,
        "role": "official",
        "blackout": name,
        "blackout_dates": _dates(name),
        "fill": "close_checked",
        "source": "engine.legacy.run_close_stops",
        "call": _call_legacy(name),
        "bundled_file": filename,
        "replay_matches_file": replay_matches,
        "cost_per_side": COST_PER_SIDE,
        "cost_pct": round(COST_PER_SIDE * 100.0, 2),
        "sessions_with_trades": len(set(dates)),
        "summary": summary,
        "equity": curve,
        "trades": rows,
    }


def _corrected_payload(name: str, enforce_warmup: bool = True) -> dict:
    frame = _corrected_frame(name, enforce_warmup)
    dates = [str(value) for value in frame["date"]]
    times = [str(value) for value in frame["signal_time"]]
    stop_gross = [float(value) for value in frame["gross_stop"]]
    close_gross = [float(value) for value in frame["gross_close"]]
    stop_view = _fill_views(stop_gross, dates, times)
    close_view = _fill_views(close_gross, dates, times)
    rows = []
    for index, rec in enumerate(frame.itertuples(index=False)):
        entry = float(rec.entry)
        levels = _rule_levels(rec.side, entry)
        net_stop = {}
        net_close = {}
        net_diff = {}
        for rate in COST_GRID:
            key = cost_key(rate)
            stop_net = net_of_commission(float(rec.gross_stop), rate) * 100.0
            close_net = net_of_commission(float(rec.gross_close), rate) * 100.0
            net_stop[key] = round(stop_net, 4)
            net_close[key] = round(close_net, 4)
            net_diff[key] = round(close_net - stop_net, 4)
        rows.append(
            {
                "date": str(rec.date),
                "signal_time": str(rec.signal_time),
                "side": rec.side,
                "entry": round(entry, 6),
                "entry_idx": int(rec.entry_idx),
                "exit_idx": int(rec.exit_idx),
                "close_exit_idx": int(rec.close_exit_idx),
                "exit_stop": round(float(rec.exit_stop), 6),
                "exit_close": round(float(rec.exit_close), 6),
                "reason_stop": rec.reason_stop,
                "reason_close": rec.reason_close,
                "gross_stop_pct": round(float(rec.gross_stop) * 100.0, 4),
                "gross_close_pct": round(float(rec.gross_close) * 100.0, 4),
                "prices_differ": abs(float(rec.exit_stop) - float(rec.exit_close)) > 1e-8,
                "stop_level": levels["stop_level"],
                "target_level": levels["target_level"],
                "levels_are": "annotation_of_engine_constants_not_a_fill",
                "net_stop_by_cost": net_stop,
                "net_close_by_cost": net_close,
                "net_diff_by_cost": net_diff,
                "cum_stop": {key: stop_view["equity"][key][index]["cum"] for key in stop_view["equity"]},
                "cum_close": {key: close_view["equity"][key][index]["cum"] for key in close_view["equity"]},
            }
        )
    bars = _bars_frame()
    regime_frame = by_regime(bars, frame, "net_stop")
    regime = [
        {
            "regime": rec["regime"],
            "trades": int(rec["trades"]),
            "net_pct": round(float(rec["total_net"]) * 100.0, 4),
        }
        for rec in regime_frame.to_dict(orient="records")
    ]
    split = chronological_split(bars, frame, "net_stop")
    return {
        "id": f"diagnostic-{name}",
        "official": False,
        "role": "diagnostic",
        "blackout": name,
        "blackout_dates": _dates(name),
        "source": "engine.backtest.run",
        "call": _call_corrected(name, enforce_warmup),
        "enforce_warmup": bool(enforce_warmup),
        "breaker": "off",
        "cost_per_side": COST_PER_SIDE,
        "borrow_annual": BORROW_ANNUAL,
        "trades_independent_of_fee": True,
        "exit_price_differs": int(sum(1 for row in rows if row["prices_differ"])),
        "trade_count": int(len(frame)),
        "sessions_with_trades": len(set(dates)),
        "fee_grid_stop": stop_view["grid"],
        "fee_grid_close": close_view["grid"],
        "fills": {
            "stop": {"by_cost": stop_view["by_cost"], "equity": stop_view["equity"]},
            "close": {"by_cost": close_view["by_cost"], "equity": close_view["equity"]},
        },
        "trades": rows,
        "regime": regime,
        "split": {
            "train_dates": list(split["train_dates"]),
            "test_dates": list(split["test_dates"]),
            "train_trades": int(split["train_trades"]),
            "test_trades": int(split["test_trades"]),
            "train_net_pct": round(float(split["train_net"]) * 100.0, 4),
            "test_net_pct": round(float(split["test_net"]) * 100.0, 4),
        },
    }


def _cap_summary() -> dict:
    bars = _bars_frame()
    featured = _features()
    raw = featured["vol_raw"].to_numpy(dtype=float)
    full_day = featured["vol_lookahead"].to_numpy(dtype=float)
    causal = featured["vol_causal"].to_numpy(dtype=float)
    stored_volume = bars["volume"].to_numpy(dtype=float)
    official = _legacy_frame("none")
    morning = int(official["signal_time"].astype(str).str.startswith("10:").sum())
    return {
        "official": False,
        "role": "diagnostic",
        "source": "engine.backtest.add_features columns vol_raw, vol_lookahead, vol_causal",
        "bars": int(len(featured)),
        "cleaned_volume_differs": int((abs(causal - full_day) > 1).sum()),
        "full_day_matches_stored_volume": bool((abs(full_day - stored_volume) > 1).sum() == 0),
        "stored_volume_mismatch_bars": int((abs(full_day - stored_volume) > 1).sum()),
        "raw_above_full_day": int((raw > full_day + 1).sum()),
        "official_morning_signals": morning,
        "official_trades": int(len(official)),
        "isolated_spikes": int(featured["isolated_spike"].sum()),
    }


def cap_day(date: str) -> dict:
    featured = _features()
    day = featured[featured["date"].astype(str) == date]
    if day.empty:
        raise ValueError(f"no session {date}")
    return {
        "official": False,
        "role": "diagnostic",
        "date": date,
        "time": [str(value) for value in day["time"]],
        "raw": [round(float(value), 2) for value in day["vol_raw"]],
        "full_day": [round(float(value), 2) for value in day["vol_lookahead"]],
        "causal": [round(float(value), 2) for value in day["vol_causal"]],
    }


def bars_payload() -> list:
    with _LOCK:
        if "bars_payload" in _CACHE:
            return _CACHE["bars_payload"]
        bars = _bars_frame()
        featured = _features()
        stored = bars["vwap"].to_numpy(dtype=float) if "vwap" in bars.columns else None
        causal = featured["vwap"].to_numpy(dtype=float)
        payload = []
        for index, rec in enumerate(bars.itertuples(index=False)):
            stored_vwap = None if stored is None else _round(stored[index], 6)
            payload.append(
                [
                    str(rec.date),
                    str(rec.time),
                    round(float(rec.open), 6),
                    round(float(rec.high), 6),
                    round(float(rec.low), 6),
                    round(float(rec.close), 6),
                    stored_vwap,
                    _round(causal[index], 6),
                ]
            )
        _CACHE["bars_payload"] = payload
        return payload


def _signal_time(row: dict) -> str:
    value = row.get("signal_time")
    if value is None or (isinstance(value, float) and math.isnan(value)):
        value = row.get("signal_time_et")
    return str(value)


def _cell_text(row: dict, key: str):
    if key not in row:
        return None
    value = row[key]
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    try:
        if pd.isna(value):
            return None
    except TypeError:
        pass
    return str(value)


def _align(bars: list[dict], trade: dict) -> dict:
    """Place a stored print on a bar. Does not recompute the trade."""
    day = [bar for bar in bars if bar["date"] == trade["date"]]
    result = {
        "entry_idx": None,
        "exit_idx": None,
        "entry_match": False,
        "exit_candidates": 0,
    }
    signal = next((bar for bar in day if bar["time"] == trade["signal_time"]), None)
    if signal is None:
        return result
    entry_idx = signal["i"] + 1
    entry_bar = next((bar for bar in bars if bar["i"] == entry_idx), None)
    if entry_bar is None or entry_bar["date"] != trade["date"]:
        return result
    if abs(entry_bar["open"] - trade["entry"]) > PRICE_TOL:
        return result
    result["entry_idx"] = entry_idx
    result["entry_match"] = True
    candidates = []
    for offset in range(0, 16):
        bar = next((item for item in bars if item["i"] == entry_idx + offset), None)
        if bar is None or bar["date"] != trade["date"]:
            break
        if abs(bar["close"] - trade["exit"]) <= PRICE_TOL:
            candidates.append(bar["i"])
    result["exit_candidates"] = len(candidates)
    if len(candidates) == 1:
        result["exit_idx"] = candidates[0]
    return result


def _bar_dicts(frame: pd.DataFrame) -> list[dict]:
    rows = []
    has_vwap = "vwap" in frame.columns
    for index, rec in enumerate(frame.itertuples(index=False)):
        rows.append(
            {
                "i": index,
                "date": str(rec.date),
                "time": str(rec.time),
                "open": float(rec.open),
                "high": float(rec.high),
                "low": float(rec.low),
                "close": float(rec.close),
                "vwap": _finite(getattr(rec, "vwap", None)) if has_vwap else None,
            }
        )
    return rows


def _archive_summary(book: dict, frame: pd.DataFrame) -> dict:
    nets = [float(value) for value in frame["net_pct"]]
    grosses = [float(value) for value in frame["gross_pct"]]
    summary = _summarize(nets, grosses)
    return {
        "id": book["id"],
        "file": book["file"],
        "bars_file": book["bars"],
        "symbol": book["symbol"],
        "official": False,
        "role": "historical_file",
        "unreproducible": book["unreproducible"],
        "source": "engine.data.load_trades + engine.data.trade_summary",
        "trades": summary["trades"],
        "wins": summary["wins"],
        "win_rate": summary["win_rate"],
        "gross_pct": summary["gross_pct"],
        "net_pct": summary["net_pct"],
        "net_pct_2dp": summary["net_pct_2dp"],
        "fees_pct": summary["fees_pct"],
        "worst_pct": summary["worst_pct"],
    }


def archive_index() -> list[dict]:
    rows = []
    for book in ARCHIVE_BOOKS:
        meta, frame = _archive_frame(book["id"])
        rows.append(_archive_summary(meta, frame))
    return rows


def archive_detail(book_id: str) -> dict:
    book, frame = _archive_frame(book_id)
    summary = _archive_summary(book, frame)
    records = frame.to_dict(orient="records")
    dates = [str(row["date"]) for row in records]
    times = [_signal_time(row) for row in records]
    nets = [float(row["net_pct"]) for row in records]
    curve, max_dd = _equity(dates, times, nets)
    summary["max_drawdown_pct"] = max_dd
    summary["sessions_with_trades"] = len(set(dates))
    summary["start"] = min(dates) if dates else None
    summary["end"] = max(dates) if dates else None
    bars_payload_rows = None
    sample = None
    alignments = []
    if book["unreproducible"]:
        # The K-line file is not a reproduction of this trade file.
        # Counts below are a consistency check, not a second backtest.
        raw_bars = _bar_dicts(load_bars(book["bars"])) if book["bars"] else []
        for index, row in enumerate(records):
            trade = {
                "date": str(row["date"]),
                "signal_time": _signal_time(row),
                "entry": float(row["entry"]),
                "exit": float(row["exit"]),
            }
            mark = _align(raw_bars, trade) if raw_bars else {
                "entry_idx": None,
                "exit_idx": None,
                "entry_match": False,
                "exit_candidates": 0,
            }
            alignments.append(mark)
        summary["kline_entry_matches"] = int(sum(1 for mark in alignments if mark["entry_match"]))
        summary["kline_entry_misses"] = int(len(alignments) - summary["kline_entry_matches"])
        summary["bars_drawn"] = False
        replay = _aaoi_replay()
        replay_net = float(replay["net_pct"].sum())
        summary["engine_replay_trades"] = int(len(replay))
        summary["engine_replay_net_pct"] = float(f"{replay_net:.3f}")
        summary["engine_replay_source"] = "engine.diagnostics.old_loop_with_cap"
    else:
        raw = load_bars(book["bars"])
        dicts = _bar_dicts(raw)
        for index, row in enumerate(records):
            trade = {
                "date": str(row["date"]),
                "signal_time": _signal_time(row),
                "entry": float(row["entry"]),
                "exit": float(row["exit"]),
            }
            alignments.append(_align(dicts, trade))
        bars_payload_rows = [
            [bar["date"], bar["time"], round(bar["open"], 6), round(bar["high"], 6), round(bar["low"], 6), round(bar["close"], 6), _round(bar["vwap"], 6), None]
            for bar in dicts
        ]
        sample = _sample_payload(raw)
        sample["bars_file"] = book["bars"]
        summary["bars_drawn"] = True
        summary["kline_entry_matches"] = int(sum(1 for mark in alignments if mark["entry_match"]))
        summary["kline_entry_misses"] = int(len(alignments) - summary["kline_entry_matches"])
    rows = []
    ambiguous = 0
    exits_drawn = 0
    for index, row in enumerate(records):
        mark = alignments[index] if alignments else {"entry_idx": None, "exit_idx": None, "exit_candidates": 0, "entry_match": False}
        if mark["exit_candidates"] > 1:
            ambiguous += 1
        if mark["exit_idx"] is not None:
            exits_drawn += 1
        rows.append(
            {
                "date": str(row["date"]),
                "signal_time": _signal_time(row),
                "side": row["side"],
                "reason": _cell_text(row, "reason"),
                "entry": round(float(row["entry"]), 6),
                "exit": round(float(row["exit"]), 6),
                "gross_pct": round(float(row["gross_pct"]), 4),
                "net_pct": round(float(row["net_pct"]), 4),
                "mom15_pct": _round(row.get("mom15_pct")),
                "thresh_pct": _round(row.get("thresh_pct")),
                "entry_idx": mark["entry_idx"],
                "exit_idx": mark["exit_idx"],
                "exit_candidates": mark["exit_candidates"],
                "cum": curve[index]["cum"],
            }
        )
    summary["exits_drawn"] = exits_drawn
    summary["exits_ambiguous"] = ambiguous
    return {
        **summary,
        "trade_count": summary["trades"],
        "equity": curve,
        "trades": rows,
        "bars": bars_payload_rows,
        "sample": sample,
    }


def _aaoi_replay() -> pd.DataFrame:
    """Engine replay of the bundled AAOI bars. It does not reproduce the trade file."""
    with _LOCK:
        if "aaoi_replay" not in _CACHE:
            bars = load_bars("AAOI_1m_bars.csv")
            _CACHE["aaoi_replay"] = old_loop_with_cap(bars, bars["volume"])
        return _CACHE["aaoi_replay"]


def cap_variant_books() -> list[dict]:
    """Old-loop cap variants. None of these is the official account."""
    with _LOCK:
        if "cap_variants" in _CACHE:
            return _CACHE["cap_variants"]
        raw = load_bars("NVDA_v2_expanded_bars.csv")
        diag = cap_diagnostics(raw)
        books = []
        for name in ("fullday", "expanding", "prior_day", "uncapped"):
            frame = diag[name]
            summary = _summarize(
                [float(value) for value in frame["net_pct"]],
                [float(value) for value in frame["gross_pct"]],
            )
            books.append(
                {
                    "id": name,
                    "official": False,
                    "role": "diagnostic",
                    "source": "engine.diagnostics.cap_diagnostics",
                    "bars_file": "NVDA_v2_expanded_bars.csv",
                    "trades": summary["trades"],
                    "wins": summary["wins"],
                    "win_rate": summary["win_rate"],
                    "gross_pct": summary["gross_pct"],
                    "net_pct": summary["net_pct"],
                    "net_pct_2dp": summary["net_pct_2dp"],
                }
            )
        _CACHE["cap_variants"] = books
        return books


def _gaps() -> list[dict]:
    return [
        {
            "id": "frozen-rules",
            "en": (
                "engine.backtest.run accepts the bar frame, blackout, cost_per_side, enforce_warmup, "
                "and an optional CircuitBreaker. STOP, TARGET, HOLD_BARS, THRESH_FLOOR, ATR_MULTIPLE, "
                "VOLUME_MULTIPLE, and MAX_COMPLETED_TRADES_PER_DAY are still imports, not arguments. "
                "This workbench wires enforce_warmup and leaves the breaker off: the engine has no "
                "precommitted limit, and this page does not fill one in from the sample."
            ),
            "zh": (
                "engine.backtest.run 接受 K 线、blackout、cost_per_side、enforce_warmup，以及可选的 CircuitBreaker。"
                "止损、止盈、持有根数、阈值下限、ATR 倍数、量倍数、每日笔数上限仍然是内部常量，不是参数。"
                "本工作台接上了 enforce_warmup，熔断保持关闭：引擎没有事先写定的阈值，本页也不会用这份样本去填一个。"
            ),
        },
        {
            "id": "cap-ab",
            "en": (
                "engine.diagnostics.cap_diagnostics reruns the old close-stop loop under four volume caps "
                "on NVDA_v2_expanded_bars.csv. Those rows are on this page and are not the official account. "
                "engine.backtest.run still has no cap argument; its book is a different fill. "
                "The volume chart is vol_raw, vol_lookahead, and vol_causal from add_features."
            ),
            "zh": (
                "engine.diagnostics.cap_diagnostics 会在 NVDA_v2_expanded_bars.csv 上用四种成交量封顶重放旧的收盘价止损循环。"
                "这些行显示在本页，不是正式账户。engine.backtest.run 仍然没有封顶参数，它的账是另一套成交。"
                "成交量图仍是 add_features 的 vol_raw、vol_lookahead、vol_causal。"
            ),
        },
        {
            "id": "orders",
            "en": (
                "The engine has no paper-order or live-order function. The trading page is a shell. "
                "It does not collect credentials and does not send an order. An order API should arrive "
                "in a later engine commit."
            ),
            "zh": (
                "引擎没有模拟单或实盘单函数。交易页只是入口和骨架，不收集密钥，也不发送订单。"
                "下单 API 应在之后单独的引擎提交里再加。"
            ),
        },
        {
            "id": "aaoi-v2",
            "en": (
                "engine.diagnostics.old_loop_with_cap replays the bundled AAOI bars and does not "
                "reproduce AAOI_v2_trades.csv. The file total and that replay are both shown. "
                "They are not the same book."
            ),
            "zh": (
                "engine.diagnostics.old_loop_with_cap 会重放随包的 AAOI K 线，但复现不了 AAOI_v2_trades.csv。"
                "文件合计和这次重放都会显示。它们不是同一本账。"
            ),
        },
        {
            "id": "export",
            "en": (
                "The engine has no export function. The adapter writes the DataFrame returned by "
                "engine.backtest.run or engine.legacy.run_close_stops with DataFrame.to_csv."
            ),
            "zh": (
                "引擎没有导出函数。适配器把 engine.backtest.run 或 engine.legacy.run_close_stops 返回的 DataFrame 用 to_csv 写出。"
            ),
        },
    ]


def workspace() -> dict:
    bars = _bars_frame()
    return {
        "sample": _sample_payload(bars),
        "constants": {
            "stop": STOP,
            "target": TARGET,
            "cost_grid": list(COST_GRID),
            "cost_per_side": COST_PER_SIDE,
            "borrow_annual": BORROW_ANNUAL,
            "blackouts": {name: _dates(name) for name in BLACKOUTS},
        },
        "official": [_official_payload("none"), _official_payload("handover")],
        "diagnostic": _corrected_payload("none", True),
        "cap_variants": cap_variant_books(),
        "caps": _cap_summary(),
        "archive": archive_index(),
        "gaps": _gaps(),
    }


def run_payload(blackout: str, enforce_warmup: bool = True) -> dict:
    if blackout not in BLACKOUTS:
        raise ValueError(f"blackout must be one of {BLACKOUTS}")
    warmup = _warmup_flag(enforce_warmup)
    payload = _corrected_payload(blackout, warmup)
    payload["sample"] = _sample_payload(_bars_frame())
    return payload


def export_csv(spec: dict) -> tuple[str, str]:
    kind = spec.get("kind")
    layout = spec.get("layout", "engine")
    if kind == "official":
        name = spec.get("blackout", "none")
        if name not in ("none", "handover"):
            raise ValueError("official export blackout must be none or handover")
        frame = _legacy_frame(name)
        filename = f"OFFICIAL-legacy-{name}.csv"
        return filename, frame.to_csv(index=False)
    if kind == "corrected":
        name = spec.get("blackout", "none")
        if name not in BLACKOUTS:
            raise ValueError(f"blackout must be one of {BLACKOUTS}")
        warmup = _warmup_flag(spec.get("enforce_warmup", True))
        frame = _corrected_frame(name, warmup)
        filename = f"NOT-OFFICIAL-corrected-{name}.csv"
        if layout == "table":
            payload = _corrected_payload(name, warmup)
            table = pd.DataFrame(payload["trades"])
            return filename.replace(".csv", "-table.csv"), table.to_csv(index=False)
        return filename, frame.to_csv(index=False)
    if kind == "archive":
        book, frame = _archive_frame(str(spec.get("id")))
        tag = "NOT-REPLAYED-" if book["unreproducible"] else "HISTORICAL-"
        filename = f"{tag}{book['file']}"
        return filename, frame.to_csv(index=False)
    raise ValueError("export kind must be official, corrected, or archive")
