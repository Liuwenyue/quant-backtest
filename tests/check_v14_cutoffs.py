"""Offline integration check. Run from the repository root after the V14 report."""

from pathlib import Path

import pandas as pd

from engine.fangfangtu_compare import load_panel, session_rows
from engine.fangfangtu_context import prior_range
from engine.fangfangtu_exits import replay
from engine.fangfangtu_registry import STRATEGIES
from engine.fangfangtu_report import PANELS, load_verified

FIELDS = (
    "side",
    "pattern",
    "regime",
    "decision",
    "signal_bar",
    "always_in",
    "dir15",
    "dir60",
    "entry_stop",
    "structure_stop",
    "initial_stop",
)


def check_cutoff(rows, previous, signal):
    start = rows.index.strftime("%H:%M").tolist().index(signal.valid_from)
    assert (
        start % 5 == 0 and rows.index[start - 5].strftime("%H:%M") == signal.signal_bar
    )
    # Keep only the signal history and the five timestamps needed for activation.
    # Two opposite synthetic gaps replace the future tape. No fills are compared.
    tape = rows.iloc[: start + 5].copy()
    tape["time"] = tape.index.strftime("%H:%M")
    for scale in (0.9, 1.1):
        tape.loc[tape.index[start:], ["open", "high", "low", "close"]] = round(
            scale * tape.close.iat[start - 1], 2
        )
        _, _, _, journal, decisions = replay(tape, previous, second=True)
        (final,) = [x for x in decisions if x["valid_from"] == signal.valid_from]
        for name in FIELDS:
            assert final[name] == getattr(signal, name), (
                signal.date,
                signal.symbol,
                signal.valid_from,
                name,
                final[name],
                getattr(signal, name),
            )
        assert STRATEGIES["V14"].allowed(final) == signal.clear
        orders = [
            r
            for r in journal
            if r["version"] == "V14" and r["valid_from"] == signal.valid_from
        ]
        assert len(orders) == int(pd.notna(signal.valid_through))
        if orders:
            for key in (
                "fraction",
                "entry_stop",
                "initial_stop",
                "structure_stop",
                "valid_through",
            ):
                assert orders[0][key] == getattr(signal, key), key


def run():
    cache = Path("results/fft-cache")
    folder = Path("results/fft-v14-verified")
    signals = pd.read_csv(
        "docs/fangfangtu-results/v14_signals.csv", float_precision="round_trip"
    )
    total = 0
    for panel in (*PANELS, "extra"):
        tables = load_verified(folder, panel, mode="v14")
        decisions = tables["decisions"]
        expected = decisions.pattern.isin(["pullback_2", "strict_second"]).sum()
        subset = signals[signals.panel == panel]
        assert len(subset) == expected
        groups = {(s, d): g for (s, d), g in subset.groupby(["symbol", "date"])}
        frames, calendar, _ = load_panel(panel, cache)
        for symbol, frame in frames:
            previous = None
            for day, rows, reason, reset in session_rows(frame, calendar):
                if reset or reason:
                    previous = None
                if reason:
                    continue
                if (symbol, day) in groups:
                    levels = prior_range(previous, symbol, day)
                    for signal in groups.pop((symbol, day)).itertuples():
                        check_cutoff(rows, levels, signal)
                        total += 1
                previous = rows
        assert not groups
        print(panel, len(subset), "OK")
    assert total == len(signals) > 0
    print(total, "signals checked with both synthetic paths")


if __name__ == "__main__":
    run()
