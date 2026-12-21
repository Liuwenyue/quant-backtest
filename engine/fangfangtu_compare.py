"""Compare price action rules on the same frozen tech panels."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from engine import fangfangtu_context as background
from engine import fangfangtu_exits
from engine.calendar import nyse
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_batch import stage
from engine.fangfangtu_expand import (
    HISTORY_SHA,
    NY,
    PRICE,
    fetch,
    grid,
    historical,
    portfolio_curve,
    valid_days,
    yahoo,
)
from engine.fangfangtu_holdout import PANELS, load_holdout
from engine.fangfangtu_patterns import VERSIONS, replay
from engine.fangfangtu_registry import SUITES, suite
from engine.fangfangtu_schema import ORDERS, TRADES, as_table, screens
from engine.fangfangtu_timing import replay as timed_replay


def evaluate(
    frames,
    calendar,
    *,
    low_trades=None,
    journal=None,
    decisions=None,
    exits=False,
    dynamic=False,
    multi=False,
    quality=False,
    adaptive=False,
):
    quality = quality or adaptive
    multi = multi or quality
    if decisions is not None and journal is None:
        raise ValueError("context mode requires a journal")
    versions = SUITES[
        suite(
            timed=journal is not None,
            context=decisions is not None,
            exits=exits,
            dynamic=dynamic,
            multi=multi,
            quality=quality,
            adaptive=adaptive,
        )
    ]
    days = []
    records = []
    omitted = []
    seen = set()
    for symbol, frame in frames:
        if symbol in seen or symbol not in DEFAULT_SYMBOLS:
            raise ValueError("unexpected or duplicate symbol")
        seen.add(symbol)
        previous = None
        valid_count = 0
        for day, rows, reason, reset in session_rows(frame, calendar):
            if reset:
                previous = None
            if reason:
                previous = None
                omitted.append([symbol, day, reason])
                continue
            valid_count += 1
            rows = rows.assign(time=rows.index.strftime("%H:%M"))
            if journal is None:
                deals, alternative, event_count = replay(day, rows)
                ambiguous = {"V1": event_count, "V2": event_count}
            else:
                if decisions is None:
                    deals, alternative, ambiguous, log = timed_replay(day, rows)
                else:
                    levels = background.prior_range(previous, symbol, day)
                    if exits or dynamic or multi:
                        result = fangfangtu_exits.replay(
                            rows,
                            levels,
                            dynamic=dynamic,
                            multi=multi,
                            quality=quality,
                            adaptive=adaptive,
                        )
                    else:
                        result = background.replay(rows, levels)
                    deals, alternative, ambiguous, log, details = result
                    decisions.extend(dict(r, symbol=symbol, date=day) for r in details)
                    previous = rows
                journal.extend(dict(r, symbol=symbol, date=day) for r in log)
            for v in versions:
                trades = deals[v]
                if low_trades is not None:
                    low_trades.extend(
                        dict(r, version=v, symbol=symbol, date=day)
                        for r in alternative[v]
                    )
                for r in trades:
                    records.append(dict(r, version=v, symbol=symbol, date=day))
                days.append(
                    {
                        "version": v,
                        "symbol": symbol,
                        "date": day,
                        "trades": len(trades),
                        "gross": sum(t["gross"] for t in trades),
                        "net": sum(t["net"] for t in trades),
                        "one_tick": sum(t["net_tick"] for t in trades),
                        "low_first": sum(t["net"] for t in alternative.get(v, trades)),
                        "ambiguous": ambiguous.get(v, 0),
                    }
                )
        if valid_count < 0.9 * len(calendar):
            raise ValueError(f"{symbol} coverage below 90%")
    if seen != set(DEFAULT_SYMBOLS):
        raise ValueError("missing symbol")
    return (
        as_table(records, TRADES),
        pd.DataFrame(days),
        pd.DataFrame(omitted, columns=["symbol", "date", "reason"]),
    )


def summarize(trades, daily, calendar, versions=VERSIONS):
    stats = []
    curves = []
    for v in versions:
        version_daily = daily[daily.version == v]
        version_trades = trades[trades.version == v]
        for s in (*DEFAULT_SYMBOLS, "portfolio"):
            d, t = version_daily, version_trades
            weights = len(DEFAULT_SYMBOLS)
            if s != "portfolio":
                d = d[d.symbol == s]
                t = t[t.symbol == s]
                weights = 1
            curve = portfolio_curve(d, calendar, weights)
            curves.append(curve.assign(version=v, symbol=s))
            stats.append(
                {
                    "version": v,
                    "symbol": s,
                    "trades": len(t),
                    "wins": int(t.net.gt(0).sum()),
                    "win_rate": t.net.gt(0).mean(),
                    "mean_trade": t.net.mean(),
                    "mean_size": t.fraction.mean(),
                    "gross": curve.gross_nav.iat[-1] - 1,
                    "net": curve.net_nav.iat[-1] - 1,
                    "drawdown": curve.drawdown.max(),
                    "one_tick": curve.one_tick_nav.iat[-1] - 1,
                    "low_first": curve.low_first_nav.iat[-1] - 1,
                    "active_days": int(curve.active.gt(0).sum()),
                    "trading_days": d.loc[d.trades > 0, "date"].nunique(),
                }
            )
    return pd.DataFrame(stats), pd.concat(curves, ignore_index=True)


VALIDATION_URL = (
    "https://huggingface.co/datasets/sujalgawas/trade-1min-stock-5-yrs/resolve/"
    "d9a6948f2297ca2b1b3ab030f067faa19e3cbb26/data/train-00000-of-00002.parquet"
)
VALIDATION_SHA = "042eb7e11d2efc5029bbc721dc10537530c11ba0ffc3bd9a9e0bbb4f35bc87ed"


def session_rows(frame, calendar):
    """An omitted exchange session breaks the chain of previous-day levels."""
    last = None
    for day, rows, reason in valid_days(frame, calendar):
        reset = last is None or nyse().previous_session(day).date().isoformat() != last
        yield day, rows, reason, reset
        last = None if reason else day


def common_sessions(frames, calendar):
    """Retrospective complete-case diagnostic only, never a live trading filter."""
    coverage = pd.DataFrame(index=pd.Index(calendar, name="date"))
    coverage["minutes"] = [len(idx) for idx in calendar.values()]
    included = set(calendar)
    for symbol, frame in frames:
        for day, _, reason in valid_days(frame, calendar):
            if reason:
                included.discard(day)
        coverage[symbol + "_missing"] = [
            (frame.index.get_indexer(idx) < 0).sum() for idx in calendar.values()
        ]
    coverage["included"] = coverage.index.isin(included)
    if not included:
        raise ValueError("No common complete sessions")
    return {d: idx for d, idx in calendar.items() if d in included}, coverage


def load_panel(panel, cache, out=None):
    if panel in PANELS:
        return load_holdout(panel, cache, out)
    if panel == "history":
        calendar = grid("2022-08-02", "2024-08-19")
        frames = historical(cache)
        manifest = {"history.parquet": HISTORY_SHA}
    elif panel == "validation":
        path = cache / "validation.parquet"
        if fetch(path, VALIDATION_URL) != VALIDATION_SHA:
            raise ValueError("Validation snapshot checksum mismatch")
        manifest = {path.name: VALIDATION_SHA}
        raw = pd.read_parquet(
            path,
            columns=["symbol", "timestamp", *PRICE],
            filters=[("symbol", "in", list(DEFAULT_SYMBOLS))],
        )
        frames = []
        for symbol in DEFAULT_SYMBOLS:
            frame = raw[raw.symbol == symbol].set_index("timestamp")[PRICE].sort_index()
            frame.index = frame.index.tz_convert(NY).tz_localize(None)
            frames.append((symbol, frame))
        calendar, coverage = common_sessions(frames, grid("2025-03-28", "2026-09-28"))
        if out is not None:
            out.mkdir(exist_ok=True, parents=True)
            coverage.to_csv(out / "validation_coverage.csv")
    elif panel == "recent":
        calendar = grid("2026-11-30", "2026-12-17")
        manifest = {}
        frames = [(s, yahoo(cache, s, manifest)) for s in DEFAULT_SYMBOLS]
        pinned = (
            Path(__file__).resolve().parents[1]
            / "docs/fangfangtu-results/recent_sha256.json"
        )
        checks = json.loads(pinned.read_text())
        if any(checks.get(key) != val for key, val in manifest.items()):
            raise ValueError("Yahoo snapshot differs from archived panel")
    else:
        raise ValueError("Unknown panel")
    return frames, calendar, manifest


def run(
    panel,
    cache,
    out,
    *,
    timed=False,
    context=False,
    exits=False,
    dynamic=False,
    multi=False,
    quality=False,
    adaptive=False,
):
    mode = suite(
        timed=timed,
        context=context,
        exits=exits,
        dynamic=dynamic,
        multi=multi,
        quality=quality,
        adaptive=adaptive,
    )
    with stage(out, panel, "compare") as (folder, batch):
        batch.update(mode=mode, versions=SUITES[mode])
        _compare(panel, cache, folder, mode, batch)


def _compare(panel, cache, out, mode, batch):
    versions = SUITES[mode]
    context = mode not in ("versions", "timing")
    adaptive = mode == "v12"
    frames, calendar, manifest = load_panel(panel, cache, out)
    batch["market"] = manifest
    journal = [] if mode != "versions" else None
    decisions = [] if context else None
    low_trades = [] if adaptive else None
    trades, daily, omitted = evaluate(
        frames,
        calendar,
        journal=journal,
        low_trades=low_trades,
        decisions=decisions,
        exits=mode == "exits",
        dynamic=mode == "dynamic",
        multi=mode == "v10",
        quality=mode == "v11",
        adaptive=adaptive,
    )
    if adaptive:
        as_table(low_trades, TRADES).to_csv(out / f"{panel}_low_first.csv", index=False)
        # Keep the same trade schema even in panels with no V11/V12 fills.
        for field in (*fangfangtu_exits.v11.FIELDS, *fangfangtu_exits.v12.FIELDS):
            if field not in trades:
                trades[field] = None
    summary, curves = summarize(trades, daily, calendar, versions)
    yearly = (1 + curves[["gross", "net", "one_tick"]]).groupby(
        [curves.version, curves.symbol, curves.date.str[:4].rename("year")]
    ).prod() - 1
    out.mkdir(exist_ok=True, parents=True)
    if context:
        as_table(decisions, screens(versions)).to_csv(
            out / f"{panel}_decisions.csv", index=False
        )
    if journal is not None:
        as_table(journal, ORDERS).to_csv(out / f"{panel}_orders.csv", index=False)
    for name, table in [
        ("trades", trades),
        ("daily", daily),
        ("omitted", omitted),
        ("summary", summary),
        ("curves", curves),
        ("yearly", yearly.reset_index()),
    ]:
        table.to_csv(out / f"{panel}_{name}.csv", index=False)
    (out / f"{panel}_sha256.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True)
    )
    print(
        panel,
        summary[summary.symbol == "portfolio"].to_string(
            index=False, float_format=lambda n: f"{n:.3%}"
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--panel",
        choices=[
            "history",
            "recent",
            "both",
            "validation",
            "bridge",
            "november",
            "early_nov",
            "july",
        ],
        default="history",
    )
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--v12", action="store_true", help="Regime-specific entries and EMA exits"
    )
    mode.add_argument(
        "--v11",
        action="store_true",
        help="V11 quality filters and runners against V10.4",
    )
    mode.add_argument(
        "--v10", action="store_true", help="Compare multi-timeframe context with V9.5"
    )
    mode.add_argument(
        "--dynamic", action="store_true", help="Compare V8 and rolling V9 rules"
    )
    mode.add_argument("--exits", action="store_true", help="Compare V7 and V8 exits")
    mode.add_argument(
        "--context", action="store_true", help="Compare V6 and V7 context filters"
    )
    mode.add_argument(
        "--timed", action="store_true", help="Use stop entries and export order journal"
    )
    args = parser.parse_args()
    if args.panel in PANELS and not (args.v10 or args.v11 or args.v12):
        parser.error("Use --v10 or --v11 or --v12 for the holdouts")
    if args.panel == "validation" and not (
        args.dynamic or args.v10 or args.v11 or args.v12
    ):
        parser.error(
            "validation is a complete-case diagnostic for --dynamic, --v10 or --v11 or --v12"
        )
    args.cache.mkdir(exist_ok=True, parents=True)
    for panel in ("history", "recent") if args.panel == "both" else (args.panel,):
        name = suite(
            timed=args.timed,
            context=args.context,
            exits=args.exits,
            dynamic=args.dynamic,
            multi=args.v10,
            quality=args.v11,
            adaptive=args.v12,
        )
        out = args.out or Path("results") / f"fft-{name}"
        run(
            panel,
            args.cache,
            out,
            timed=args.timed,
            context=args.context,
            exits=args.exits,
            dynamic=args.dynamic,
            multi=args.v10,
            quality=args.v11,
            adaptive=args.v12,
        )
