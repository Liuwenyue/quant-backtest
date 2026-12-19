"""CLI for live risk operations. Exits before any HTTP call if env keys are absent."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from live.broker import LIVE_TRADING_URL, AlpacaLiveClient, LiveTradingHostError
from live.reconcile import DEFAULT_LIVE_LOG_DIR
from live.risk import LiveGateError
from live.runner import LiveSession
from paper.broker import MissingCredentialsError


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Alpaca Live risk operations CLI (fail-closed, not official)")
    parser.add_argument("--trading-url", default=LIVE_TRADING_URL)
    parser.add_argument("--log-dir", default=str(DEFAULT_LIVE_LOG_DIR))
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("positions", help="list open live positions")

    orders_cmd = sub.add_parser("orders", help="list live orders")
    orders_cmd.add_argument("--status", choices=("open", "closed", "all"), default="open")

    cancel_cmd = sub.add_parser("cancel", help="cancel an open live order")
    cancel_cmd.add_argument("order_id")

    halt_cmd = sub.add_parser("halt", help="cancel all open live orders and latch kill-switch")
    halt_cmd.add_argument("--operator", required=True)
    halt_cmd.add_argument("--reason", required=True)

    clear_cmd = sub.add_parser("clear-halt", help="explicitly clear the live kill-switch latch")
    clear_cmd.add_argument("--operator", required=True)
    clear_cmd.add_argument("--reason", required=True)

    args = parser.parse_args(argv)
    try:
        client = AlpacaLiveClient(trading_url=args.trading_url)
    except (MissingCredentialsError, LiveTradingHostError) as exc:
        sys.exit(str(exc))

    session = LiveSession(client, log_dir=Path(args.log_dir))
    try:
        if args.command == "positions":
            print(json.dumps(session.list_positions(), indent=2))
            return
        if args.command == "orders":
            print(json.dumps(session.list_orders(status=args.status), indent=2))
            return
        if args.command == "cancel":
            print(json.dumps(session.cancel_order(args.order_id), indent=2))
            return
        if args.command == "halt":
            print(json.dumps(session.manual_halt(operator=args.operator, reason=args.reason), indent=2))
            return
        if args.command == "clear-halt":
            state = session.clear_halt(operator=args.operator, reason=args.reason)
            print(json.dumps({"halted": state.halted, "operator": state.operator, "reason": state.reason, "updated_at": state.updated_at}, indent=2))
            return
    except LiveGateError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
