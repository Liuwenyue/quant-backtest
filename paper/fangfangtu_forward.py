"""Frozen V15 / V15.4 out-of-sample forward tracker with immutable snapshots and full audit.

Strictly enforces:
- Cryptographic verification against ``v15_freeze.json`` before any forward run.
- Forward dates strictly after ``research_end_date`` (2026-12-17).
- Single-feed ledgers (never mixing Yahoo and Alpaca IEX in the same directory).
- Append-only immutable raw snapshots (never re-downloading or overwriting archived dates).
- Full production replay via ``engine.fangfangtu_compare.evaluate(..., manage_exits=True)``
  and independent minute-level verification via ``engine.fangfangtu_audit``.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from math import isclose
from pathlib import Path

import numpy as np
import pandas as pd

from engine import fangfangtu_v13 as v13
from engine.calendar import nyse
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_audit import (
    verify_availability,
    verify_managed_exit,
    verify_order,
)
from engine.fangfangtu_batch import digest
from engine.fangfangtu_compare import evaluate, session_rows, summarize
from engine.fangfangtu_diagnostics import concentration
from engine.fangfangtu_expand import NY, PRICE, grid, valid_days
from engine.fangfangtu_metrics_audit import risk_table, verify_metrics
from engine.fangfangtu_registry import SUITES
from engine.fangfangtu_schema import ORDERS, TRADES, as_table, screens
from engine.fangfangtu_screen_audit import verify_context
from paper.broker import AlpacaPaperClient
from paper.fangfangtu_freeze import (
    DEFAULT_FREEZE_PATH,
    FORWARD_TRACKED_VERSIONS,
    REPO_ROOT,
    verify_freeze,
)

DEFAULT_FORWARD_ROOT = REPO_ROOT / "results/fft-forward"
DEFAULT_CACHE_DIR = REPO_ROOT / "results/fft-cache"
DEFAULT_RECENT_SHA = REPO_ROOT / "docs/fangfangtu-results/recent_sha256.json"
ROLE_NOT_OFFICIAL = "not official"


def completed_forward_sessions(
    start_date: str | None = None,
    end_date: str | None = None,
    *,
    research_end_date: str = "2026-12-17",
    now_utc: datetime | None = None,
) -> list[str]:
    """Return closed NYSE session dates strictly after ``research_end_date``."""
    cal = nyse()
    now = now_utc or datetime.now(UTC)
    next_after_research = str(cal.next_session(research_end_date).date())
    first = start_date or next_after_research
    if first <= research_end_date:
        raise ValueError(
            f"Forward start date {first} must be strictly after research_end_date {research_end_date}"
        )
    last = end_date or now.strftime("%Y-%m-%d")
    if first > last:
        return []
    sessions = []
    cutoff = pd.Timestamp(now)
    if cutoff.tzinfo is None:
        cutoff = cutoff.tz_localize("UTC")
    for session in cal.sessions_in_range(first, last):
        # Wait 5 minutes past regular NYSE close before archiving a completed day.
        if cal.session_close(session) + timedelta(minutes=5) <= cutoff:
            sessions.append(str(session.date()))
    return sessions


def _parse_yahoo_json(path: Path, symbol: str, day: str) -> pd.DataFrame:
    payload = json.loads(path.read_bytes())
    results = payload.get("chart", {}).get("result") or []
    if not results:
        raise ValueError(f"Empty Yahoo chart payload in {path}")
    result = results[0]
    meta = result.get("meta", {})
    if meta.get("symbol") != symbol or meta.get("exchangeTimezoneName") != NY:
        raise ValueError(f"Unexpected Yahoo metadata in {path}")
    timestamps = result.get("timestamp") or []
    if not timestamps:
        raise ValueError(f"No minute timestamps in Yahoo payload {path}")
    idx = (
        pd.to_datetime(timestamps, unit="s", utc=True).tz_convert(NY).tz_localize(None)
    )
    frame = pd.DataFrame(result["indicators"]["quote"][0], index=idx)[PRICE]
    next_day = str((pd.Timestamp(day) + pd.Timedelta(days=1)).date())
    frame = frame[(frame.index >= day) & (frame.index < next_day)].sort_index()
    frame = frame[~frame.index.duplicated(keep=False)]
    return frame


def fetch_yahoo_day(symbol: str, day: str, snap_dir: Path) -> tuple[pd.DataFrame, str]:
    """Fetch once and pin an immutable per-day Yahoo 1m JSON snapshot."""
    snap_dir.mkdir(parents=True, exist_ok=True)
    path = snap_dir / f"{symbol}_{day}.json"
    if not path.exists():
        start_et = pd.Timestamp(f"{day} 00:00:00", tz=NY)
        end_et = start_et + pd.Timedelta(days=1)
        a, b = (
            int(start_et.tz_convert("UTC").timestamp()),
            int(end_et.tz_convert("UTC").timestamp()),
        )
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
            f"?interval=1m&period1={a}&period2={b}"
        )
        temp = path.with_suffix(".part")
        subprocess.run(
            [
                "curl",
                "--http1.1",
                "-fsSL",
                "--max-time",
                "60",
                "--retry",
                "3",
                "--retry-all-errors",
                "-A",
                "Mozilla/5.0",
                "-o",
                str(temp),
                url,
            ],
            check=True,
        )
        # Validate JSON structure before committing the immutable snapshot.
        _parse_yahoo_json(temp, symbol, day)
        temp.replace(path)
    return _parse_yahoo_json(path, symbol, day), digest(path)


def fetch_alpaca_day(
    client: AlpacaPaperClient, symbol: str, day: str, snap_dir: Path
) -> tuple[pd.DataFrame, str]:
    """Fetch once and pin an immutable per-day Alpaca IEX 1m CSV snapshot."""
    snap_dir.mkdir(parents=True, exist_ok=True)
    path = snap_dir / f"{symbol}_{day}.csv"
    if not path.exists():
        df = client.fetch_iex_bars(symbol, day, day)
        temp = path.with_suffix(".part")
        df.to_csv(temp, index=False)
        temp.replace(path)
    raw = pd.read_csv(path, parse_dates=["ts"])
    idx = raw["ts"].dt.tz_convert(NY).dt.tz_localize(None)
    frame = raw[PRICE].copy()
    frame.index = idx
    next_day = str((pd.Timestamp(day) + pd.Timedelta(days=1)).date())
    frame = frame[(frame.index >= day) & (frame.index < next_day)].sort_index()
    frame = frame[~frame.index.duplicated(keep=False)]
    return frame, digest(path)


def _load_research_anchor(
    symbol: str,
    anchor_day: str,
    cache_dir: Path,
    recent_sha_path: Path,
) -> pd.DataFrame | None:
    """Load the pinned 2026-12-17 session solely to seed prior_range for 2026-12-18."""
    if anchor_day != "2026-12-17":
        return None
    snap = cache_dir / f"{symbol}_2026-12-14.json"
    if not snap.exists() or not recent_sha_path.exists():
        return None
    pinned = json.loads(recent_sha_path.read_text(encoding="utf-8"))
    if pinned.get(snap.name) != digest(snap):
        raise ValueError(f"Pinned recent anchor checksum mismatch for {snap.name}")
    return _parse_yahoo_json(snap, symbol, anchor_day)


def _audit_forward(
    frames: list[tuple[str, pd.DataFrame]],
    calendar: dict[str, pd.DatetimeIndex],
    *,
    forward_dates: set[str],
    decisions: pd.DataFrame,
    orders: pd.DataFrame,
    trades: pd.DataFrame,
    low_trades: pd.DataFrame,
    daily: pd.DataFrame,
    stats: pd.DataFrame,
    curves: pd.DataFrame,
    versions: tuple[str, ...],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Independently verify every forward screen, order, fill, exit, and metric."""
    if not __debug__:
        raise RuntimeError("Forward audit requires assertions enabled")
    sessions: set[tuple[str, str]] = set()
    index = pd.MultiIndex.from_frame(daily[["version", "symbol", "date"]])
    if not low_trades.empty:
        totals = low_trades.groupby(["version", "symbol", "date"]).net.sum()
        assert totals.index.difference(index).empty
        np.testing.assert_allclose(
            daily.low_first,
            totals.reindex(index, fill_value=0).astype(float),
            atol=1e-12,
            rtol=0,
        )
    else:
        np.testing.assert_allclose(daily.low_first, 0.0, atol=1e-12, rtol=0)

    verify_availability(decisions, trades, versions)
    screen_days = decisions.groupby(["symbol", "date"]).indices
    grouped_orders = orders.groupby(["symbol", "date"]).indices
    grouped_trades = trades.groupby(["symbol", "date"]).indices
    alternate: dict[tuple[str, str], list] = {}
    for item in low_trades.itertuples():
        alternate.setdefault((item.symbol, item.date), []).append(item)

    keys = [
        "symbol",
        "date",
        "valid_from",
        "side",
        "entry_stop",
        "initial_stop",
        "pattern",
        "structure_stop",
    ]
    for version in versions:
        status = version + "_status"
        submitted = decisions[decisions[status].notna()].rename(
            columns={status: "status"}
        )
        expected = orders[orders.version == version]
        cols = (
            [k for k in keys if k != "initial_stop"] if version == "V15_wide" else keys
        )
        pd.testing.assert_frame_equal(
            submitted[[*cols, "status"]].reset_index(drop=True),
            expected[[*cols, "status"]].reset_index(drop=True),
            check_dtype=False,
        )

    trade_fields = [
        "version",
        "symbol",
        "date",
        "side",
        "valid_from",
        "entry_time",
        "entry",
        "initial_stop",
        "exit_time",
        "exit",
        "reason",
        "net",
        "setup_context",
    ]
    excursions = []
    examined = checked = closed = 0
    for symbol, frame in frames:
        previous = None
        for day, rows, reason, reset in session_rows(frame, calendar):
            if reset or reason:
                previous = None
            if reason:
                continue
            if day not in forward_dates:
                # Anchor day only seeds previous-session high/low.
                previous = (rows.low.min(), rows.high.max())
                continue
            sessions.add((symbol, day))
            tape = np.rint(rows[PRICE].to_numpy() * 10000).astype("int64")
            clock = {t: i for i, t in enumerate(rows.index.strftime("%H:%M"))}
            levels = (
                None if previous is None else tuple(round(x * 10000) for x in previous)
            )
            references = {}
            for r in decisions.iloc[screen_days.get((symbol, day), [])].itertuples():
                verify_context(r, tape, clock, levels)
                references[r.valid_from] = r
                examined += 1
            previous = (rows.low.min(), rows.high.max())

            for item in alternate.pop((symbol, day), []):
                verify_order(item, tape, clock, low_first=True)
                verify_managed_exit(
                    item, tape, clock, references[item.valid_from], low_first=True
                )
                sign = 1 if item.side == "long" else -1
                expected_net = (
                    (item.exit / item.entry - 1) * sign - 0.0006
                ) * item.fraction
                assert isclose(item.net, expected_net, rel_tol=0, abs_tol=1e-12)
            for r in orders.iloc[grouped_orders.get((symbol, day), [])].itertuples():
                verify_order(r, tape, clock)
                checked += 1
            for r in trades.iloc[grouped_trades.get((symbol, day), [])].itertuples():
                path = verify_managed_exit(r, tape, clock, references[r.valid_from])
                excursions.append({**{k: getattr(r, k) for k in trade_fields}, **path})
                closed += 1

    assert examined == len(decisions)
    assert checked == len(orders)
    assert closed == len(trades)
    assert not alternate

    fwd_calendar = {d: idx for d, idx in calendar.items() if d in forward_dates}
    verify_metrics(stats, trades, daily, curves, fwd_calendar, versions, sessions)

    exc_cols = [*trade_fields, "mfe_r", "mae_r", "gross_r", "net_r", "giveback_r"]
    exc_df = pd.DataFrame(excursions, columns=exc_cols)
    risk_df = risk_table(trades) if not trades.empty else pd.DataFrame()
    if not risk_df.empty:
        risk_df.rename(
            columns={
                "actual_risk": "initial_fill_risk",
                "actual_risk_fraction": "initial_fill_risk_fraction",
            },
            inplace=True,
        )
        for field in ("pattern", "confirmed_risk", "risk_confirmed_at"):
            risk_df[field] = trades[field].to_numpy()
    return exc_df, risk_df


def evaluate_preregistered_gates(
    summary: pd.DataFrame,
    trades: pd.DataFrame,
    forward_sessions: int,
    criteria: dict,
) -> dict:
    """Compare cumulative forward performance against locked V15 stop/pass gates."""
    port = summary[summary.symbol == "portfolio"].set_index("version")
    v15 = port.loc["V15"]
    v15_4 = port.loc["V15.4"]
    v14 = port.loc["V14"]
    v15_trades = trades[trades.version == "V15"]
    conc = concentration(v15_trades, "portfolio") if not v15_trades.empty else {}
    net_without_best = conc.get("net_without_best", float(v15["net"]))
    min_sessions = int(criteria["min_forward_sessions"])
    min_trades = int(criteria["min_v15_trades"])
    sample_ready = forward_sessions >= min_sessions and int(v15["trades"]) >= min_trades
    checks = {
        "net_positive_after_fee": bool(float(v15["net"]) > 0),
        "net_positive_after_1c_slip": bool(float(v15["one_tick"]) > 0),
        "net_without_best_positive": bool(float(net_without_best) > 0),
        "drawdown_within_limit": bool(
            float(v15["drawdown"]) <= float(criteria["max_daily_drawdown"])
        ),
        "beats_v14_baseline": bool(float(v15["net"]) > float(v14["net"])),
    }
    status = (
        "accumulating"
        if not sample_ready
        else ("pass_for_review" if all(checks.values()) else "fail")
    )
    return {
        "status": status,
        "sample_ready": sample_ready,
        "forward_sessions": forward_sessions,
        "min_forward_sessions": min_sessions,
        "v15_trades": int(v15["trades"]),
        "min_v15_trades": min_trades,
        "v15_wins": int(v15["wins"]),
        "v15_net": float(v15["net"]),
        "v15_one_tick": float(v15["one_tick"]),
        "v15_drawdown": float(v15["drawdown"]),
        "v15_net_without_best": float(net_without_best),
        "v15_4_net": float(v15_4["net"]),
        "v15_4_drawdown": float(v15_4["drawdown"]),
        "v14_net": float(v14["net"]),
        "v14_drawdown": float(v14["drawdown"]),
        "checks": checks,
    }


def run_forward(
    *,
    source: str = "yahoo",
    start_date: str | None = None,
    end_date: str | None = None,
    out_dir: Path | None = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    freeze_path: Path = DEFAULT_FREEZE_PATH,
    recent_sha_path: Path = DEFAULT_RECENT_SHA,
    client: AlpacaPaperClient | None = None,
    now_utc: datetime | None = None,
    fetcher=None,
) -> dict:
    """Archive completed unseen sessions, replay frozen V15, audit, and update ledger."""
    if source not in ("yahoo", "alpaca"):
        raise ValueError("source must be 'yahoo' or 'alpaca'")
    freeze = verify_freeze(freeze_path)
    research_end = freeze["research_end_date"]
    out = Path(out_dir) if out_dir is not None else (DEFAULT_FORWARD_ROOT / source)
    out.mkdir(parents=True, exist_ok=True)
    snap_dir = out / "snapshots"

    manifest_path = out / "forward_manifest.json"
    existing_manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.exists()
        else None
    )
    if existing_manifest is not None:
        if existing_manifest.get("source") != source:
            raise ValueError(
                f"Feed mismatch: ledger in {out} belongs to {existing_manifest.get('source')!r}"
            )
        if existing_manifest.get("freeze_sha256") != freeze["freeze_sha256"]:
            raise ValueError(
                "Freeze hash in existing forward ledger differs from current v15_freeze.json"
            )

    existing_dates = (
        list(existing_manifest.get("dates", [])) if existing_manifest else []
    )
    new_dates = completed_forward_sessions(
        start_date, end_date, research_end_date=research_end, now_utc=now_utc
    )
    all_dates = sorted(set(existing_dates) | set(new_dates))
    if not all_dates:
        raise ValueError(
            f"No completed NYSE sessions available strictly after {research_end}"
        )

    if source == "alpaca" and fetcher is None and client is None:
        client = AlpacaPaperClient()

    archived_hashes: dict[str, str] = (
        dict(existing_manifest.get("snapshots", {})) if existing_manifest else {}
    )
    cal = nyse()
    anchor_day = str(cal.previous_session(all_dates[0]).date())
    anchor_included = False
    per_symbol_parts: dict[str, list[pd.DataFrame]] = {s: [] for s in DEFAULT_SYMBOLS}
    coverage_rows = []

    if source == "yahoo" and anchor_day == research_end:
        anchors = {
            s: _load_research_anchor(s, anchor_day, cache_dir, recent_sha_path)
            for s in DEFAULT_SYMBOLS
        }
        if all(df is not None for df in anchors.values()):
            anchor_included = True
            for s in DEFAULT_SYMBOLS:
                per_symbol_parts[s].append(anchors[s])

    for day in all_dates:
        day_cal = grid(day, day)
        for symbol in DEFAULT_SYMBOLS:
            if fetcher is not None:
                df, sha = fetcher(symbol, day, snap_dir)
                snap_name = f"{symbol}_{day}.custom"
            elif source == "yahoo":
                df, sha = fetch_yahoo_day(symbol, day, snap_dir)
                snap_name = f"{symbol}_{day}.json"
            else:
                df, sha = fetch_alpaca_day(client, symbol, day, snap_dir)
                snap_name = f"{symbol}_{day}.csv"
            if snap_name in archived_hashes and archived_hashes[snap_name] != sha:
                raise ValueError(f"Archived forward snapshot was modified: {snap_name}")
            archived_hashes[snap_name] = sha
            per_symbol_parts[symbol].append(df)
            (_, _, reason) = next(valid_days(df, day_cal))
            coverage_rows.append(
                {
                    "date": day,
                    "symbol": symbol,
                    "expected_minutes": len(day_cal[day]),
                    "present_minutes": int(df.index.isin(day_cal[day]).sum()),
                    "valid": reason == "",
                    "reason": reason,
                    "snapshot": snap_name,
                    "sha256": sha,
                }
            )

    frames = [(s, pd.concat(per_symbol_parts[s]).sort_index()) for s in DEFAULT_SYMBOLS]
    full_dates = ([anchor_day] if anchor_included else []) + all_dates
    full_calendar = {}
    for d in full_dates:
        full_calendar.update(grid(d, d))

    versions = SUITES["v15"]
    journal: list[dict] = []
    decisions: list[dict] = []
    low_trades: list[dict] = []
    trades_all, daily_all, omitted_all = evaluate(
        frames,
        full_calendar,
        journal=journal,
        decisions=decisions,
        low_trades=low_trades,
        sparse=True,
        manage_exits=True,
    )

    fwd_set = set(all_dates)
    trades = trades_all[trades_all.date.isin(fwd_set)].reset_index(drop=True)
    daily = daily_all[daily_all.date.isin(fwd_set)].reset_index(drop=True)
    omitted = omitted_all[omitted_all.date.isin(fwd_set)].reset_index(drop=True)
    low_df = as_table(
        [r for r in low_trades if r["date"] in fwd_set], [*TRADES, *v13.TRADE_FIELDS]
    )
    dec_fields = [*screens(versions), *v13.SCREEN_FIELDS]
    dec_df = as_table([r for r in decisions if r["date"] in fwd_set], dec_fields)
    for f in dec_fields:
        if f not in dec_df:
            dec_df[f] = None
    ord_df = as_table(
        [r for r in journal if r["date"] in fwd_set], [*ORDERS, "pattern"]
    )
    for f in (*v13.TRADE_FIELDS,):
        if f not in trades:
            trades[f] = None

    fwd_calendar = {d: full_calendar[d] for d in all_dates}
    summary, curves = summarize(trades, daily, fwd_calendar, versions)

    excursions, risk_df = _audit_forward(
        frames,
        full_calendar,
        forward_dates=fwd_set,
        decisions=dec_df,
        orders=ord_df,
        trades=trades,
        low_trades=low_df,
        daily=daily,
        stats=summary,
        curves=curves,
        versions=versions,
    )

    gates = evaluate_preregistered_gates(
        summary, trades, len(all_dates), freeze["preregistered_criteria"]
    )
    tracked_summary = summary[summary.version.isin(FORWARD_TRACKED_VERSIONS)].copy()

    tables = {
        "forward_summary.csv": summary,
        "forward_tracked.csv": tracked_summary,
        "forward_trades.csv": trades,
        "forward_orders.csv": ord_df,
        "forward_decisions.csv": dec_df,
        "forward_daily.csv": daily,
        "forward_curves.csv": curves,
        "forward_excursions.csv": excursions,
        "forward_risk.csv": risk_df,
        "forward_coverage.csv": pd.DataFrame(coverage_rows),
        "forward_omitted.csv": omitted,
    }
    output_hashes = {}
    for filename, df in tables.items():
        target = out / filename
        df.to_csv(target, index=False)
        output_hashes[filename] = digest(target)

    manifest = {
        "schema": "fangfangtu_v15_forward_v1",
        "role": ROLE_NOT_OFFICIAL,
        "source": source,
        "freeze_sha256": freeze["freeze_sha256"],
        "research_end_date": research_end,
        "anchor_day": anchor_day if anchor_included else None,
        "dates": all_dates,
        "updated_at_utc": (now_utc or datetime.now(UTC)).isoformat(),
        "audit_verified": True,
        "snapshots": dict(sorted(archived_hashes.items())),
        "outputs": dict(sorted(output_hashes.items())),
        "gates": gates,
    }
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest
