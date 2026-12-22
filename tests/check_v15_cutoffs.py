"""Offline causality check for V15: verifies both entry decisions and in-trade exits."""

from pathlib import Path

from engine.fangfangtu_compare import load_panel, session_rows
from engine.fangfangtu_context import prior_range
from engine.fangfangtu_exits import replay
from engine.fangfangtu_report import PANELS, load_verified


def check_trade_cutoffs(rows, previous, trade):
    """Mask every minute after each in-trade review point with synthetic +-10% jumps."""
    times = rows.index.strftime("%H:%M").tolist()
    exit_idx = times.index(trade.exit_time)
    start_bar = times.index(trade.valid_from) // 5
    exit_bar = exit_idx // 5

    # 1. At every 5m bar boundary strictly before exit_bar, replacing all later bars
    #    with extreme jumps must NOT alter any pre-cutoff behavior (i.e. trade must still
    #    enter identically and must NOT exit at or before bar k).
    review_cuts = list(range(start_bar + 1, exit_bar + 1))
    checked = 0
    for cut_bar in review_cuts:
        cut_min = cut_bar * 5
        if cut_min >= len(rows):
            continue
        for scale in (0.9, 1.1):
            tape = rows.copy()
            tape["time"] = times
            fill_px = round(scale * float(tape.close.iat[cut_min - 1]), 2)
            tape.loc[tape.index[cut_min:], ["open", "high", "low", "close"]] = fill_px
            deals, _, _, _, _ = replay(tape, previous, manage_exits=True)
            matched = [
                t
                for t in deals["V15"]
                if t["valid_from"] == trade.valid_from and t["side"] == trade.side
            ]
            assert len(matched) == 1, (trade.date, trade.symbol, cut_bar, scale)
            actual = matched[0]
            assert actual["entry_time"] == trade.entry_time
            assert actual["entry"] == trade.entry
            assert actual["fraction"] == trade.fraction
            # Must not have exited strictly before the perturbed boundary cut_min.
            assert times.index(actual["exit_time"]) >= cut_min, (
                trade.date,
                trade.symbol,
                cut_bar,
                actual["exit_time"],
                times[cut_min],
            )
            checked += 1

    # 2. Replacing every minute strictly AFTER exit_idx with +-10% jumps must reproduce
    #    the EXACT same exit_time, exit price, reason, and net return!
    if exit_idx + 1 < len(rows):
        for scale in (0.9, 1.1):
            tape = rows.copy()
            tape["time"] = times
            fill_px = round(scale * float(tape.close.iat[exit_idx]), 2)
            tape.loc[tape.index[exit_idx + 1 :], ["open", "high", "low", "close"]] = (
                fill_px
            )
            deals, _, _, _, _ = replay(tape, previous, manage_exits=True)
            matched = [
                t
                for t in deals["V15"]
                if t["valid_from"] == trade.valid_from and t["side"] == trade.side
            ]
            assert len(matched) == 1
            actual = matched[0]
            for field in (
                "entry_time",
                "entry",
                "fraction",
                "exit_time",
                "exit",
                "reason",
                "net",
            ):
                assert actual[field] == getattr(trade, field), (
                    trade.date,
                    trade.symbol,
                    field,
                    actual[field],
                    getattr(trade, field),
                )
            checked += 1
    return checked


def run():
    cache = Path("results/fft-cache")
    folder = Path("results/fft-v15-verified")
    total_trades = 0
    total_checks = 0
    for panel in (*PANELS, "extra"):
        tables = load_verified(folder, panel, mode="v15")
        v15_trades = tables["trades"]
        v15_trades = v15_trades[v15_trades.version == "V15"]
        if v15_trades.empty:
            print(panel, "0 trades OK")
            continue
        groups = {(s, d): g for (s, d), g in v15_trades.groupby(["symbol", "date"])}
        frames, calendar, _ = load_panel(panel, cache)
        panel_checks = 0
        for symbol, frame in frames:
            previous = None
            for day, rows, reason, reset in session_rows(frame, calendar):
                if reset or reason:
                    previous = None
                if reason:
                    continue
                if (symbol, day) in groups:
                    levels = prior_range(previous, symbol, day)
                    for trade in groups.pop((symbol, day)).itertuples():
                        panel_checks += check_trade_cutoffs(rows, levels, trade)
                        total_trades += 1
                previous = rows
        assert not groups
        total_checks += panel_checks
        print(panel, len(v15_trades), "trades,", panel_checks, "cutoff replays OK")
    assert total_trades > 0
    print(
        f"Total: {total_trades} V15 trades, {total_checks} synthetic cutoff replays OK"
    )


if __name__ == "__main__":
    run()
