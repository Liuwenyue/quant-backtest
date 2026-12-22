"""Whole-panel regressions, including zero fills and stale artifacts."""

import json

import pandas as pd
import pytest

from engine import fangfangtu_audit as audit
from engine import fangfangtu_compare as compare
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_batch import digest
from engine.fangfangtu_diagnostics import diagnostics
from engine.fangfangtu_expand import grid
from engine.fangfangtu_registry import SUITES


@pytest.fixture
def flat(tmp_path, monkeypatch):
    calendar = grid("2026-11-02", "2026-11-02")
    index = next(iter(calendar.values()))
    bars = pd.DataFrame(100.0, index=index, columns=["open", "high", "low", "close"])

    def panel(*_args):
        return [(s, bars) for s in DEFAULT_SYMBOLS], calendar, {}

    monkeypatch.setattr(compare, "load_panel", panel)
    monkeypatch.setattr(audit, "load_panel", panel)
    compare.run("recent", tmp_path, tmp_path, adaptive=True)
    return tmp_path


def test_empty_export_audit_diagnostics(flat):
    audit.audit("recent", flat, flat)
    diagnostics("recent", flat)
    table = pd.read_csv(flat / "recent_summary.csv")
    assert len(table) == len(SUITES["v12"]) * (len(DEFAULT_SYMBOLS) + 1)
    assert (
        table.trades.eq(0).all()
        and table.net.eq(0).all()
        and table.win_rate.isna().all()
    )
    for name in [
        "decisions",
        "orders",
        "trades",
        "excursions",
        "risk",
        "paired_trades",
    ]:
        assert pd.read_csv(flat / f"recent_{name}.csv").empty


@pytest.mark.parametrize(
    "field",
    ["wins", "one_tick", "low_first", "active_days", "mean_size", "gross", "win_rate"],
)
def test_incorrect_summary_even_with_matching_digest(flat, field):
    path = flat / "recent_summary.csv"
    summary = pd.read_csv(path)
    summary.loc[0, field] = 42
    summary.to_csv(path, index=False)
    stamp = flat / "recent_run.json"
    data = json.loads(stamp.read_text())
    data["compare"][path.name] = digest(path)
    stamp.write_text(json.dumps(data))
    with pytest.raises(AssertionError):
        audit.audit("recent", flat, flat)
    assert not (flat / "recent_excursions.csv").exists()


def test_replay_invalidates_diagnosis(flat):
    audit.audit("recent", flat, flat)
    stamp = flat / "recent_run.json"
    old = json.loads(stamp.read_text())["run_id"]
    path = flat / "recent_excursions.csv"
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="modified"):
        diagnostics("recent", flat)
    compare.run("recent", flat, flat, adaptive=True)
    assert json.loads(stamp.read_text())["run_id"] != old
    with pytest.raises(ValueError, match="audit"):
        diagnostics("recent", flat)


def test_v13_no_signals_and_report_integrity(tmp_path, monkeypatch):
    from engine import fangfangtu_report as report

    calendar = grid("2026-11-02", "2026-11-02")
    bars = pd.DataFrame(
        100.0,
        index=next(iter(calendar.values())),
        columns=["open", "high", "low", "close"],
    )

    def panel(*_args):
        return [(s, bars) for s in DEFAULT_SYMBOLS], calendar, {}

    monkeypatch.setattr(compare, "load_panel", panel)
    monkeypatch.setattr(audit, "load_panel", panel)
    monkeypatch.setattr(report, "PANELS", ("recent",))
    compare.run("recent", tmp_path, tmp_path, course=True)
    audit.audit("recent", tmp_path, tmp_path)
    diagnostics("recent", tmp_path)
    report.report(tmp_path, tmp_path)
    summary = pd.read_csv(tmp_path / "v13_summary.csv")
    assert set(summary.version) == set(SUITES["v13"])
    assert summary.net.eq(0).all() and summary.trades.eq(0).all()
    assert pd.read_csv(tmp_path / "v13_patterns.csv").empty
    monkeypatch.setattr(report, "PANELS", ("recent", "recent"))
    with pytest.raises(ValueError, match="Overlapping"):
        report.report(tmp_path, tmp_path)
    path = tmp_path / "recent_patterns.csv"
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="modified"):
        report.load_verified(tmp_path, "recent")
