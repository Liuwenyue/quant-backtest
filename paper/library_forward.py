"""Frozen strict-library (ICT_LIB_1R + BROOKS_RUNNER) forward OOS tracker.

Runs independently alongside ``paper/fangfangtu_forward.py`` without touching
V15's freeze lock or ledger.

Key guarantees:
- Cryptographically verifies ``docs/library-results/library_freeze.json`` first.
- Seeds cross-session state (ICT multi-day ``daily_hist`` / ``prev_bars`` and
  Brooks continuous M5/60m EMA20 / PDH / PDL) strictly causally from the pinned
  14-session warmup window (2026-11-30..2026-12-17) in ``results/fft-cache/``.
- Evaluates & records ONLY unseen sessions strictly after ``2026-12-17``.
- Reuses existing immutable Yahoo snapshots from ``results/fft-forward/yahoo/snapshots/``
  read-only (never mutating V15's folder), and optionally downloads newly closed
  NYSE sessions into ``results/library-forward/yahoo/snapshots/`` when ``--fetch``
  is passed.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from engine.brooks_library import CrossSessionState
from engine.brooks_library import run_day as brooks_run_day
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_batch import digest
from engine.fangfangtu_compare import session_rows
from engine.fangfangtu_expand import PRICE, grid, portfolio_curve, yahoo
from engine.fangfangtu_patterns import aggregate
from engine.ict_2022_library import daily_bias
from engine.ict_2022_library import run_day as ict_run_day
from paper.fangfangtu_forward import (
    DEFAULT_CACHE_DIR,
    DEFAULT_FORWARD_ROOT,
    DEFAULT_RECENT_SHA,
    _parse_yahoo_json,
    completed_forward_sessions,
    fetch_yahoo_day,
)
from paper.library_freeze import (
    DEFAULT_LIBRARY_FREEZE_PATH,
    REPO_ROOT,
    TRACKED_LIBRARY_VERSIONS,
    verify_library_freeze,
    write_library_freeze,
)

DEFAULT_LIBRARY_FORWARD_ROOT = REPO_ROOT / "results/library-forward/yahoo"
WARMUP_START = "2026-11-30"
WARMUP_END = "2026-12-17"


def _load_warmup_frames(
    symbols: tuple[str, ...],
    cache_dir: Path,
    recent_sha_path: Path,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DatetimeIndex], dict[str, str]]:
    """Load pinned 2026-11-30..2026-12-17 sessions solely for causal state warmup."""
    warmup_cal = grid(WARMUP_START, WARMUP_END)
    pinned = (
        json.loads(recent_sha_path.read_text(encoding="utf-8"))
        if recent_sha_path.exists()
        else {}
    )
    frames: dict[str, pd.DataFrame] = {}
    hashes: dict[str, str] = {}
    for sym in symbols:
        manifest: dict[str, str] = {}
        df = yahoo(cache_dir, sym, manifest)
        for name, sha in manifest.items():
            if sym in DEFAULT_SYMBOLS and name in pinned and pinned[name] != sha:
                raise ValueError(f"Pinned warmup snapshot mismatch for {name}")
            hashes[name] = sha
        frames[sym] = df[PRICE].sort_index()
    return frames, warmup_cal, hashes


def _discover_archived_dates(
    symbols: tuple[str, ...],
    shared_snap_dir: Path,
    local_snap_dir: Path,
    research_end_date: str,
) -> list[str]:
    """Return all dates > research_end_date where every symbol has a local JSON snapshot."""
    per_sym: list[set[str]] = []
    for sym in symbols:
        dates_s: set[str] = set()
        for folder in (shared_snap_dir, local_snap_dir):
            if not folder.exists():
                continue
            for p in folder.glob(f"{sym}_*.json"):
                day = p.stem.split("_", 1)[1]
                if day > research_end_date:
                    dates_s.add(day)
        per_sym.append(dates_s)
    if not per_sym:
        return []
    return sorted(set.intersection(*per_sym))


def run_library_forward(
    *,
    symbols: tuple[str, ...] = DEFAULT_SYMBOLS,
    start_date: str | None = None,
    end_date: str | None = None,
    fetch: bool = False,
    out_dir: Path = DEFAULT_LIBRARY_FORWARD_ROOT,
    shared_snap_dir: Path = DEFAULT_FORWARD_ROOT / "yahoo/snapshots",
    cache_dir: Path = DEFAULT_CACHE_DIR,
    freeze_path: Path = DEFAULT_LIBRARY_FREEZE_PATH,
    recent_sha_path: Path = DEFAULT_RECENT_SHA,
    now_utc: datetime | None = None,
    fetcher=None,
) -> dict:
    """Replay frozen ICT_LIB_1R, ICT_LIB_2R, BROOKS_RUNNER, and BLEND_50_50 forward."""
    freeze = verify_library_freeze(freeze_path)
    research_end = freeze["research_end_date"]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    local_snap_dir = out / "snapshots"

    archived_dates = _discover_archived_dates(
        symbols, Path(shared_snap_dir), local_snap_dir, research_end
    )
    if fetch or fetcher is not None:
        target_dates = completed_forward_sessions(
            start_date, end_date, research_end_date=research_end, now_utc=now_utc
        )
        all_dates = sorted(set(archived_dates) | set(target_dates))
    else:
        all_dates = archived_dates
        if start_date:
            all_dates = [d for d in all_dates if d >= start_date]
        if end_date:
            all_dates = [d for d in all_dates if d <= end_date]

    if not all_dates:
        raise ValueError(
            f"No forward sessions found after {research_end} for symbols {symbols}"
        )

    warmup_frames, warmup_cal, warmup_hashes = _load_warmup_frames(
        symbols, Path(cache_dir), Path(recent_sha_path)
    )
    full_cal = dict(warmup_cal)
    snap_hashes: dict[str, str] = {}
    per_symbol_parts: dict[str, list[pd.DataFrame]] = {
        s: [warmup_frames[s]] for s in symbols
    }

    for day in all_dates:
        full_cal.update(grid(day, day))
        for sym in symbols:
            snap_name = f"{sym}_{day}.json"
            if fetcher is not None:
                df, sha = fetcher(sym, day, local_snap_dir)
                snap_hashes[f"{sym}_{day}.custom"] = sha
            elif (Path(shared_snap_dir) / snap_name).is_file():
                p = Path(shared_snap_dir) / snap_name
                df, sha = _parse_yahoo_json(p, sym, day), digest(p)
                snap_hashes[snap_name] = sha
            elif (local_snap_dir / snap_name).is_file():
                p = local_snap_dir / snap_name
                df, sha = _parse_yahoo_json(p, sym, day), digest(p)
                snap_hashes[snap_name] = sha
            elif fetch:
                df, sha = fetch_yahoo_day(sym, day, local_snap_dir)
                snap_hashes[snap_name] = sha
            else:
                raise FileNotFoundError(
                    f"Missing forward snapshot {snap_name} (pass --fetch to download)"
                )
            per_symbol_parts[sym].append(df[PRICE])

    fwd_set = set(all_dates)
    fwd_cal = {d: full_cal[d] for d in all_dates}
    trade_rows: list[dict] = []
    daily_rows: list[dict] = []
    warmup_counts: dict[str, int] = {}

    for sym in symbols:
        combined = pd.concat(per_symbol_parts[sym]).sort_index()
        combined = combined[~combined.index.duplicated(keep="last")]
        ict_hist: list[dict] = []
        ict_prev_bars = None
        brooks_state = CrossSessionState()
        warmed = 0

        for day, rows, reason, reset in session_rows(combined, full_cal):
            if reset or reason:
                ict_hist = []
                ict_prev_bars = None
                brooks_state = CrossSessionState()
            if reason:
                continue

            rows_t = rows.assign(time=rows.index.strftime("%H:%M"))
            if day not in fwd_set:
                # Warmup session: update cross-session state only, emit zero forward records.
                bars_today, _ = aggregate(rows_t)
                ict_hist.append(
                    dict(
                        o=bars_today[0].o,
                        h=max(b.h for b in bars_today),
                        l=min(b.l for b in bars_today),
                        c=bars_today[-1].c,
                    )
                )
                ict_prev_bars = bars_today
                _, _, _, brooks_state = brooks_run_day(
                    rows_t, brooks_state, "BROOKS_RUNNER"
                )
                warmed += 1
                continue

            bias, up_d, dn_d = daily_bias(ict_hist)
            ict_1r_daily = None
            for v in ("ICT_LIB_1R", "ICT_LIB_2R"):
                d_trades, d_alt, _ = ict_run_day(
                    rows_t, bias, up_d, dn_d, v, prev_bars=ict_prev_bars
                )
                for r in d_trades:
                    trade_rows.append(dict(r, version=v, symbol=sym, date=day))
                row_d = dict(
                    version=v,
                    symbol=sym,
                    date=day,
                    trades=len(d_trades),
                    gross=sum(t["gross"] for t in d_trades),
                    net=sum(t["net"] for t in d_trades),
                    one_tick=sum(t["net_tick"] for t in d_trades),
                    low_first=sum(t["net"] for t in d_alt),
                    ambiguous=sum(t["ambiguous"] for t in d_trades),
                )
                daily_rows.append(row_d)
                if v == "ICT_LIB_1R":
                    ict_1r_daily = row_d

            bars_today, _ = aggregate(rows_t)
            ict_hist.append(
                dict(
                    o=bars_today[0].o,
                    h=max(b.h for b in bars_today),
                    l=min(b.l for b in bars_today),
                    c=bars_today[-1].c,
                )
            )
            ict_prev_bars = bars_today

            b_trades, b_alt, _, brooks_state = brooks_run_day(
                rows_t, brooks_state, "BROOKS_RUNNER"
            )
            for r in b_trades:
                trade_rows.append(dict(r, version="BROOKS_RUNNER", symbol=sym, date=day))
            brk_daily = dict(
                version="BROOKS_RUNNER",
                symbol=sym,
                date=day,
                trades=len(b_trades),
                gross=sum(t["gross"] for t in b_trades),
                net=sum(t["net"] for t in b_trades),
                one_tick=sum(t["net_tick"] for t in b_trades),
                low_first=sum(t["net"] for t in b_alt),
                ambiguous=sum(t["ambiguous"] for t in b_trades),
            )
            daily_rows.append(brk_daily)

            # 50/50 Blend daily row
            daily_rows.append(
                dict(
                    version="BLEND_50_50",
                    symbol=sym,
                    date=day,
                    trades=ict_1r_daily["trades"] + brk_daily["trades"],
                    gross=0.5 * ict_1r_daily["gross"] + 0.5 * brk_daily["gross"],
                    net=0.5 * ict_1r_daily["net"] + 0.5 * brk_daily["net"],
                    one_tick=0.5 * ict_1r_daily["one_tick"] + 0.5 * brk_daily["one_tick"],
                    low_first=0.5 * ict_1r_daily["low_first"] + 0.5 * brk_daily["low_first"],
                    ambiguous=ict_1r_daily["ambiguous"] + brk_daily["ambiguous"],
                )
            )
        warmup_counts[sym] = warmed

    trades_df = pd.DataFrame(trade_rows)
    daily_df = pd.DataFrame(daily_rows)

    summary_rows = []
    curve_parts = []
    for v in TRACKED_LIBRARY_VERSIONS:
        vd = daily_df[daily_df.version == v]
        vt = (
            trades_df[trades_df.version == v]
            if not trades_df.empty and v != "BLEND_50_50"
            else (
                trades_df[trades_df.version.isin(("ICT_LIB_1R", "BROOKS_RUNNER"))]
                if not trades_df.empty and v == "BLEND_50_50"
                else pd.DataFrame()
            )
        )
        for s in (*symbols, "portfolio"):
            d = vd if s == "portfolio" else vd[vd.symbol == s]
            t = vt if s == "portfolio" or vt.empty else vt[vt.symbol == s]
            weight = len(symbols) if s == "portfolio" else 1
            curve = portfolio_curve(d, fwd_cal, weight)
            curve_parts.append(curve.assign(version=v, symbol=s))
            n_tr = len(t)
            wins = int((t.net > 0).sum()) if n_tr else 0
            summary_rows.append(
                dict(
                    version=v,
                    symbol=s,
                    sessions=len(all_dates),
                    trades=n_tr,
                    wins=wins,
                    win_rate=(wins / n_tr) if n_tr else 0.0,
                    gross=float(curve.gross_nav.iat[-1] - 1),
                    net=float(curve.net_nav.iat[-1] - 1),
                    one_tick=float(curve.one_tick_nav.iat[-1] - 1),
                    low_first=float(curve.low_first_nav.iat[-1] - 1),
                    drawdown=float(curve.drawdown.max()),
                )
            )

    summary_df = pd.DataFrame(summary_rows)
    curves_df = pd.concat(curve_parts, ignore_index=True)

    output_hashes = {}
    for name, df in (
        ("forward_summary.csv", summary_df),
        ("forward_trades.csv", trades_df),
        ("forward_daily.csv", daily_df),
        ("forward_curves.csv", curves_df),
    ):
        target = out / name
        df.to_csv(target, index=False)
        output_hashes[name] = digest(target)

    manifest = {
        "schema": "library_strict_forward_v1",
        "freeze_sha256": freeze["freeze_sha256"],
        "research_end_date": research_end,
        "warmup_window": [WARMUP_START, WARMUP_END],
        "warmup_sessions_per_symbol": warmup_counts,
        "symbols": list(symbols),
        "dates": all_dates,
        "forward_sessions": len(all_dates),
        "updated_at_utc": (now_utc or datetime.now(UTC)).isoformat(),
        "warmup_snapshots": dict(sorted(warmup_hashes.items())),
        "snapshots": dict(sorted(snap_hashes.items())),
        "outputs": dict(sorted(output_hashes.items())),
    }
    (out / "forward_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("freeze-init", help="Write library_freeze.json once")
    p_init.add_argument("--freeze", type=Path, default=DEFAULT_LIBRARY_FREEZE_PATH)

    p_chk = sub.add_parser("freeze-check", help="Verify library_freeze.json lock")
    p_chk.add_argument("--freeze", type=Path, default=DEFAULT_LIBRARY_FREEZE_PATH)

    p_fwd = sub.add_parser("forward", help="Run frozen strict-library forward replay")
    p_fwd.add_argument("--freeze", type=Path, default=DEFAULT_LIBRARY_FREEZE_PATH)
    p_fwd.add_argument("--out", type=Path, default=DEFAULT_LIBRARY_FORWARD_ROOT)
    p_fwd.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    p_fwd.add_argument("--start-date", default=None)
    p_fwd.add_argument("--end-date", default=None)
    p_fwd.add_argument("--fetch", action="store_true")

    args = parser.parse_args()
    if args.cmd == "freeze-init":
        m = write_library_freeze(args.freeze)
        print(f"Written library freeze lock: {args.freeze} (sha256={m['freeze_sha256']})")
        return
    if args.cmd == "freeze-check":
        m = verify_library_freeze(args.freeze)
        print(f"Library freeze OK: {m['freeze_sha256']}")
        return
    if args.cmd == "forward":
        syms = tuple(s.strip() for s in args.symbols.split(",") if s.strip())
        m = run_library_forward(
            symbols=syms,
            start_date=args.start_date,
            end_date=args.end_date,
            fetch=args.fetch,
            out_dir=args.out,
            freeze_path=args.freeze,
        )
        summary = pd.read_csv(args.out / "forward_summary.csv")
        port = summary[summary.symbol == "portfolio"]
        print(f"Forward sessions ({m['forward_sessions']}): {m['dates']}")
        print(
            port[
                ["version", "trades", "wins", "gross", "net", "one_tick", "drawdown"]
            ].to_string(index=False, float_format=lambda x: f"{x:.4%}")
        )
        v15_path = DEFAULT_FORWARD_ROOT / "yahoo/forward_summary.csv"
        if v15_path.is_file() and syms == DEFAULT_SYMBOLS:
            v15_df = pd.read_csv(v15_path)
            v15_row = v15_df[(v15_df.symbol == "portfolio") & (v15_df.version == "V15")]
            if not v15_row.empty:
                print("\nSide-by-side frozen V15 (same dates/snapshots):")
                print(
                    v15_row[
                        ["version", "trades", "wins", "gross", "net", "one_tick", "drawdown"]
                    ].to_string(index=False, float_format=lambda x: f"{x:.4%}")
                )


if __name__ == "__main__":
    main()
