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
from contextlib import ExitStack, nullcontext
from datetime import UTC, datetime, timedelta
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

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


def _session_closed(session, cutoff: pd.Timestamp) -> bool:
    # Allow the feed five minutes after the exchange's actual close to settle.
    return nyse().session_close(session) + timedelta(minutes=5) <= cutoff


def yahoo_session_closed(day: str) -> bool:
    return nyse().is_session(day) and _session_closed(day, pd.Timestamp.now(tz="UTC"))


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
        if _session_closed(session, cutoff):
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


def _session_coverage(
    frame: pd.DataFrame,
    symbol: str,
    day: str,
    index: pd.DatetimeIndex,
    *,
    require_complete: bool,
) -> tuple[int, int, str]:
    expected = len(index)
    present = int(frame.index.isin(index).sum())
    _, _, reason = next(valid_days(frame, {day: index}))
    if reason and require_complete:
        raise ValueError(f"{symbol} {day}: {present}/{expected} minutes, {reason}")
    return present, expected, reason


def _read_yahoo_day(path: Path, symbol: str, day: str) -> tuple[pd.DataFrame, str]:
    frame = _parse_yahoo_json(path, symbol, day)
    index = grid(day, day).get(day)
    if index is None:
        raise ValueError(f"{symbol} {day} is not an NYSE session")
    _session_coverage(frame, symbol, day, index, require_complete=True)
    return frame, digest(path)


def fetch_yahoo_day(symbol: str, day: str, snap_dir: Path) -> tuple[pd.DataFrame, str]:
    """Pin only complete regular sessions. Never replace an existing snapshot."""
    snap_dir.mkdir(parents=True, exist_ok=True)
    path = snap_dir / f"{symbol}_{day}.json"
    if path.exists():
        return _read_yahoo_day(path, symbol, day)
    with TemporaryDirectory(dir=snap_dir) as tmp:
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
        temp = Path(tmp) / path.name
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
        result = _read_yahoo_day(temp, symbol, day)
        try:
            path.hardlink_to(temp)
        except FileExistsError:
            # A concurrent reader pinned its snapshot first.
            return _read_yahoo_day(path, symbol, day)
        return result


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


def _validate_yahoo_ledger(
    out: Path, manifest: dict, *, custom: bool, now_utc: datetime | None
) -> None:
    """Refuse to silently recreate or overwrite damaged archive files."""
    if manifest.get("audit_verified") is not True or not manifest.get("outputs"):
        raise ValueError("Missing audit or outputs in existing Yahoo ledger")
    dates = manifest.get("dates", [])
    if (
        not dates
        or dates != sorted(set(dates))
        or not set(dates).issubset(completed_forward_sessions(now_utc=now_utc))
    ):
        raise ValueError("Invalid or unclosed session dates in Yahoo ledger")
    if manifest.get("gates", {}).get("forward_sessions") != len(dates):
        raise ValueError("Yahoo session count does not match ledger dates")
    for name, sha in manifest["outputs"].items():
        path = out / name
        if path.name != name or not path.is_file() or digest(path) != sha:
            raise ValueError(f"Missing or modified forward output: {name}")
    if custom:
        return
    expected = {f"{s}_{d}.json" for d in dates for s in DEFAULT_SYMBOLS}
    if set(manifest["snapshots"]) != expected:
        raise ValueError("Archived Yahoo snapshot list does not match ledger dates")
    for name in sorted(expected):
        if not (out / "snapshots" / name).is_file():
            raise ValueError(f"Missing archived forward snapshot: {name}")


def _publish_yahoo(
    out: Path, staged: Path, original: bytes | None, manifest: dict
) -> dict:
    """Publish after audit. Serialize writers and roll back ordinary I/O failures."""
    manifest_path = out / "forward_manifest.json"
    with ExitStack() as lock, ExitStack() as rollback:
        marker = out / ".publishing"
        marker.mkdir()
        lock.callback(marker.rmdir)
        current = manifest_path.read_bytes() if manifest_path.exists() else None
        if current != original:
            raise RuntimeError(
                "Forward ledger changed during replay. Retry the update."
            )
        previous = json.loads(original) if original is not None else None
        if (
            previous is not None
            and previous["outputs"].keys() != manifest["outputs"].keys()
        ):
            raise ValueError("Forward report list changed since the last audit")

        # Recheck both inputs and outputs under the writer lock. Downloads and
        # replay can take minutes, during which the manifest alone may not change.
        pending = []
        for name, sha in manifest["snapshots"].items():
            if name.endswith(".custom"):
                continue  # Injected data providers own their snapshot storage.
            snapshot = staged / "snapshots" / name
            if snapshot.is_file():
                pending.append(snapshot)
            else:
                snapshot = out / "snapshots" / name
            if not snapshot.is_file() or digest(snapshot) != sha:
                raise ValueError(f"Snapshot changed during replay: {name}")
        for name, sha in manifest["outputs"].items():
            if digest(staged / name) != sha:
                raise ValueError(f"Staged forward output changed during replay: {name}")
            target = out / name
            if previous is None:
                if target.exists():
                    raise ValueError(f"Unexpected forward output during replay: {name}")
            elif not target.is_file() or digest(target) != previous["outputs"][name]:
                raise ValueError(f"Forward output changed during replay: {name}")

        if previous is not None and previous["dates"] == manifest["dates"]:
            if dict(manifest, updated_at_utc=previous["updated_at_utc"]) != previous:
                raise ValueError(
                    "Yahoo replay differs from the last audit for the same dates"
                )
            return previous

        for snapshot in pending:
            target = out / "snapshots" / snapshot.name
            target.parent.mkdir(exist_ok=True)
            target.hardlink_to(snapshot)
            rollback.callback(target.unlink)

        for name in manifest["outputs"]:
            target = out / name
            if target.exists():
                backup = staged / (name + ".old")
                backup.hardlink_to(target)
                rollback.callback(backup.replace, target)
            else:
                rollback.callback(target.unlink, missing_ok=True)
            (staged / name).replace(target)
        (staged / manifest_path.name).replace(manifest_path)
        rollback.pop_all()
        return manifest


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
    out = Path(out_dir) if out_dir is not None else (DEFAULT_FORWARD_ROOT / source)
    out.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "forward_manifest.json"
    original = manifest_path.read_bytes() if manifest_path.exists() else None
    existing_manifest = json.loads(original) if original is not None else None
    if source == "yahoo" and original is None and any(out.glob("forward_*.csv")):
        raise ValueError("Missing forward_manifest.json for existing Yahoo reports")
    if existing_manifest is not None:
        if existing_manifest.get("source") != source:
            raise ValueError(
                f"Feed mismatch: ledger in {out} belongs to {existing_manifest.get('source')!r}"
            )
        if existing_manifest.get("freeze_sha256") != freeze["freeze_sha256"]:
            raise ValueError(
                "Freeze hash in existing forward ledger differs from current v15_freeze.json"
            )

        if source == "yahoo":
            _validate_yahoo_ledger(
                out, existing_manifest, custom=fetcher is not None, now_utc=now_utc
            )

    research_end = freeze["research_end_date"]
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
    snap_dir = out / "snapshots"
    cal = nyse()
    anchor_day = str(cal.previous_session(all_dates[0]).date())
    anchor = None
    per_symbol_parts: dict[str, list[pd.DataFrame]] = {s: [] for s in DEFAULT_SYMBOLS}
    coverage_rows = []

    if source == "yahoo" and anchor_day == research_end:
        anchors = {
            s: _load_research_anchor(s, anchor_day, cache_dir, recent_sha_path)
            for s in DEFAULT_SYMBOLS
        }
        if all(df is not None for df in anchors.values()):
            anchor = anchor_day
            for s in DEFAULT_SYMBOLS:
                per_symbol_parts[s].append(anchors[s])

    if (
        source == "yahoo"
        and existing_manifest
        and existing_dates[0] == all_dates[0]
        and existing_manifest.get("anchor_day") != anchor
    ):
        raise ValueError("Previous-session anchor changed since the last Yahoo replay")

    workspace = (
        TemporaryDirectory(dir=out, prefix=".forward-")
        if source == "yahoo"
        else nullcontext(out)
    )
    with workspace as tmp:
        staged = Path(tmp)
        full_calendar = grid(anchor, anchor) if anchor else {}
        for day in all_dates:
            day_cal = grid(day, day)
            full_calendar.update(day_cal)
            for symbol in DEFAULT_SYMBOLS:
                if fetcher is not None:
                    df, sha = fetcher(symbol, day, snap_dir)
                    snap_name = f"{symbol}_{day}.custom"
                elif source == "yahoo":
                    snap_name = f"{symbol}_{day}.json"
                    path = snap_dir / snap_name
                    if path.exists():
                        df, sha = _parse_yahoo_json(path, symbol, day), digest(path)
                    else:
                        df, sha = fetch_yahoo_day(symbol, day, staged / "snapshots")
                else:
                    df, sha = fetch_alpaca_day(client, symbol, day, snap_dir)
                    snap_name = f"{symbol}_{day}.csv"
                present, expected, reason = _session_coverage(
                    df, symbol, day, day_cal[day], require_complete=source == "yahoo"
                )
                if snap_name in archived_hashes and archived_hashes[snap_name] != sha:
                    raise ValueError(
                        f"Archived forward snapshot was modified: {snap_name}"
                    )
                archived_hashes[snap_name] = sha
                per_symbol_parts[symbol].append(df)
                coverage_rows.append(
                    {
                        "date": day,
                        "symbol": symbol,
                        "expected_minutes": expected,
                        "present_minutes": present,
                        "valid": reason == "",
                        "reason": reason,
                        "snapshot": snap_name,
                        "sha256": sha,
                    }
                )

        frames = [
            (s, pd.concat(per_symbol_parts[s]).sort_index()) for s in DEFAULT_SYMBOLS
        ]
        tables, gates = _replay_forward(
            frames,
            full_calendar,
            all_dates,
            freeze["preregistered_criteria"],
            require_complete=source == "yahoo",
        )
        tables["forward_coverage.csv"] = pd.DataFrame(coverage_rows)
        output_hashes = {}
        for filename, df in tables.items():
            target = staged / filename
            df.to_csv(target, index=False)
            output_hashes[filename] = digest(target)

        manifest = {
            "schema": "fangfangtu_v15_forward_v1",
            "role": ROLE_NOT_OFFICIAL,
            "source": source,
            "freeze_sha256": freeze["freeze_sha256"],
            "research_end_date": research_end,
            "anchor_day": anchor,
            "dates": all_dates,
            "updated_at_utc": (now_utc or datetime.now(UTC)).isoformat(),
            "audit_verified": True,
            "snapshots": dict(sorted(archived_hashes.items())),
            "outputs": dict(sorted(output_hashes.items())),
            "gates": gates,
        }
        (staged / "forward_manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if source == "yahoo":
            return _publish_yahoo(out, staged, original, manifest)
        return manifest


def _replay_forward(
    frames: list[tuple[str, pd.DataFrame]],
    full_calendar: dict[str, pd.DatetimeIndex],
    all_dates: list[str],
    criteria: dict,
    *,
    require_complete: bool,
) -> tuple[dict[str, pd.DataFrame], dict]:
    """Run the frozen engine and verify all output before publishing any files."""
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
    if require_complete and not omitted.empty:
        raise ValueError("Incomplete Yahoo sessions encountered during replay")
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

    gates = evaluate_preregistered_gates(summary, trades, len(all_dates), criteria)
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
        "forward_omitted.csv": omitted,
    }
    return tables, gates
