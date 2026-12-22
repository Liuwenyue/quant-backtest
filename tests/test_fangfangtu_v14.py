"""Second-entry filters, fixed-count diagnostics and sparse calendar integrity."""

from types import SimpleNamespace

import pandas as pd
import pytest

from engine import fangfangtu_audit as audit
from engine import fangfangtu_compare as compare
from engine import fangfangtu_report as report
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_diagnostics import (
    diagnostics,
    matched_draws,
    matched_second_entries,
)
from engine.fangfangtu_expand import grid
from engine.fangfangtu_registry import SECOND_ENTRIES, STRATEGIES


@pytest.mark.parametrize("side,sign", [("long", 1), ("short", -1)])
@pytest.mark.parametrize("pattern", ["strict_second", "pullback_2"])
def test_mirrored_direction_gates(side, sign, pattern):
    base = {
        "decision": "eligible",
        "side": side,
        "pattern": pattern,
        "always_in": sign,
        "dir15": 0,
        "dir60": 0,
    }
    for key in ("dir15", "dir60", "always_in"):
        for direction in (1, 0, -1, None, float("nan")):
            row = dict(base, **{key: direction})
            for version in SECOND_ENTRIES:
                if version == "V14_pullback":
                    expected = pattern == "pullback_2"
                elif version == "V14_both":
                    expected = True
                elif key == "always_in":
                    expected = direction == sign
                else:
                    expected = version == "V14_bias" or direction in (0, sign)
                assert STRATEGIES[version].allowed(row) == expected
                assert (
                    audit.course_eligible(SimpleNamespace(**row), version) == expected
                )
    assert not any(
        STRATEGIES[v].allowed(dict(base, decision="rejected")) for v in SECOND_ENTRIES
    )


def test_matched_uses_initial_nav_and_same_day_weights():
    rows = pd.DataFrame(
        {
            "date": ["2025-01-02"] * 2 + ["2025-01-03"],
            "symbol": list(DEFAULT_SYMBOLS),
            "net": [-0.06, 0.03, 0.06],
        }
    )
    rows = rows.assign(
        pattern="strict_second",
        side="long",
        valid_from="11:00",
        entry_time="11:01",
        entry=100.0,
        fraction=1.0,
        exit_time="11:02",
        exit=101.0,
        reason="close",
    )
    trades = pd.concat(
        [rows.assign(version=v) for v in ("V14_both", "V14")], ignore_index=True
    )
    result = matched_second_entries(trades, draws=12)
    assert result == matched_second_entries(trades, draws=12)
    assert result["net_median"] == pytest.approx(0.99 * 1.02 - 1)
    assert result["dd"] == pytest.approx(0.01)
    assert result["dd_median"] == pytest.approx(0.01)
    assert result["dd_at_most_actual"] == 1
    assert matched_draws(rows, rows, draws=5) == pytest.approx([0.99 * 1.02 - 1] * 5)
    with pytest.raises(ValueError, match="subset"):
        matched_second_entries(trades.iloc[1:])
    trades.loc[0, "net"] = 0
    with pytest.raises(AssertionError):
        matched_second_entries(trades)


def flat_bars(index):
    return pd.DataFrame(100.0, index=index, columns=["open", "high", "low", "close"])


def test_sparse_calendar_is_opt_in(tmp_path):
    calendar = grid("2026-11-02", "2026-11-03")
    bars = flat_bars(next(iter(calendar.values())))
    frames = [(s, bars) for s in DEFAULT_SYMBOLS]
    with pytest.raises(ValueError, match="coverage"):
        compare.evaluate(frames, calendar, second=True)
    trades, daily, omitted = compare.evaluate(
        frames, calendar, second=True, sparse=True
    )
    assert trades.empty and len(omitted) == 3 and daily.date.nunique() == 1
    with pytest.raises(ValueError, match="requires V14"):
        compare.run("extra", tmp_path, tmp_path, course=True)


def test_v14_empty_overlap_and_screen_tampering(tmp_path, monkeypatch):
    when = {"recent": "2026-11-02", "extra": "2026-11-03"}

    def panel(name, *_args):
        calendar = grid(when[name], when[name])
        bars = flat_bars(next(iter(calendar.values())))
        return [(s, bars) for s in DEFAULT_SYMBOLS], calendar, {}

    monkeypatch.setattr(compare, "load_panel", panel)
    monkeypatch.setattr(audit, "load_panel", panel)
    monkeypatch.setattr(report, "PANELS", ("recent",))

    def run(name):
        compare.run(name, tmp_path, tmp_path, second=True)
        audit.audit(name, tmp_path, tmp_path)
        diagnostics(name, tmp_path)

    for name in when:
        run(name)
    report.report(tmp_path, tmp_path, mode="v14")
    summary = pd.read_csv(tmp_path / "v14_summary.csv")
    assert set(summary.panel) == {"all", "recent", "extra"}
    assert summary.days.eq(1).all()
    assert pd.read_csv(tmp_path / "v14_matched.csv").draws.eq(0).all()
    assert pd.read_csv(tmp_path / "v14_signals.csv").empty
    when["extra"] = when["recent"]
    run("extra")
    with pytest.raises(ValueError, match="Overlapping extra"):
        report.report(tmp_path, tmp_path, mode="v14")
    path = tmp_path / "recent_decisions.csv"
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="modified"):
        report.load_verified(tmp_path, "recent", mode="v14")
