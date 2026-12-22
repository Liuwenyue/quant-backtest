"""Frozen V15 / V15.4 Alpaca Paper signal & stop-order bridge.

Delegates 100% of signal screening, sizing, target, and stop/exit rules to the
frozen ``engine.fangfangtu_*`` modules and enforces ``v15_freeze.json`` before
any evaluation or paper order submission. Never touches live trading hosts.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd

from engine import fangfangtu_v10 as v10
from engine import fangfangtu_v11 as v11
from engine import fangfangtu_v12 as v12
from engine import fangfangtu_v13 as v13
from engine.calendar import nyse
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_context import prior_range, screen
from engine.fangfangtu_dynamic import cost_screen
from engine.fangfangtu_exits import execute
from engine.fangfangtu_expand import NY, PRICE, grid
from engine.fangfangtu_management import Policy, fee_breakeven, policy
from engine.fangfangtu_patterns import SCALE, aggregate, size
from engine.fangfangtu_registry import STRATEGIES
from engine.fangfangtu_timing import protective_stop, trigger
from paper.broker import (
    PAPER_TRADING_URL,
    AlpacaPaperClient,
    LiveHostRejectedError,
    MissingCredentialsError,
)
from paper.fangfangtu_forward import (
    DEFAULT_CACHE_DIR,
    DEFAULT_FORWARD_ROOT,
    DEFAULT_RECENT_SHA,
    ROLE_NOT_OFFICIAL,
    _load_research_anchor,
    fetch_yahoo_day,
    run_forward,
    yahoo_session_closed,
)
from paper.fangfangtu_freeze import (
    DEFAULT_FREEZE_PATH,
    FreezeViolationError,
    verify_freeze,
)
from paper.reconcile import PaperAuditStore

DEFAULT_V15_PAPER_LOG_DIR = Path("paper_logs/v15")
ALLOWED_PAPER_VERSIONS = ("V15", "V15.4")


@dataclass(frozen=True)
class FangfangtuOrderIntent:
    """One causal 5m bar-close stop-order intent from frozen V15 / V15.4."""

    symbol: str
    date: str
    version: str
    pattern: str
    regime: str
    side: str
    order_side: str
    signal_bar: str
    valid_from: str
    valid_through: str
    entry_stop: float
    initial_stop: float
    structure_stop: float
    full_target: float | None
    fee_breakeven_stop: float
    fraction: float
    qty: int
    equity_allocation: float
    feed: str
    dataset_sha256: str
    freeze_sha256: str
    role: str = ROLE_NOT_OFFICIAL


def _normalize_session_rows(bars: pd.DataFrame) -> pd.DataFrame:
    """Normalize a single NYSE session DataFrame with tz-naive ET index and time column."""
    df = bars.copy()
    if "ts" in df.columns:
        idx = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(NY).dt.tz_localize(None)
        df = df[PRICE].copy()
        df.index = idx
    elif isinstance(df.index, pd.DatetimeIndex):
        if df.index.tz is not None:
            df.index = df.index.tz_convert(NY).tz_localize(None)
        df = df[PRICE].copy()
    else:
        raise ValueError("bars must have a DatetimeIndex or UTC 'ts' column")
    df = df.sort_index()
    if df.index.duplicated().any():
        raise ValueError("duplicate minute timestamps in session bars")
    if df.empty or len(df) % 5 != 0:
        raise ValueError("bars must end cleanly on a completed 5-minute bar boundary")
    df["time"] = df.index.strftime("%H:%M")
    return df


def _screen_prefix(
    rows: pd.DataFrame, previous_levels
) -> tuple[list, list, list, dict, list, dict, dict]:
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    selected, channel, decisions = screen(bars, times, previous_levels)
    candidates = selected["V7"]
    ema = v10.session_ema(bars)
    for i, order in candidates.items():
        info = decisions[times[i * 5]]
        limit = policy(
            bars[:i],
            order.side,
            info,
            order.side * round(info["entry_stop"] * SCALE),
        )
        info.update(cost_screen(info, limit, order.side))
        if info["cost_ok"]:
            info.update(v10.assess(bars[:i], order.side, ema))
            info["style_cost_ok"] = cost_screen(
                info, Policy(info["style"]), order.side
            )["cost_ok"]
            if v10.allowed(info, "V10.4"):
                info.update(v11.assess(bars[:i], order, info, ema))
                info.update(v12.assess(bars[i - 1], order.side, info))
    legacy = {
        i: order
        for i, order in candidates.items()
        if STRATEGIES["V12.3"].allowed(decisions[times[i * 5]])
    }
    course_orders, course_decisions = v13.screen_course(
        bars, times, previous_levels, channel, ema, legacy, decisions
    )
    return bars, tape, times, channel, ema, course_orders, course_decisions


def _next_clock(last_time: str) -> tuple[str, str]:
    t0 = pd.Timestamp(f"2000-01-01 {last_time}") + pd.Timedelta(minutes=1)
    t1 = t0 + pd.Timedelta(minutes=4)
    return t0.strftime("%H:%M"), t1.strftime("%H:%M")


def evaluate_latest_v15_intent(
    session_bars: pd.DataFrame,
    previous_levels,
    *,
    symbol: str,
    version: str = "V15",
    equity_allocation: float = 30000.0,
    feed: str = "iex",
    dataset_sha256: str = "",
    freeze_path: Path = DEFAULT_FREEZE_PATH,
) -> FangfangtuOrderIntent | None:
    """Causally evaluate the latest completed 5m bar for a stop-order entry intent.

    ``session_bars`` contains ONLY minutes up to and including the just-closed
    5-minute signal bar. Appends one synthetic placeholder block strictly to
    read the signal index without touching any future prices.
    """
    freeze = verify_freeze(freeze_path)
    sym = str(symbol).strip().upper()
    if sym not in DEFAULT_SYMBOLS:
        raise ValueError(f"Unsupported symbol {sym!r}; allowed: {DEFAULT_SYMBOLS}")
    if version not in ALLOWED_PAPER_VERSIONS:
        raise ValueError(f"version must be one of {ALLOWED_PAPER_VERSIONS}")
    if (
        isinstance(equity_allocation, bool)
        or not isinstance(equity_allocation, (int, float))
        or not math.isfinite(float(equity_allocation))
        or float(equity_allocation) <= 0
    ):
        raise ValueError("equity_allocation must be a positive finite number")

    rows = _normalize_session_rows(session_bars)
    n_bars = len(rows) // 5
    if n_bars < 13:
        return None
    day = rows.index[0].strftime("%Y-%m-%d")
    valid_from, valid_through = _next_clock(rows.time.iat[-1])
    if valid_from >= "16:00":
        return None

    # Append 5 dummy timestamps (never used for screening; only allocates slot n_bars).
    last_close = float(rows["close"].iat[-1])
    next_index = pd.date_range(
        rows.index[-1] + pd.Timedelta(minutes=1), periods=5, freq="min"
    )
    pad = pd.DataFrame(
        {
            "open": last_close,
            "high": last_close,
            "low": last_close,
            "close": last_close,
            "time": next_index.strftime("%H:%M"),
        },
        index=next_index,
    )
    extended = pd.concat([rows, pad])
    bars, tape, times, channel, ema, orders, decisions = _screen_prefix(
        extended, previous_levels
    )

    cfg = STRATEGIES[version]
    prior_pool = {
        i: o
        for i, o in orders.items()
        if i < n_bars and cfg.allowed(decisions[times[5 * i]])
    }
    # Replay completed prefix ONLY to check if a position is already open.
    prior_bars, prior_tape, prior_times = (
        bars[:n_bars],
        tape[: 5 * n_bars],
        times[: 5 * n_bars],
    )
    prior_trades, _ = execute(
        version,
        prior_pool,
        channel,
        prior_bars,
        prior_tape,
        prior_times,
        decisions,
        high_first=True,
        ema=ema[:n_bars],
        regimes={},
    )
    if prior_trades and prior_trades[-1]["reason"] == "session_close":
        # A trade forced out at prefix end means the position is still open at n_bars.
        return None

    order = orders.get(n_bars)
    if order is None:
        return None
    info = decisions[times[5 * n_bars]]
    if not cfg.allowed(info):
        return None

    side = order.side
    extreme = bars[n_bars - 1].h if side == 1 else bars[n_bars - 1].l
    level = trigger(extreme, side)
    entry_stop = level / SCALE
    stop_raw, _ = protective_stop(channel[n_bars], side, order.stop)
    initial_stop = stop_raw / SCALE
    structure_stop = order.stop / SCALE
    fraction = size(entry_stop, structure_stop)
    qty = math.floor(float(equity_allocation) * fraction / entry_stop)
    if qty <= 0:
        return None
    oriented_entry = level * side
    plan = (
        v13.objective(info, side)
        if info.get("step")
        else policy(bars[:n_bars], side, info, oriented_entry)
    )
    full_target = round(side * plan.full / SCALE, 4) if plan.full is not None else None
    be_px = round(side * fee_breakeven(oriented_entry) / SCALE, 4)
    return FangfangtuOrderIntent(
        symbol=sym,
        date=day,
        version=version,
        pattern=str(info["pattern"]),
        regime=str(info["regime"]),
        side="long" if side == 1 else "short",
        order_side="buy" if side == 1 else "sell",
        signal_bar=str(times[5 * (n_bars - 1)]),
        valid_from=valid_from,
        valid_through=valid_through,
        entry_stop=round(entry_stop, 4),
        initial_stop=round(initial_stop, 4),
        structure_stop=round(structure_stop, 4),
        full_target=full_target,
        fee_breakeven_stop=be_px,
        fraction=fraction,
        qty=qty,
        equity_allocation=float(equity_allocation),
        feed=feed,
        dataset_sha256=dataset_sha256,
        freeze_sha256=freeze["freeze_sha256"],
    )


def inspect_session_intents(
    session_bars: pd.DataFrame,
    previous_levels,
    *,
    symbol: str,
    version: str = "V15",
    equity_allocation: float = 30000.0,
    feed: str = "yahoo",
    dataset_sha256: str = "",
    freeze_path: Path = DEFAULT_FREEZE_PATH,
) -> list[FangfangtuOrderIntent]:
    """Walk every 5m close of a session causally and return all emitted intents."""
    rows = _normalize_session_rows(session_bars)
    intents: list[FangfangtuOrderIntent] = []
    for end in range(65, len(rows), 5):
        intent = evaluate_latest_v15_intent(
            rows.iloc[:end],
            previous_levels,
            symbol=symbol,
            version=version,
            equity_allocation=equity_allocation,
            feed=feed,
            dataset_sha256=dataset_sha256,
            freeze_path=freeze_path,
        )
        if intent is not None:
            intents.append(intent)
    return intents


class FangfangtuPaperSession:
    """Submit frozen V15 / V15.4 stop orders to Alpaca Paper with full audit logging."""

    def __init__(
        self,
        client: AlpacaPaperClient,
        *,
        log_dir: str | Path = DEFAULT_V15_PAPER_LOG_DIR,
        freeze_path: Path = DEFAULT_FREEZE_PATH,
    ) -> None:
        self.client = client
        self.freeze_path = Path(freeze_path)
        self.audit = PaperAuditStore(log_dir=log_dir, secrets=client.secret_values())

    def submit_intent(
        self,
        intent: FangfangtuOrderIntent,
        *,
        client_order_id: str | None = None,
    ) -> dict:
        freeze = verify_freeze(self.freeze_path)
        if not isinstance(intent, FangfangtuOrderIntent):
            raise TypeError("Expected FangfangtuOrderIntent")
        if intent.feed != "iex":
            raise ValueError(
                f"Alpaca Paper submission requires feed='iex'; got {intent.feed!r}"
            )
        if intent.version not in ALLOWED_PAPER_VERSIONS:
            raise ValueError(f"Unsupported paper version {intent.version!r}")
        if intent.role != ROLE_NOT_OFFICIAL:
            raise ValueError("Paper intents must remain labeled 'not official'")
        if intent.freeze_sha256 != freeze["freeze_sha256"]:
            raise FreezeViolationError(
                "Intent freeze_sha256 does not match active lock"
            )
        if not intent.dataset_sha256.strip():
            raise ValueError("Intent dataset_sha256 must be non-empty")

        order = self.client.submit_order(
            symbol=intent.symbol,
            side=intent.order_side,
            qty=intent.qty,
            order_type="stop",
            time_in_force="day",
            stop_price=intent.entry_stop,
            client_order_id=client_order_id,
        )
        self.audit.log_event(
            "v15_paper_stop_submitted",
            {
                "order_id": str(order.get("id", "")),
                "status": str(order.get("status", "unknown")),
                "client_order_id": client_order_id,
                **asdict(intent),
            },
        )
        return order


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Frozen V15 / V15.4 forward tracker and Alpaca Paper bridge (not official)"
    )
    parser.add_argument("--freeze", type=Path, default=DEFAULT_FREEZE_PATH)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("freeze-check", help="verify engine code matches v15_freeze.json")

    fwd = sub.add_parser(
        "forward",
        help="archive new completed sessions, replay V15, audit, update ledger",
    )
    fwd.add_argument("--source", choices=("yahoo", "alpaca"), default="yahoo")
    fwd.add_argument("--start", default=None)
    fwd.add_argument("--end", default=None)
    fwd.add_argument("--out", type=Path, default=None)

    insp = sub.add_parser(
        "inspect", help="dry-run causal 5m bar-close intents on one completed session"
    )
    insp.add_argument("--symbol", choices=DEFAULT_SYMBOLS, required=True)
    insp.add_argument("--date", required=True)
    insp.add_argument("--source", choices=("yahoo", "alpaca"), default="yahoo")
    insp.add_argument("--version", choices=ALLOWED_PAPER_VERSIONS, default="V15")
    insp.add_argument("--equity", type=float, default=30000.0)

    subm = sub.add_parser(
        "submit-latest",
        help="evaluate latest closed 5m IEX bar causally and submit stop order to Alpaca Paper",
    )
    subm.add_argument("--symbol", choices=DEFAULT_SYMBOLS, required=True)
    subm.add_argument("--date", required=True)
    subm.add_argument("--version", choices=ALLOWED_PAPER_VERSIONS, default="V15")
    subm.add_argument("--equity", type=float, default=30000.0)
    subm.add_argument("--trading-url", default=PAPER_TRADING_URL)
    subm.add_argument("--log-dir", type=Path, default=DEFAULT_V15_PAPER_LOG_DIR)

    args = parser.parse_args(argv)
    if args.command == "freeze-check":
        try:
            locked = verify_freeze(args.freeze)
        except FreezeViolationError as exc:
            sys.exit(str(exc))
        print(
            json.dumps(
                {
                    "status": "ok",
                    "freeze_sha256": locked["freeze_sha256"],
                    "research_end_date": locked["research_end_date"],
                    "primary_version": locked["primary_version"],
                    "partial_control": locked["partial_control"],
                },
                indent=2,
            )
        )
        return

    if args.command == "forward":
        try:
            manifest = run_forward(
                source=args.source,
                start_date=args.start,
                end_date=args.end,
                out_dir=args.out,
                freeze_path=args.freeze,
            )
        except (
            MissingCredentialsError,
            LiveHostRejectedError,
            FreezeViolationError,
        ) as exc:
            sys.exit(str(exc))
        print(json.dumps(manifest["gates"], indent=2))
        return

    if args.command == "inspect":
        verify_freeze(args.freeze)
        if args.source == "yahoo" and not yahoo_session_closed(args.date):
            sys.exit(
                f"{args.date}: Yahoo inspect requires a completed NYSE session (close + 5 minutes)"
            )
        day_index = grid(args.date, args.date)[args.date]
        prev_day = str(nyse().previous_session(args.date).date())
        prev_index = grid(prev_day, prev_day)[prev_day]
        if args.source == "yahoo":
            snap_dir = DEFAULT_FORWARD_ROOT / "yahoo/snapshots"
            df, sha = fetch_yahoo_day(args.symbol, args.date, snap_dir)
            df = df.reindex(day_index).dropna()
            prev_df = _load_research_anchor(
                args.symbol, prev_day, DEFAULT_CACHE_DIR, DEFAULT_RECENT_SHA
            )
            if (
                prev_df is None
                and (snap_dir / f"{args.symbol}_{prev_day}.json").exists()
            ):
                prev_df, _ = fetch_yahoo_day(args.symbol, prev_day, snap_dir)
            if prev_df is not None:
                prev_df = prev_df.reindex(prev_index).dropna()
        else:
            try:
                client = AlpacaPaperClient()
            except (MissingCredentialsError, LiveHostRejectedError) as exc:
                sys.exit(str(exc))
            raw = client.fetch_iex_bars(args.symbol, args.date, args.date)
            sha = str(raw["snapshot_sha256"].iloc[0])
            df = _normalize_session_rows(raw)
            df = df.reindex(day_index).dropna()
            prev_df = None
        levels = prior_range(prev_df, args.symbol, args.date)
        intents = inspect_session_intents(
            df,
            levels,
            symbol=args.symbol,
            version=args.version,
            equity_allocation=args.equity,
            feed=args.source,
            dataset_sha256=sha,
            freeze_path=args.freeze,
        )
        print(json.dumps([asdict(x) for x in intents], indent=2))
        return

    if args.command == "submit-latest":
        try:
            verify_freeze(args.freeze)
            client = AlpacaPaperClient(trading_url=args.trading_url)
        except (
            MissingCredentialsError,
            LiveHostRejectedError,
            FreezeViolationError,
        ) as exc:
            sys.exit(str(exc))
        raw = client.fetch_iex_bars(args.symbol, args.date, args.date)
        sha = str(raw["snapshot_sha256"].iloc[0])
        prev_day = str(nyse().previous_session(args.date).date())
        try:
            prev_raw = client.fetch_iex_bars(args.symbol, prev_day, prev_day)
            prev_df = _normalize_session_rows(prev_raw)
        except ValueError:
            prev_df = None
        levels = prior_range(prev_df, args.symbol, args.date)
        intent = evaluate_latest_v15_intent(
            raw,
            levels,
            symbol=args.symbol,
            version=args.version,
            equity_allocation=args.equity,
            feed="iex",
            dataset_sha256=sha,
            freeze_path=args.freeze,
        )
        if intent is None:
            print(
                json.dumps(
                    {
                        "submitted": False,
                        "reason": "no causal V15 stop-order signal on latest 5m close",
                        "role": ROLE_NOT_OFFICIAL,
                    },
                    indent=2,
                )
            )
            return
        session = FangfangtuPaperSession(
            client, log_dir=args.log_dir, freeze_path=args.freeze
        )
        order = session.submit_intent(intent)
        print(
            json.dumps(
                {
                    "submitted": True,
                    "order_id": order.get("id"),
                    "status": order.get("status"),
                    "intent": asdict(intent),
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
