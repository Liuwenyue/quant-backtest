"""CLI for Alpaca Paper operations. Exits before any HTTP call if env keys are absent."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from engine.data import DatasetSpec, load_dataset
from paper.broker import (
    PAPER_TRADING_URL,
    AlpacaPaperClient,
    LiveHostRejectedError,
    MissingCredentialsError,
)
from paper.reconcile import DEFAULT_LOG_DIR
from paper.runner import PaperSession
from paper.signals import latest_bar_signal


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Alpaca Paper CLI (educational, not official)")
    parser.add_argument("--trading-url", default=PAPER_TRADING_URL)
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR))
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("positions", help="list open paper positions")

    orders_cmd = sub.add_parser("orders", help="list paper orders")
    orders_cmd.add_argument("--status", choices=("open", "closed", "all"), default="open")

    cancel_cmd = sub.add_parser("cancel", help="cancel an open paper order")
    cancel_cmd.add_argument("order_id")

    submit_cmd = sub.add_parser("submit-latest", help="evaluate latest IEX CSV bar causally and submit if signaled")
    submit_cmd.add_argument("--csv", required=True, help="local repo-relative IEX bar CSV")
    submit_cmd.add_argument("--symbol", required=True)
    submit_cmd.add_argument("--qty", type=float, required=True)

    args = parser.parse_args(argv)
    try:
        client = AlpacaPaperClient(trading_url=args.trading_url)
    except (MissingCredentialsError, LiveHostRejectedError) as exc:
        sys.exit(str(exc))

    session = PaperSession(client, log_dir=Path(args.log_dir))
    if args.command == "positions":
        print(json.dumps(session.list_positions(), indent=2))
        return
    if args.command == "orders":
        print(json.dumps(session.list_orders(status=args.status), indent=2))
        return
    if args.command == "cancel":
        print(json.dumps(session.cancel_order(args.order_id), indent=2))
        return
    if args.command == "submit-latest":
        spec = DatasetSpec(
            name=f"paper_cli_{args.symbol.lower()}",
            relative_path=args.csv,
            feed="iex",
            symbol=args.symbol.upper(),
        )
        bars = load_dataset(spec, root=Path.cwd())
        signal = latest_bar_signal(bars, symbol=args.symbol)
        if signal is None:
            print(json.dumps({"submitted": False, "reason": "no causal signal on latest bar", "role": "not official"}))
            return
        order = session.submit_signal(signal, qty=args.qty)
        print(json.dumps({"submitted": True, "order_id": order.get("id"), "status": order.get("status"), "role": "not official"}))


if __name__ == "__main__":
    main()
