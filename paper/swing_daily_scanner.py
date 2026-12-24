"""Independent freeze lock & End-of-Day Daily Swing Signal Scanner (S&P 100).

Locks ``engine/swing_library.py``, ``engine/swing_data.py``, and
``engine/sp100_daily_eval.py`` independently from V15's ``v15_freeze.json`` and
5m ``library_freeze.json``. After US market close, runs strictly causal Weekly +
Daily Brooks H2/L2 (``BROOKS_SWING_2R``) and ICT Weekly-Bias Daily FVG
(``ICT_SWING_1R``) across the S&P 100 universe and outputs actionable next-day
order intents and active positions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pandas as pd

from engine.fangfangtu_batch import digest
from engine.sp100_daily_eval import SP100_UNIVERSE
from engine.swing_data import fetch_yahoo_series
from engine.swing_library import (
    EMA_ALPHA,
    MAX_PULLBACK_BARS,
    simulate_brooks_swing,
    simulate_ict_swing,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SWING_FREEZE_PATH = REPO_ROOT / "docs/library-results/swing_daily_freeze.json"

SWING_FROZEN_FILES = (
    "engine/swing_library.py",
    "engine/swing_data.py",
    "engine/sp100_daily_eval.py",
    "engine/ict_2022_library.py",
    "engine/fangfangtu_patterns.py",
    "engine/fangfangtu_timing.py",
)


class SwingFreezeViolationError(RuntimeError):
    """Raised when swing engine code diverges from swing_daily_freeze.json."""


def _canonical_sha256(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_swing_freeze(repo_root: Path = REPO_ROOT) -> dict:
    hashes = {}
    for rel in SWING_FROZEN_FILES:
        p = repo_root / rel
        if not p.is_file():
            raise SwingFreezeViolationError(f"Missing frozen file: {rel}")
        hashes[rel] = digest(p)
    body = {
        "schema": "swing_daily_freeze_v1",
        "timeframe": "1d",
        "htf": "1w",
        "strategies": ["BROOKS_SWING_2R", "ICT_SWING_1R"],
        "universe_size": len(SP100_UNIVERSE),
        "universe": list(SP100_UNIVERSE),
        "ema_alpha": EMA_ALPHA,
        "max_pullback_bars": MAX_PULLBACK_BARS,
        "cost_per_side": 0.0003,
        "source_sha256": hashes,
    }
    body["freeze_sha256"] = _canonical_sha256(body)
    return body


def write_swing_freeze(path: Path = DEFAULT_SWING_FREEZE_PATH) -> dict:
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"Swing freeze already exists at {path}")
    manifest = build_swing_freeze()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def verify_swing_freeze(path: Path = DEFAULT_SWING_FREEZE_PATH) -> dict:
    path = Path(path)
    if not path.exists():
        raise SwingFreezeViolationError(f"Missing swing freeze manifest: {path}")
    locked = json.loads(path.read_text(encoding="utf-8"))
    rec = locked.get("freeze_sha256")
    without = {k: v for k, v in locked.items() if k != "freeze_sha256"}
    if not rec or _canonical_sha256(without) != rec:
        raise SwingFreezeViolationError(f"Self-hash mismatch in {path}")
    current = build_swing_freeze()
    for field in sorted((locked.keys() | current.keys()) - {"freeze_sha256"}):
        if field not in locked or field not in current or locked[field] != current[field]:
            raise SwingFreezeViolationError(f"Swing freeze violation: {field} changed")
    return locked


def scan_symbol_eod(
    df: pd.DataFrame,
    symbol: str,
    *,
    risk_per_trade: float = 0.01,
    max_slot_notional: float = 0.20,
) -> dict:
    """Return latest completed date, any open positions, and next-day pending signals."""
    if df.empty or len(df) < 30:
        return {"symbol": symbol, "last_date": None, "open": [], "pending": []}
    last_date = str(df.index[-1].date())
    open_list = []
    for fn, v in (
        (simulate_brooks_swing, "BROOKS_SWING_2R"),
        (simulate_ict_swing, "ICT_SWING_1R"),
    ):
        tr = fn(df, symbol, "1d", v, cost_per_side=0.0003, conservative=True)
        for t in tr:
            if t["reason"] == "end_of_data":
                open_list.append(
                    dict(
                        version=v,
                        symbol=symbol,
                        side=t["side"],
                        entry_date=t["entry_date"],
                        entry=round(t["entry"], 2),
                        stop=round(t["initial_stop"], 2),
                        target=round(t["target"], 2) if t["target"] is not None else None,
                        last_close=round(t["exit"], 2),
                        unrealized_pct=round(t["raw_gross"] * 100, 2),
                    )
                )

    # Check if the very last completed bar generated a next-day Brooks H2/L2 signal
    # by appending a synthetic dummy next bar that doesn't trigger, or inspecting last bar state:
    # Cleanest causal check: append one neutral probe bar at last_close; if a trade triggers
    # inside a +/-15% range on that synthetic bar, we know an order was resting on bar -1!
    last_c = float(df["close"].iat[-1])
    next_dt = df.index[-1] + pd.offsets.BDay(1)
    pending_list = []

    # Probe Brooks buy-stop (spike up) & sell-stop (spike down)
    for probe_side, o_px, h_px, l_px, c_px in [
        ("long", last_c, last_c * 1.15, last_c * 0.9999, last_c * 1.05),
        ("short", last_c, last_c * 1.0001, last_c * 0.85, last_c * 0.95),
    ]:
        probe = pd.concat(
            [df, pd.DataFrame([[o_px, h_px, l_px, c_px]], index=[next_dt], columns=["open", "high", "low", "close"])]
        )
        tr = simulate_brooks_swing(probe, symbol, "1d", "BROOKS_SWING_2R", cost_per_side=0.0003, conservative=True)
        for t in tr:
            if t["entry_date"] == str(next_dt.date()) and t["side"] == probe_side:
                stop_pct = abs(t["entry"] - t["initial_stop"]) / t["entry"]
                notional = min(risk_per_trade / stop_pct, max_slot_notional) if stop_pct > 0 else 0.0
                pending_list.append(
                    dict(
                        version="BROOKS_SWING_2R",
                        symbol=symbol,
                        order_type="STOP",
                        side=t["side"],
                        as_of=last_date,
                        entry=round(t["entry"], 2),
                        stop=round(t["initial_stop"], 2),
                        target=round(t["target"], 2) if t["target"] is not None else None,
                        stop_pct=round(stop_pct * 100, 2),
                        notional_pct=round(notional * 100, 1),
                    )
                )

    # Probe ICT resting limit order (dip down for buy limit, pop up for sell limit)
    for probe_side, o_px, h_px, l_px, c_px in [
        ("long", last_c, last_c * 1.0001, last_c * 0.90, last_c * 0.99),
        ("short", last_c, last_c * 1.10, last_c * 0.9999, last_c * 1.01),
    ]:
        probe = pd.concat(
            [df, pd.DataFrame([[o_px, h_px, l_px, c_px]], index=[next_dt], columns=["open", "high", "low", "close"])]
        )
        tr = simulate_ict_swing(probe, symbol, "1d", "ICT_SWING_1R", cost_per_side=0.0003, conservative=True)
        for t in tr:
            if t["entry_date"] == str(next_dt.date()) and t["side"] == probe_side:
                stop_pct = abs(t["entry"] - t["initial_stop"]) / t["entry"]
                notional = min(risk_per_trade / stop_pct, max_slot_notional) if stop_pct > 0 else 0.0
                pending_list.append(
                    dict(
                        version="ICT_SWING_1R",
                        symbol=symbol,
                        order_type="LIMIT",
                        side=t["side"],
                        as_of=last_date,
                        entry=round(t["entry"], 2),
                        stop=round(t["initial_stop"], 2),
                        target=round(t["target"], 2) if t["target"] is not None else None,
                        stop_pct=round(stop_pct * 100, 2),
                        notional_pct=round(notional * 100, 1),
                    )
                )

    return {"symbol": symbol, "last_date": last_date, "open": open_list, "pending": pending_list}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("freeze-init", help="Write swing_daily_freeze.json once")
    p_init.add_argument("--freeze", type=Path, default=DEFAULT_SWING_FREEZE_PATH)

    p_chk = sub.add_parser("freeze-check", help="Verify swing_daily_freeze.json lock")
    p_chk.add_argument("--freeze", type=Path, default=DEFAULT_SWING_FREEZE_PATH)

    p_scan = sub.add_parser("scan", help="Scan S&P 100 end-of-day signals")
    p_scan.add_argument("--freeze", type=Path, default=DEFAULT_SWING_FREEZE_PATH)
    p_scan.add_argument("--cache", type=Path, default=Path("results/swing-cache"))
    p_scan.add_argument("--risk", type=float, default=0.01)

    args = parser.parse_args()
    if args.cmd == "freeze-init":
        m = write_swing_freeze(args.freeze)
        print(f"Written swing freeze lock: {args.freeze} (sha256={m['freeze_sha256']})")
        return
    if args.cmd == "freeze-check":
        m = verify_swing_freeze(args.freeze)
        print(f"Swing freeze OK: {m['freeze_sha256']}")
        return
    if args.cmd == "scan":
        m = verify_swing_freeze(args.freeze)
        open_all, pend_all = [], []
        last_dates = set()
        for sym in SP100_UNIVERSE:
            try:
                df = fetch_yahoo_series(sym, "1d", "10y", args.cache)
            except Exception:
                continue
            res = scan_symbol_eod(df, sym, risk_per_trade=args.risk)
            if res["last_date"]:
                last_dates.add(res["last_date"])
            open_all.extend(res["open"])
            pend_all.extend(res["pending"])
        print(f"Swing Daily Scan OK | freeze={m['freeze_sha256'][:12]} | last_close={max(last_dates) if last_dates else 'N/A'}")
        print(f"\nActive open positions ({len(open_all)}):")
        if open_all:
            print(pd.DataFrame(open_all).to_string(index=False))
        else:
            print("  (none)")
        print(f"\nPending next-session orders ({len(pend_all)}):")
        if pend_all:
            print(pd.DataFrame(pend_all).to_string(index=False))
        else:
            print("  (none)")


if __name__ == "__main__":
    main()
