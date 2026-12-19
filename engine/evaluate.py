"""Chronological diagnostics and purged walk-forward evaluation of frozen rules."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from engine.backtest import run
from engine.constants import (
    ATR_WINDOW,
    HOLD_BARS,
    MOM_WINDOW,
    REGIME_DOWN,
    REGIME_UP,
    TRAIN_SESSIONS,
    VOL_SMA_WINDOW,
)
from engine.params import CAP_EXPANDING, RuleParams
from engine.snapshot import assert_snapshot_identity


LOOKBACK_BARS = max(ATR_WINDOW, VOL_SMA_WINDOW, MOM_WINDOW)
MIN_EMBARGO = max(LOOKBACK_BARS, HOLD_BARS)
CONFIRMATION_NOTE = "This window alone is not out-of-sample confirmation."


@dataclass(frozen=True)
class EvaluationProtocol:
    """Precommit for one-minute bars, using the original 10/9 session split.

    Slide the full window by the test length. Score only sessions wholly
    outside the embargo. Use the corrected engine's default commission and
    stop fills. Stop at a positive train sum followed by a negative test sum.
    """

    protocol_id: str = "frozen-rules-v1"
    rules: RuleParams = RuleParams(cap_mode=CAP_EXPANDING)
    train_sessions: int = TRAIN_SESSIONS
    test_sessions: int = 9
    step_sessions: int = 9
    embargo_bars: int = MIN_EMBARGO
    confirmation: bool = False
    role: str = "evaluation protocol, not a PnL baseline"


FROZEN_V1 = EvaluationProtocol()


def _require_protocol(record: EvaluationProtocol | None) -> EvaluationProtocol:
    if not isinstance(record, EvaluationProtocol):
        raise ValueError("a precommitted evaluation protocol is required")
    if record.embargo_bars < MIN_EMBARGO:
        raise ValueError(f"embargo_bars must be at least {MIN_EMBARGO}")
    if record != FROZEN_V1:
        raise ValueError("expected the frozen-rules-v1 precommit")
    return FROZEN_V1


def purge_trades(
    trades: pd.DataFrame, split_index: int, record: EvaluationProtocol | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Filter labels in absolute bar positions before scoring whole sessions."""
    embargo_bars = _require_protocol(record).embargo_bars
    if trades.empty:
        return trades, trades
    signal = trades["signal_idx"]
    train = (signal < split_index) & (trades["exit_idx"] < split_index - embargo_bars)
    test = (signal >= split_index + embargo_bars) & (signal - LOOKBACK_BARS >= split_index)
    return trades.loc[train], trades.loc[test]


def session_returns(df: pd.DataFrame) -> pd.Series:
    """Open of the first bar to close of the last bar. Uses the raw print, after the session."""
    first = df.groupby("date", sort=False)["open"].first()
    last = df.groupby("date", sort=False)["close"].last()
    return last / first - 1.0


def regime_label(ret: float) -> str:
    if ret > REGIME_UP:
        return "up"
    if ret < REGIME_DOWN:
        return "down"
    return "range"


def by_regime(df: pd.DataFrame, trades: pd.DataFrame, net_col: str = "net_stop") -> pd.DataFrame:
    labels = session_returns(df).map(regime_label)
    if trades.empty:
        return pd.DataFrame(columns=["regime", "trades", "total_net"])
    out = trades.copy()
    out["regime"] = out["date"].map(labels)
    grouped = out.groupby("regime", sort=False)[net_col].agg(["count", "sum"])
    grouped = grouped.rename(columns={"count": "trades", "sum": "total_net"})
    return grouped.reset_index()


def chronological_split(df: pd.DataFrame, trades: pd.DataFrame, net_col: str = "net_stop") -> dict:
    """First TRAIN_SESSIONS define nothing new. The rest is evaluated once."""
    days = list(dict.fromkeys(df["date"].astype(str).tolist()))
    train_days = days[:TRAIN_SESSIONS]
    test_days = days[TRAIN_SESSIONS:]
    train_set = set(train_days)
    test_set = set(test_days)

    def _sum(dates: set[str]) -> float:
        if trades.empty:
            return 0.0
        part = trades[trades["date"].isin(dates)]
        return float(part[net_col].sum()) if len(part) else 0.0

    return {
        "train_dates": train_days,
        "test_dates": test_days,
        "train_trades": int(trades["date"].isin(train_set).sum()) if len(trades) else 0,
        "test_trades": int(trades["date"].isin(test_set).sum()) if len(trades) else 0,
        "train_net": _sum(train_set),
        "test_net": _sum(test_set),
    }


def trade_uncertainty(net: pd.Series) -> dict:
    """Dispersion of this sample's trade returns. Not a forecast interval."""
    n = int(len(net))
    if n == 0:
        return {"trades": 0, "expectancy": float("nan"), "std": float("nan"), "se": float("nan")}
    mean = float(net.mean())
    if n < 2:
        return {"trades": n, "expectancy": mean, "std": float("nan"), "se": float("nan")}
    std = float(net.std(ddof=1))
    se = std / (n ** 0.5)
    return {"trades": n, "expectancy": mean, "std": std, "se": se}


def buy_and_hold(df: pd.DataFrame) -> float:
    """First bar's open to last bar's close. One holding period, not a trade sum."""
    return float(df["close"].iloc[-1] / df["open"].iloc[0] - 1.0)


def describe_performance(df: pd.DataFrame, trades: pd.DataFrame, net_col: str = "net_stop") -> dict:
    """Buy-and-hold, up versus down, long versus short, count, expectancy, dispersion.

    ``trade_sum_minus_buy_and_hold`` subtracts one holding-period return from a
    sum of per-trade simple returns. It is not an excess return and it is not
    a baseline. vectorbt's portfolio stats are not used here; those helpers
    price the handwritten close-stop book in ``engine/orders.py``, which is a
    different trade list.
    """
    sessions = session_returns(df)
    labels = sessions.map(regime_label)
    regime_rows = []
    for name in ("up", "down", "range"):
        part = sessions[labels == name]
        if trades.empty:
            net = pd.Series(dtype=float)
        else:
            net = trades.loc[trades["date"].astype(str).isin(part.index.astype(str)), net_col]
        stats = trade_uncertainty(net)
        regime_rows.append(
            {
                "regime": name,
                "sessions": int(len(part)),
                "session_return_sum": float(part.sum()) if len(part) else 0.0,
                "trades": stats["trades"],
                "expectancy": stats["expectancy"],
                "trade_net_sum": float(net.sum()) if len(net) else 0.0,
                "std": stats["std"],
                "se": stats["se"],
            }
        )
    side_rows = []
    for side in ("long", "short"):
        if trades.empty:
            net = pd.Series(dtype=float)
        else:
            net = trades.loc[trades["side"] == side, net_col]
        stats = trade_uncertainty(net)
        side_rows.append(
            {
                "side": side,
                "trades": stats["trades"],
                "expectancy": stats["expectancy"],
                "trade_net_sum": float(net.sum()) if len(net) else 0.0,
                "std": stats["std"],
                "se": stats["se"],
            }
        )
    overall_net = trades[net_col] if len(trades) else pd.Series(dtype=float)
    trade_sum = float(overall_net.sum()) if len(overall_net) else 0.0
    held = buy_and_hold(df)
    return {
        "buy_and_hold": held,
        "sum_of_session_returns": float(sessions.sum()),
        "trade_net_sum": trade_sum,
        "trade_sum_minus_buy_and_hold": trade_sum - held,
        "difference_note": (
            "trade_sum_minus_buy_and_hold subtracts one holding-period return "
            "from a sum of per-trade returns. It is not an excess return and not a baseline."
        ),
        "overall": trade_uncertainty(overall_net),
        "by_regime": pd.DataFrame(regime_rows),
        "by_side": pd.DataFrame(side_rows),
    }


def _score_sessions(bars: pd.DataFrame, trades: pd.DataFrame, dates: list[str]) -> dict:
    if not dates:
        raise ValueError("embargo leaves no sessions to score")
    day_strings = bars["date"].astype(str)
    scored = bars.loc[day_strings.isin(dates)]
    if not trades.empty:
        trades = trades.loc[trades["date"].astype(str).isin(dates)]
    return {"dates": dates, **describe_performance(scored, trades)}


def _evaluate_fold(window: pd.DataFrame, record: EvaluationProtocol) -> dict:
    # Keep embargo bars in the replay so the indicators warm up normally.
    trades = run(window, rules=record.rules)
    split = chronological_split(window, trades)
    day_strings = window["date"].astype(str)
    cut = int(day_strings.searchsorted(split["test_dates"][0]))
    width = record.embargo_bars
    excluded = day_strings.iloc[max(0, cut - width):cut + width].unique().tolist()
    train, test = purge_trades(trades, cut, record)
    train_days = [d for d in split["train_dates"] if d not in excluded]
    test_days = [d for d in split["test_dates"] if d not in excluded]
    return {
        "role": record.role,
        "embargo_bars": width,
        "excluded_dates": excluded,
        "train": _score_sessions(window, train, train_days),
        "test": _score_sessions(window, test, test_days),
    }


def walk_forward(bars: pd.DataFrame, record: EvaluationProtocol | None = None) -> dict:
    """Replay complete windows in order, stopping at the first train/test reversal."""
    record = _require_protocol(record)
    assert_snapshot_identity(bars)
    if "interval" in bars and not bars["interval"].isin(["1m"]).all():
        raise ValueError("frozen-rules-v1 requires 1m bars")
    days = bars["date"].astype(str)
    if not days.is_monotonic_increasing:
        raise ValueError("expected chronological session dates")
    # Slice by position. A date-filtered input can retain its original index.
    ends = days.groupby(days, sort=False).size().cumsum().tolist()
    offsets = [0, *ends]
    size = record.train_sessions + record.test_sessions
    folds = []
    status = "insufficient_sessions"
    for start in range(0, len(ends) - size + 1, record.step_sessions):
        window = bars.iloc[offsets[start]:offsets[start + size]]
        fold = _evaluate_fold(window, record)
        folds.append(fold)
        if fold["train"]["trade_net_sum"] > 0 and fold["test"]["trade_net_sum"] < 0:
            status = "stop"
            break
        status = "complete"
    return {
        "protocol_id": record.protocol_id,
        "role": record.role,
        "confirmation": record.confirmation,
        "confirmation_note": CONFIRMATION_NOTE,
        "sessions": len(ends),
        "status": status,
        "folds": folds,
    }


def format_walk_forward(result: dict) -> str:
    """Render a concise plain-text summary of a walk-forward protocol run."""
    lines = [
        f"Evaluation protocol {result['protocol_id']} ({result['role']}): "
        f"sessions={result['sessions']}, folds={len(result['folds'])}, "
        f"status={result['status']}, confirmation={result['confirmation']}.",
        str(result.get("confirmation_note", CONFIRMATION_NOTE)),
    ]
    for idx, fold in enumerate(result["folds"], start=1):
        train = fold["train"]
        test = fold["test"]
        lines.append(
            f"  fold {idx} (embargo={fold['embargo_bars']} bars, "
            f"excluded={','.join(fold['excluded_dates'])}): "
            f"train {len(train['dates'])} sessions {train['overall']['trades']} trades "
            f"{100.0 * train['trade_net_sum']:.4f}%, "
            f"test {len(test['dates'])} sessions {test['overall']['trades']} trades "
            f"{100.0 * test['trade_net_sum']:.4f}%"
        )
    return "\n".join(lines)
