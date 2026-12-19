"""Local adapter. Every backtest figure comes from the engine package.

This module loads bundled CSVs, calls engine entry points, and shapes JSON
for the workbench. It does not reimplement volume cleaning, fills, or the
signal loop. Parameters the engine does not accept are rejected.
"""

from __future__ import annotations

import sys
import threading
import json
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(__file__).resolve().parents[1]
for entry in (WEB / ".pydeps", ROOT):
    text = str(entry)
    if entry.exists() and text not in sys.path:
        sys.path.insert(0, text)

import math

import pandas as pd

from engine.backtest import add_features, rerun_cap_modes as rerun_corrected_caps, run
from engine.clean import capped_volume
from engine.constants import (
    BORROW_ANNUAL,
    CAP_MULTIPLE,
    COST_GRID,
    COST_PER_SIDE,
    HOLD_BARS,
    ORIGINAL_BLACKOUT,
    SESSION_BLACKOUT,
    STOP,
    TARGET,
    THRESH_FLOOR,
)
from engine.costs import commission_grid, net_of_commission
from engine.data import load_bars, load_trades, trade_summary
from engine.diagnostics import cap_diagnostics, old_loop_with_cap
from engine.evaluate import buy_and_hold, by_regime, chronological_split
from engine.legacy import close_stop_features, rerun_cap_modes as rerun_legacy_caps, run_close_stops
from engine.params import CAP_EXPANDING, CAP_MODES, CAP_SAME_SESSION

BARS_FILE = "NVDA_v3_clean_bars.csv"
PRICE_TOL = 0.006
BLACKOUTS = ("none", "session", "handover")
BOOKS = ("corrected", "legacy")
EXPORT_LAYOUTS = ("engine", "table")
RULE_KEYS = ("stop", "target", "hold", "threshold", "cap_mode", "cap_multiple")
RUN_KEYS = {"blackout", "enforce_warmup", "book", *RULE_KEYS}
EXPORT_KEYS = {"kind", "layout", "format", "id", *RUN_KEYS}
# The engine rejects borrow kwargs. The breaker is still not a locked limit.
REJECTED_KEYS = frozenset(
    {
        "borrow",
        "borrow_annual",
        "breaker",
        "circuit_breaker",
        "daily_loss_limit",
        "daily_loss_enabled",
        "consecutive_stop_limit",
        "consecutive_stop_enabled",
    }
)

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
_RERUN_CACHE: OrderedDict = OrderedDict()
_RERUN_CACHE_MAX = 64
_LEGACY_CSV_COLUMNS = [
    "date",
    "signal_time",
    "side",
    "entry_idx",
    "exit_idx",
    "entry",
    "exit",
    "entry_raw",
    "exit_raw",
    "reason",
    "gross",
    "gross_pct",
    "net_pct",
]
_CORRECTED_CSV_COLUMNS = [
    "date",
    "signal_time",
    "signal_idx",
    "side",
    "entry_idx",
    "exit_idx",
    "close_exit_idx",
    "entry",
    "exit_stop",
    "exit_close",
    "reason_stop",
    "reason_close",
    "gross_stop",
    "gross_close",
    "net_stop",
    "net_close",
]


def _rerun_cache_get(key: str):
    if key in _RERUN_CACHE:
        _RERUN_CACHE.move_to_end(key)
        return _RERUN_CACHE[key]
    return None


def _rerun_cache_set(key: str, value) -> None:
    _RERUN_CACHE[key] = value
    _RERUN_CACHE.move_to_end(key)
    while len(_RERUN_CACHE) > _RERUN_CACHE_MAX:
        _RERUN_CACHE.popitem(last=False)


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


def _block_text(name: str) -> str:
    return {
        "none": "None",
        "session": "set(engine.constants.SESSION_BLACKOUT)",
        "handover": "set(engine.constants.ORIGINAL_BLACKOUT)",
    }[name]


def _literal(value) -> str:
    if isinstance(value, str):
        return repr(value)
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, int):
        return str(value)
    return format(float(value), ".12g")


def _kwarg_text(kwargs: dict) -> str:
    parts = [
        f"{key}={_literal(kwargs[key])}"
        for key in ("stop", "target", "hold", "threshold", "cap_multiple", "cap_mode")
        if key in kwargs
    ]
    if not parts:
        return ""
    return ", " + ", ".join(parts)


def _call_corrected(name: str, enforce_warmup: bool = True, kwargs: dict | None = None) -> str:
    block = _block_text(name)
    return (
        "engine.backtest.run(engine.data.load_bars("
        f"'{BARS_FILE}'), blackout={block}, "
        "cost_per_side=engine.constants.COST_PER_SIDE, "
        f"enforce_warmup={enforce_warmup}{_kwarg_text(kwargs or {})})"
    )


def _call_legacy(name: str, kwargs: dict | None = None) -> str:
    block = _block_text(name)
    return (
        "engine.legacy.run_close_stops(engine.data.load_bars("
        f"'{BARS_FILE}'), blackout={block}{_kwarg_text(kwargs or {})})"
    )


def _call_cap_rerun(book: str, name: str, enforce_warmup: bool, kwargs: dict) -> str:
    block = _block_text(name)
    if book == "legacy":
        return (
            "engine.legacy.rerun_cap_modes(engine.data.load_bars("
            f"'{BARS_FILE}'), blackout={block}{_kwarg_text(kwargs)})"
        )
    return (
        "engine.backtest.rerun_cap_modes(engine.data.load_bars("
        f"'{BARS_FILE}'), blackout={block}, "
        "cost_per_side=engine.constants.COST_PER_SIDE, "
        f"enforce_warmup={enforce_warmup}{_kwarg_text(kwargs)})"
    )


def _same_number(left, right) -> bool:
    return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-12)


def _as_positive(name: str, value) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive finite number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive finite number") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return number


def _as_hold(value) -> int:
    if isinstance(value, bool):
        raise ValueError("hold must be a positive integer number of bars")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("hold must be a positive integer number of bars")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("hold must be a positive integer number of bars") from exc
    if number < 1:
        raise ValueError("hold must be a positive integer number of bars")
    return number


def _as_cap_mode(value) -> str:
    mode = str(value)
    if mode not in CAP_MODES:
        raise ValueError(
            f"cap_mode must be one of {CAP_MODES}; "
            "same_session is the official full-session median and "
            "expanding is the causal median"
        )
    return mode


def _reject_keys(body: dict, allowed: set[str]) -> None:
    rejected = [key for key in body if key in REJECTED_KEYS or "borrow" in str(key)]
    if rejected:
        raise ValueError(f"rejected parameters: {', '.join(sorted(rejected))}")
    extra = sorted(set(body) - allowed)
    if extra:
        raise ValueError(f"rejected parameters: {', '.join(extra)}")


def _stable(kwargs: dict) -> str:
    parts = []
    for key in ("stop", "target", "hold", "threshold", "cap_multiple", "cap_mode"):
        if key not in kwargs:
            continue
        value = kwargs[key]
        if isinstance(value, float):
            parts.append(f"{key}={format(value, '.12g')}")
        else:
            parts.append(f"{key}={value}")
    return ",".join(parts)


def locked_rules() -> dict:
    """The engine's own constants. The page does not keep a second copy."""
    return {
        "stop": STOP,
        "target": TARGET,
        "hold": HOLD_BARS,
        "threshold": THRESH_FLOOR,
        "cap_multiple": CAP_MULTIPLE,
        "cap_modes": list(CAP_MODES),
        "legacy_cap_mode": CAP_SAME_SESSION,
        "corrected_cap_mode": CAP_EXPANDING,
    }


def rules_from_mapping(mapping: dict | None, *, book: str) -> dict:
    """Turn a request into engine kwargs.

    A value equal to the locked constant is omitted, so the no-argument
    official replay stays the no-argument call. At most one field may
    differ. ``cap_multiple`` other than the engine default is rejected.
    The legacy default cap is ``same_session`` and is omitted so the stored
    official columns are kept. The corrected default cap is ``expanding``.
    """
    if book not in BOOKS:
        raise ValueError(f"book must be one of {BOOKS}")
    mapping = mapping or {}
    supplied: dict = {}
    if mapping.get("stop") is not None:
        supplied["stop"] = _as_positive("stop", mapping["stop"])
    if mapping.get("target") is not None:
        supplied["target"] = _as_positive("target", mapping["target"])
    if mapping.get("hold") is not None:
        supplied["hold"] = _as_hold(mapping["hold"])
    if mapping.get("threshold") is not None:
        supplied["threshold"] = _as_positive("threshold", mapping["threshold"])
    if mapping.get("cap_mode") is not None:
        supplied["cap_mode"] = _as_cap_mode(mapping["cap_mode"])
    if mapping.get("cap_multiple") is not None:
        sent = _as_positive("cap_multiple", mapping["cap_multiple"])
        if not _same_number(sent, CAP_MULTIPLE):
            raise ValueError("cap_multiple stays on the engine default; this page does not sweep it")

    default_cap = CAP_EXPANDING if book == "corrected" else CAP_SAME_SESSION
    deviations: list[str] = []
    kwargs: dict = {}
    chosen_stop = supplied.get("stop", STOP)
    chosen_target = supplied.get("target", TARGET)
    chosen_hold = supplied.get("hold", HOLD_BARS)
    chosen_threshold = supplied.get("threshold", THRESH_FLOOR)
    chosen_cap = supplied.get("cap_mode", default_cap)
    if "stop" in supplied and not _same_number(chosen_stop, STOP):
        deviations.append("stop")
        kwargs["stop"] = chosen_stop
    if "target" in supplied and not _same_number(chosen_target, TARGET):
        deviations.append("target")
        kwargs["target"] = chosen_target
    if "hold" in supplied and chosen_hold != HOLD_BARS:
        deviations.append("hold")
        kwargs["hold"] = chosen_hold
    if "threshold" in supplied and not _same_number(chosen_threshold, THRESH_FLOOR):
        deviations.append("threshold")
        kwargs["threshold"] = chosen_threshold
    if chosen_cap != default_cap:
        deviations.append("cap_mode")
        kwargs["cap_mode"] = chosen_cap
    if len(deviations) > 1:
        raise ValueError(
            "an educational rerun changes one locked parameter at a time "
            f"({', '.join(deviations)}). The other fields stay on the engine defaults. "
            "This page does not search the sample."
        )
    return {
        "book": book,
        "kwargs": kwargs,
        "deviations": deviations,
        "cap_mode": chosen_cap,
        "stop": chosen_stop,
        "target": chosen_target,
        "hold": chosen_hold,
        "threshold": chosen_threshold,
        "cap_multiple": CAP_MULTIPLE,
        "locked": len(deviations) == 0,
    }


def _public_rules(rules: dict) -> dict:
    return {
        "book": rules["book"],
        "stop": rules["stop"],
        "target": rules["target"],
        "hold": rules["hold"],
        "threshold": rules["threshold"],
        "cap_multiple": rules["cap_multiple"],
        "cap_mode": rules["cap_mode"],
        "deviations": list(rules["deviations"]),
        "locked": rules["locked"],
        "defaults": locked_rules(),
    }


def _numeric_kwargs(rules: dict) -> dict:
    return {key: value for key, value in rules["kwargs"].items() if key != "cap_mode"}


def _legacy_is_official(name: str, rules: dict) -> bool:
    """The locked close-stop books are no-blackout and the handover calendar.

    Expanding, the corrected engine, the session calendar, and any changed
    stop, target, hold, or threshold are not those books.
    """
    numeric = [item for item in rules["deviations"] if item != "cap_mode"]
    return (
        rules["book"] == "legacy"
        and not numeric
        and rules["cap_mode"] == CAP_SAME_SESSION
        and name in ("none", "handover")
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


def _legacy_frame(name: str, rules: dict | None = None) -> pd.DataFrame:
    """No-argument replay when kwargs are empty. That is the locked official path."""
    kwargs = {} if rules is None else rules["kwargs"]
    with _LOCK:
        key = f"legacy:{name}" if not kwargs else f"legacy:{name}:{_stable(kwargs)}"
        if not kwargs:
            if key not in _CACHE:
                _CACHE[key] = run_close_stops(_bars_frame(), blackout_set(name))
            return _CACHE[key]
        cached = _rerun_cache_get(key)
        if cached is None:
            cached = run_close_stops(_bars_frame(), blackout_set(name), **kwargs)
            _rerun_cache_set(key, cached)
        return cached


def _corrected_frame(name: str, enforce_warmup: bool = True, rules: dict | None = None) -> pd.DataFrame:
    kwargs = {} if rules is None else rules["kwargs"]
    with _LOCK:
        suffix = _stable(kwargs)
        key = f"corrected:{name}:{int(bool(enforce_warmup))}" if not suffix else f"corrected:{name}:{int(bool(enforce_warmup))}:{suffix}"
        if not suffix:
            if key not in _CACHE:
                _CACHE[key] = run(
                    _bars_frame(),
                    blackout=blackout_set(name),
                    cost_per_side=COST_PER_SIDE,
                    enforce_warmup=bool(enforce_warmup),
                )
            return _CACHE[key]
        cached = _rerun_cache_get(key)
        if cached is None:
            cached = run(
                _bars_frame(),
                blackout=blackout_set(name),
                cost_per_side=COST_PER_SIDE,
                enforce_warmup=bool(enforce_warmup),
                **kwargs,
            )
            _rerun_cache_set(key, cached)
        return cached


def _cap_pair_frames(book: str, name: str, enforce_warmup: bool, rules: dict) -> dict:
    """Both cap modes of one rule set. Numeric overrides are shared. Cap mode is not."""
    numeric = _numeric_kwargs(rules)
    warm = int(bool(enforce_warmup)) if book == "corrected" else "na"
    key = f"pair:{book}:{name}:{warm}:{_stable(numeric)}"
    with _LOCK:
        if not numeric:
            if key not in _CACHE:
                if book == "legacy":
                    _CACHE[key] = rerun_legacy_caps(_bars_frame(), blackout_set(name))
                else:
                    _CACHE[key] = rerun_corrected_caps(
                        _bars_frame(),
                        blackout_set(name),
                        COST_PER_SIDE,
                        enforce_warmup=bool(enforce_warmup),
                    )
            return _CACHE[key]
        cached = _rerun_cache_get(key)
        if cached is None:
            if book == "legacy":
                cached = rerun_legacy_caps(_bars_frame(), blackout_set(name), **numeric)
            else:
                cached = rerun_corrected_caps(
                    _bars_frame(),
                    blackout_set(name),
                    COST_PER_SIDE,
                    enforce_warmup=bool(enforce_warmup),
                    **numeric,
                )
            _rerun_cache_set(key, cached)
        return cached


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


def _rule_levels(side: str, entry: float, stop: float = STOP, target: float = TARGET) -> dict:
    """Chart annotation of the stop and target passed to the engine. Not a fill.

    Fills stay on the prices the engine returned.
    """
    if side == "long":
        stop_level = entry * (1.0 - stop)
        target_level = entry * (1.0 + target)
    else:
        stop_level = entry * (1.0 + stop)
        target_level = entry * (1.0 - target)
    return {
        "stop_level": round(stop_level, 6),
        "target_level": round(target_level, 6),
    }


def _legacy_mode_summary(frame: pd.DataFrame) -> dict:
    if frame.empty:
        summary = _summarize([], [])
        summary["max_drawdown_pct"] = 0.0
        return summary
    dates = [str(value) for value in frame["date"]]
    times = [str(value) for value in frame["signal_time"]]
    nets = [float(value) for value in frame["net_pct"]]
    grosses = [float(value) for value in frame["gross_pct"]]
    summary = _summarize(nets, grosses)
    _curve, max_dd = _equity(dates, times, nets)
    summary["max_drawdown_pct"] = max_dd
    return summary


def _corrected_mode_summary(frame: pd.DataFrame) -> dict:
    """Stop-or-gap fill at the locked commission. Same reduction as the fee card."""
    if frame.empty:
        summary = _summarize([], [])
        summary["max_drawdown_pct"] = 0.0
        return summary
    dates = [str(value) for value in frame["date"]]
    times = [str(value) for value in frame["signal_time"]]
    grosses = [float(value) for value in frame["gross_stop"]]
    nets = [net_of_commission(gross, COST_PER_SIDE) * 100.0 for gross in grosses]
    gross_pct = [gross * 100.0 for gross in grosses]
    summary = _summarize(nets, gross_pct)
    _curve, max_dd = _equity(dates, times, nets)
    summary["max_drawdown_pct"] = max_dd
    return summary


def _cap_rerun_payload(book: str, name: str, enforce_warmup: bool, rules: dict) -> dict:
    frames = _cap_pair_frames(book, name, enforce_warmup, rules)
    modes = []
    for mode in (CAP_SAME_SESSION, CAP_EXPANDING):
        frame = frames[mode]
        summary = _legacy_mode_summary(frame) if book == "legacy" else _corrected_mode_summary(frame)
        mode_rules = dict(rules)
        mode_rules["cap_mode"] = mode
        official = _legacy_is_official(name, mode_rules) if book == "legacy" else False
        modes.append(
            {
                "cap_mode": mode,
                "official": official,
                "role": "official" if official else "diagnostic",
                "blackout": name,
                "trades": summary["trades"],
                "wins": summary["wins"],
                "win_rate": summary["win_rate"],
                "gross_pct": summary["gross_pct"],
                "net_pct": summary["net_pct"],
                "net_pct_2dp": summary["net_pct_2dp"],
                "fees_pct": summary["fees_pct"],
                "max_drawdown_pct": summary["max_drawdown_pct"],
            }
        )
    return {
        "official": False,
        "role": "cap_rerun",
        "book": book,
        "blackout": name,
        "source": "engine.legacy.rerun_cap_modes" if book == "legacy" else "engine.backtest.rerun_cap_modes",
        "call": _call_cap_rerun(book, name, enforce_warmup, _numeric_kwargs(rules)),
        "modes": modes,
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


def _official_payload(name: str, rules: dict | None = None) -> dict:
    rules = rules or rules_from_mapping({}, book="legacy")
    frame = _legacy_frame(name, rules)
    official = _legacy_is_official(name, rules)
    filename = {
        "none": "NVDA_v3_clean_noblackout_trades.csv",
        "handover": "NVDA_v3_clean_blackout_trades.csv",
    }.get(name) if official else None
    replay_matches = None
    stored = None
    if filename:
        stored = load_trades(filename)
        replay_matches = (
            not frame.empty
            and list(frame["signal_time"]) == list(stored["signal_time"])
            and list(frame["net_pct"]) == list(stored["net_pct"])
            and list(frame["side"]) == list(stored["side"])
        )
    if frame.empty:
        dates, times, nets, grosses = [], [], [], []
    else:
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
        levels = None if official else _rule_levels(rec.side, float(rec.entry), rules["stop"], rules["target"])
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
                "stop_level": None if levels is None else levels["stop_level"],
                "target_level": None if levels is None else levels["target_level"],
                "cum": curve[index]["cum"],
            }
        )
    book_id = "official-none" if name == "none" and official else "official-handover" if name == "handover" and official else f"legacy-{name}"
    return {
        "id": book_id,
        "shape": "legacy",
        "official": official,
        "role": "official" if official else "diagnostic",
        "blackout": name,
        "blackout_dates": _dates(name),
        "fill": "close_checked",
        "source": "engine.legacy.run_close_stops",
        "call": _call_legacy(name, rules["kwargs"]),
        "bundled_file": filename,
        "replay_matches_file": replay_matches,
        "cost_per_side": COST_PER_SIDE,
        "cost_pct": round(COST_PER_SIDE * 100.0, 2),
        "sessions_with_trades": len(set(dates)),
        "summary": summary,
        "equity": curve,
        "trades": rows,
        "rules": _public_rules(rules),
        "cap_rerun": _cap_rerun_payload("legacy", name, True, rules),
        "chart_vwap": "expanding_legacy" if rules["cap_mode"] == CAP_EXPANDING else "stored",
        "enforce_warmup": None,
    }


def _corrected_payload(name: str, enforce_warmup: bool = True, rules: dict | None = None) -> dict:
    rules = rules or rules_from_mapping({}, book="corrected")
    frame = _corrected_frame(name, enforce_warmup, rules)
    if frame.empty:
        dates, times, stop_gross, close_gross = [], [], [], []
    else:
        dates = [str(value) for value in frame["date"]]
        times = [str(value) for value in frame["signal_time"]]
        stop_gross = [float(value) for value in frame["gross_stop"]]
        close_gross = [float(value) for value in frame["gross_close"]]
    stop_view = _fill_views(stop_gross, dates, times)
    close_view = _fill_views(close_gross, dates, times)
    rows = []
    for index, rec in enumerate(frame.itertuples(index=False)):
        entry = float(rec.entry)
        levels = _rule_levels(rec.side, entry, rules["stop"], rules["target"])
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
                "levels_are": "annotation_of_the_stop_and_target_passed_to_the_engine_not_a_fill",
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
        "shape": "corrected",
        "official": False,
        "role": "diagnostic",
        "blackout": name,
        "blackout_dates": _dates(name),
        "source": "engine.backtest.run",
        "call": _call_corrected(name, enforce_warmup, rules["kwargs"]),
        "enforce_warmup": bool(enforce_warmup),
        "breaker": "off",
        "rules": _public_rules(rules),
        "cap_rerun": _cap_rerun_payload("corrected", name, enforce_warmup, rules),
        "chart_vwap": "same_session" if rules["cap_mode"] == CAP_SAME_SESSION else "causal",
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


def _same_session_vwap() -> list:
    """Corrected-engine VWAP when cap_mode is the official full-session median."""
    with _LOCK:
        if "vwap_same_session" not in _CACHE:
            frame = add_features(_bars_frame(), cap_mode=CAP_SAME_SESSION)
            _CACHE["vwap_same_session"] = frame["vwap"].to_numpy(dtype=float)
        return _CACHE["vwap_same_session"]


def _legacy_expanding_vwap() -> list:
    """Close-stop VWAP on the causal cap. The stored column is the full-session cap."""
    with _LOCK:
        if "vwap_legacy_expanding" not in _CACHE:
            bars = _bars_frame()
            volume = capped_volume(bars["vol_raw"], bars["date"].astype(str), CAP_MULTIPLE, CAP_EXPANDING)
            frame = close_stop_features(bars, volume)
            _CACHE["vwap_legacy_expanding"] = frame["vwap"].to_numpy(dtype=float)
        return _CACHE["vwap_legacy_expanding"]


def bars_payload() -> list:
    with _LOCK:
        if "bars_payload" in _CACHE:
            return _CACHE["bars_payload"]
        bars = _bars_frame()
        featured = _features()
        stored = bars["vwap"].to_numpy(dtype=float) if "vwap" in bars.columns else None
        causal = featured["vwap"].to_numpy(dtype=float)
        same_session = _same_session_vwap()
        expanding_legacy = _legacy_expanding_vwap()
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
                    _round(same_session[index], 6),
                    _round(expanding_legacy[index], 6),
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
            "id": "rule-parameters",
            "en": (
                "engine.backtest.run and engine.legacy.run_close_stops accept stop, target, hold, "
                "threshold, cap_multiple, and cap_mode. Omitting them keeps the locked constants: "
                "STOP, TARGET, HOLD_BARS, THRESH_FLOOR, and CAP_MULTIPLE. cap_mode is same_session "
                "(the official full-session median on the close-stop replay) or expanding (the causal "
                "median, not an official benchmark). This page can change one of those fields at a time "
                "and reruns both cap modes on the same bars. It does not sweep them. cap_multiple stays "
                "on the engine default. ATR_MULTIPLE, VOLUME_MULTIPLE, and MAX_COMPLETED_TRADES_PER_DAY "
                "are still not arguments. The circuit breaker is not passed: the engine has no "
                "precommitted limit, and this page does not invent one from the sample."
            ),
            "zh": (
                "engine.backtest.run 和 engine.legacy.run_close_stops 接受止损、止盈、持有根数、阈值下限、"
                "成交量封顶倍数和封顶方式。不传这些参数就沿用锁定常量：STOP、TARGET、HOLD_BARS、THRESH_FLOOR、CAP_MULTIPLE。"
                "封顶方式只有 same_session（收盘价止损回放上的正式全日中位数）和 expanding（因果中位数，不是正式基准）。"
                "本页一次只改其中一个字段，并在同一批 K 线上重放两种封顶。这里不做扫描。封顶倍数保持引擎默认。"
                "ATR 倍数、量倍数和每日笔数上限仍然不是参数。熔断不传入：引擎没有事先写定的阈值，本页也不会用这份样本去编一个。"
            ),
        },
        {
            "id": "cap-ab",
            "en": (
                "engine.legacy.rerun_cap_modes and engine.backtest.rerun_cap_modes rerun one rule set "
                "under same_session and expanding on NVDA_v3_clean_bars.csv. Expanding is a diagnostic. "
                "same_session inside the corrected engine is also not the official +0.03% / +0.37% account. "
                "engine.diagnostics.cap_diagnostics still shows the older four-way table on "
                "NVDA_v2_expanded_bars.csv, including prior_day. prior_day is not a cap_mode run() accepts. "
                "Those rows are not the official account. The volume chart is vol_raw, vol_lookahead, and "
                "vol_causal from add_features."
            ),
            "zh": (
                "engine.legacy.rerun_cap_modes 和 engine.backtest.rerun_cap_modes 会在 NVDA_v3_clean_bars.csv 上"
                "用同一套规则重放 same_session 和 expanding。expanding 是诊断。修正引擎里的 same_session 也不是"
                "正式账户的 +0.03% / +0.37%。engine.diagnostics.cap_diagnostics 仍在 NVDA_v2_expanded_bars.csv 上"
                "显示旧的四种封顶，其中包含 prior_day。prior_day 不是 run() 接受的 cap_mode。这些行都不是正式账户。"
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
            "hold": HOLD_BARS,
            "threshold": THRESH_FLOOR,
            "cap_multiple": CAP_MULTIPLE,
            "cap_modes": list(CAP_MODES),
            "legacy_cap_mode": CAP_SAME_SESSION,
            "corrected_cap_mode": CAP_EXPANDING,
            "cost_grid": list(COST_GRID),
            "cost_per_side": COST_PER_SIDE,
            "borrow_annual": BORROW_ANNUAL,
            "blackouts": {name: _dates(name) for name in BLACKOUTS},
            "rules": locked_rules(),
        },
        "official": [_official_payload("none"), _official_payload("handover")],
        "diagnostic": _corrected_payload("none", True),
        "cap_variants": cap_variant_books(),
        "caps": _cap_summary(),
        "archive": archive_index(),
        "gaps": _gaps(),
    }


def run_payload(blackout: str, enforce_warmup: bool = True, book: str = "corrected", rules: dict | None = None) -> dict:
    if blackout not in BLACKOUTS:
        raise ValueError(f"blackout must be one of {BLACKOUTS}")
    if book not in BOOKS:
        raise ValueError(f"book must be one of {BOOKS}")
    warmup = _warmup_flag(enforce_warmup)
    chosen = rules if rules is not None else rules_from_mapping({}, book=book)
    if chosen["book"] != book:
        raise ValueError("rules do not match the requested book")
    if book == "legacy":
        payload = _official_payload(blackout, chosen)
    else:
        payload = _corrected_payload(blackout, warmup, chosen)
    payload["sample"] = _sample_payload(_bars_frame())
    return payload


def run_request(body: dict) -> dict:
    """POST /api/run. Unknown keys and borrow kwargs are rejected before the engine."""
    if not isinstance(body, dict):
        raise ValueError("JSON object required")
    _reject_keys(body, RUN_KEYS)
    blackout = str(body.get("blackout", "none"))
    book = str(body.get("book", "corrected"))
    warmup = _warmup_flag(body.get("enforce_warmup", True))
    rules = rules_from_mapping(body, book=book)
    return run_payload(blackout, warmup, book, rules)


def export_csv(spec: dict) -> tuple[str, str]:
    if not isinstance(spec, dict):
        raise ValueError("JSON object required")
    _reject_keys(spec, EXPORT_KEYS)
    kind = spec.get("kind")
    layout = spec.get("layout", "engine")
    if layout not in EXPORT_LAYOUTS:
        raise ValueError(f"layout must be one of {EXPORT_LAYOUTS}")
    if kind == "official":
        name = spec.get("blackout", "none")
        if name not in ("none", "handover"):
            raise ValueError("official export blackout must be none or handover")
        rules = rules_from_mapping(spec, book="legacy")
        if not _legacy_is_official(name, rules):
            raise ValueError("official export only allows the locked close-stop parameters")
        frame = _legacy_frame(name, rules)
        filename = f"OFFICIAL-legacy-{name}.csv"
        out = pd.DataFrame(columns=_LEGACY_CSV_COLUMNS) if frame.empty else frame
        return filename, out.to_csv(index=False)
    if kind == "legacy":
        name = spec.get("blackout", "none")
        if name not in BLACKOUTS:
            raise ValueError(f"blackout must be one of {BLACKOUTS}")
        rules = rules_from_mapping(spec, book="legacy")
        if _legacy_is_official(name, rules):
            frame = _legacy_frame(name, rules)
            out = pd.DataFrame(columns=_LEGACY_CSV_COLUMNS) if frame.empty else frame
            return f"OFFICIAL-legacy-{name}.csv", out.to_csv(index=False)
        frame = _legacy_frame(name, rules)
        filename = f"NOT-OFFICIAL-legacy-{rules['cap_mode']}-{name}.csv"
        if layout == "table":
            payload = _official_payload(name, rules)
            table = pd.DataFrame(payload["trades"]) if payload["trades"] else pd.DataFrame(columns=_LEGACY_CSV_COLUMNS)
            return filename.replace(".csv", "-table.csv"), table.to_csv(index=False)
        out = pd.DataFrame(columns=_LEGACY_CSV_COLUMNS) if frame.empty else frame
        return filename, out.to_csv(index=False)
    if kind == "corrected":
        name = spec.get("blackout", "none")
        if name not in BLACKOUTS:
            raise ValueError(f"blackout must be one of {BLACKOUTS}")
        warmup = _warmup_flag(spec.get("enforce_warmup", True))
        rules = rules_from_mapping(spec, book="corrected")
        frame = _corrected_frame(name, warmup, rules)
        filename = f"NOT-OFFICIAL-corrected-{rules['cap_mode']}-{name}.csv"
        if layout == "table":
            payload = _corrected_payload(name, warmup, rules)
            table = pd.DataFrame(payload["trades"]) if payload["trades"] else pd.DataFrame(columns=_CORRECTED_CSV_COLUMNS)
            return filename.replace(".csv", "-table.csv"), table.to_csv(index=False)
        out = pd.DataFrame(columns=_CORRECTED_CSV_COLUMNS) if frame.empty else frame
        return filename, out.to_csv(index=False)
    if kind == "archive":
        book, frame = _archive_frame(str(spec.get("id")))
        tag = "NOT-REPLAYED-" if book["unreproducible"] else "HISTORICAL-"
        filename = f"{tag}{book['file']}"
        return filename, frame.to_csv(index=False)
    raise ValueError("export kind must be official, legacy, corrected, or archive")


def _snapshot_meta() -> dict:
    first = _bars_frame().iloc[0]
    return {
        "snapshot_sha256": str(first["snapshot_sha256"]),
        "snapshot_source": str(first["snapshot_source"]),
        "snapshot_timestamp": str(first["snapshot_timestamp"]),
        "feed": str(first["feed"]),
    }


def _export_report_data(spec: dict) -> tuple[str, dict]:
    kind = spec.get("kind")
    if kind not in ("official", "legacy", "corrected"):
        raise ValueError("report export kind must be official, legacy, or corrected")
    snap = _snapshot_meta()
    if kind in ("official", "legacy"):
        name = str(spec.get("blackout", "none"))
        if kind == "official" and name not in ("none", "handover"):
            raise ValueError("official export blackout must be none or handover")
        if name not in BLACKOUTS:
            raise ValueError(f"blackout must be one of {BLACKOUTS}")
        rules = rules_from_mapping(spec, book="legacy")
        official = _legacy_is_official(name, rules)
        if kind == "official" and not official:
            raise ValueError("official export only allows the locked close-stop parameters")
        payload = _official_payload(name, rules)
        stem = f"OFFICIAL-legacy-{name}" if official else f"NOT-OFFICIAL-legacy-{rules['cap_mode']}-{name}"
        summary = {
            **payload["summary"],
            "source_column": "net_pct",
            "published_sum_pct": payload["summary"]["net_pct"],
            "published_sum_pct_2dp": payload["summary"]["net_pct_2dp"],
        }
        report = {
            "official": official,
            "role": "official" if official else "diagnostic",
            "engine": "engine.legacy.run_close_stops",
            "book": "legacy",
            "blackout": name,
            "rules": {
                "stop": rules["stop"],
                "target": rules["target"],
                "hold": rules["hold"],
                "threshold": rules["threshold"],
                "cap_multiple": rules["cap_multiple"],
                "cap_mode": rules["cap_mode"],
            },
            "enforce_warmup": None,
            "cost_per_side": list(COST_GRID),
            "borrow_annual": BORROW_ANNUAL,
            **snap,
            "trade_count": int(payload["summary"]["trades"]),
            "summary": summary,
            "trades": payload["trades"],
        }
        return stem, report

    name = str(spec.get("blackout", "none"))
    if name not in BLACKOUTS:
        raise ValueError(f"blackout must be one of {BLACKOUTS}")
    warmup = _warmup_flag(spec.get("enforce_warmup", True))
    rules = rules_from_mapping(spec, book="corrected")
    payload = _corrected_payload(name, warmup, rules)
    stem = f"NOT-OFFICIAL-corrected-{rules['cap_mode']}-{name}"
    stop_03 = payload["fills"]["stop"]["by_cost"][cost_key(COST_PER_SIDE)]
    close_03 = payload["fills"]["close"]["by_cost"][cost_key(COST_PER_SIDE)]
    summary = {
        "trades": int(payload["trade_count"]),
        "source_column": "net_stop",
        "close_source_column": "net_close",
        "published_sum_pct": stop_03["net_pct"],
        "published_sum_pct_2dp": stop_03["net_pct_2dp"],
        "close_published_sum_pct": close_03["net_pct"],
        "close_published_sum_pct_2dp": close_03["net_pct_2dp"],
        "fee_grid_stop": payload["fee_grid_stop"],
        "fee_grid_close": payload["fee_grid_close"],
    }
    report = {
        "official": False,
        "role": "diagnostic",
        "engine": "engine.backtest.run",
        "book": "corrected",
        "blackout": name,
        "rules": {
            "stop": rules["stop"],
            "target": rules["target"],
            "hold": rules["hold"],
            "threshold": rules["threshold"],
            "cap_multiple": rules["cap_multiple"],
            "cap_mode": rules["cap_mode"],
        },
        "enforce_warmup": bool(warmup),
        "cost_per_side": list(COST_GRID),
        "borrow_annual": BORROW_ANNUAL,
        **snap,
        "trade_count": int(payload["trade_count"]),
        "summary": summary,
        "trades": payload["trades"],
    }
    return stem, report


def export_report(spec: dict) -> tuple[str, str, str]:
    """Export trades CSV, reproducible JSON report, or one-row summary CSV."""
    if not isinstance(spec, dict):
        raise ValueError("JSON object required")
    _reject_keys(spec, EXPORT_KEYS)
    fmt = str(spec.get("format", "csv"))
    if fmt == "csv":
        filename, text = export_csv(spec)
        return filename, text, "text/csv; charset=utf-8"
    if fmt not in ("json", "summary_csv"):
        raise ValueError("export format must be csv, json, or summary_csv")
    stem, report = _export_report_data(spec)
    if fmt == "json":
        text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        return f"{stem}-report.json", text, "application/json; charset=utf-8"
    row = {
        "official": report["official"],
        "role": report["role"],
        "engine": report["engine"],
        "book": report["book"],
        "blackout": report["blackout"],
        "trades": report["trade_count"],
        "published_sum_pct": report["summary"]["published_sum_pct"],
        "published_sum_pct_2dp": report["summary"]["published_sum_pct_2dp"],
        "source_column": report["summary"]["source_column"],
        "snapshot_sha256": report["snapshot_sha256"],
        "snapshot_source": report["snapshot_source"],
        "snapshot_timestamp": report["snapshot_timestamp"],
        "feed": report["feed"],
    }
    csv_text = pd.DataFrame([row]).to_csv(index=False)
    return f"{stem}-summary.csv", csv_text, "text/csv; charset=utf-8"
