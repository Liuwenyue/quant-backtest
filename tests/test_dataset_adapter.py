"""Named, hashed local dataset adapter and frozen-rule replay checks."""

from __future__ import annotations

import socket
from pathlib import Path

import pandas as pd
import pytest

from engine.constants import CAP_MULTIPLE, HOLD_BARS, STOP, TARGET, THRESH_FLOOR
from engine.data import (
    BARS_V3,
    DERIVED_DATASET_COLUMNS,
    DatasetSpec,
    ROOT,
    TRADES_BLACKOUT,
    TRADES_NO_BLACKOUT,
    compare_overlap,
    get_dataset_spec,
    load_bars,
    load_dataset,
    load_trades,
    replay_dataset,
    sha256,
)
from engine.legacy import run_close_stops
from engine.snapshot import SNAPSHOT_COLUMNS, assert_snapshot_identity


def test_registry_loads_bundled_v3_without_network_and_reproduces_official_books(monkeypatch):
    def blocked_socket(*_args, **_kwargs):
        raise AssertionError("load_dataset must not open a network socket")

    monkeypatch.setattr(socket, "socket", blocked_socket)
    spec = get_dataset_spec("nvda_v3_clean_yahoo")
    bars = load_dataset(spec)
    bars_by_name = load_dataset("nvda_v3_clean_yahoo")
    assert bars.equals(bars_by_name)
    assert_snapshot_identity(bars)
    for column in SNAPSHOT_COLUMNS:
        assert bars[column].nunique() == 1
    assert bars["snapshot_sha256"].iloc[0] == sha256(ROOT / BARS_V3)
    assert bars["feed"].iloc[0] == "yahoo"
    assert bars["snapshot_source"].iloc[0] == "yahoo"

    reports = {row["blackout"]: row for row in replay_dataset(spec)}
    none_row = reports["none"]
    handover_row = reports["handover"]
    expected_none = load_trades(TRADES_NO_BLACKOUT)
    expected_handover = load_trades(TRADES_BLACKOUT)

    assert none_row["verdict"] == "reproduced_official_book"
    assert handover_row["verdict"] == "reproduced_official_book"
    assert none_row["trades"] == 56
    assert none_row["sum_net_pct"] == pytest.approx(float(expected_none["net_pct"].sum()), abs=1e-9)
    assert handover_row["trades"] == 38
    assert handover_row["sum_net_pct"] == pytest.approx(float(expected_handover["net_pct"].sum()), abs=1e-9)
    assert none_row["overlap_close_mismatches"] == 0
    assert none_row["overlap_volume_mismatches"] == 0
    assert none_row["rules_locked"] == {
        "stop": STOP,
        "target": TARGET,
        "hold": HOLD_BARS,
        "threshold": THRESH_FLOOR,
        "cap_multiple": CAP_MULTIPLE,
    }

    replay_none = run_close_stops(bars)
    assert replay_none[["date", "signal_time", "side", "reason", "net_pct"]].equals(
        expected_none[["date", "signal_time", "side", "reason", "net_pct"]]
    )


def test_unknown_dataset_and_path_traversal_are_rejected(tmp_path: Path):
    with pytest.raises(KeyError, match="unknown dataset"):
        get_dataset_spec("does-not-exist")
    with pytest.raises(ValueError, match="relative_path"):
        load_dataset(DatasetSpec("abs", "/etc/passwd", "iex", "NVDA"), root=tmp_path)
    with pytest.raises(ValueError, match="escapes root"):
        load_dataset(DatasetSpec("escape", "../NVDA_v3_clean_bars.csv", "iex", "NVDA"), root=tmp_path)
    with pytest.raises(ValueError, match="unknown volume tape"):
        load_dataset(DatasetSpec("bad_feed", "x.csv", "polygon", "NVDA"), root=tmp_path)

    bad_cols = tmp_path / "missing.csv"
    pd.DataFrame({"ts": ["2026-11-02T14:30:00Z"], "close": [100.0]}).to_csv(bad_cols, index=False)
    with pytest.raises(ValueError, match="missing required columns"):
        load_dataset(DatasetSpec("missing", "missing.csv", "iex", "NVDA"), root=tmp_path)

    bad_ohlcv = tmp_path / "bad_ohlcv.csv"
    pd.DataFrame(
        {
            "ts": ["2026-11-02T14:30:00Z"],
            "open": [100.0],
            "high": [101.0],
            "low": [99.0],
            "close": [102.0],
            "volume": [100.0],
            "date": ["2026-11-02"],
            "time": ["09:30"],
        }
    ).to_csv(bad_ohlcv, index=False)
    with pytest.raises(ValueError, match="invalid OHLCV"):
        load_dataset(DatasetSpec("bad_ohlcv", "bad_ohlcv.csv", "iex", "NVDA"), root=tmp_path)


def test_compare_overlap_handles_disjoint_timestamps():
    source = load_bars(BARS_V3).head(2)
    other = pd.DataFrame(
        {
            "ts": ["2025-01-02T14:30:00+00:00"],
            "close": [100.0],
            "volume": [10.0],
        }
    )
    assert compare_overlap(other, source) == {
        "overlap_bars": 0,
        "overlap_close_mismatches": 0,
        "overlap_volume_mismatches": 0,
    }


def test_new_iex_sample_drops_stored_derived_columns_reports_new_sample_and_blocks_mixing(tmp_path: Path):
    source = load_bars(BARS_V3).copy()
    raw_only = source[["ts", "open", "high", "low", "close", "volume", "et", "date", "time", "vwap"]].copy()
    # Perturb volume to represent a different tape (IEX) and poison stored VWAP.
    raw_only["volume"] = (source["vol_raw"].astype(float) * 0.03).round(2)
    raw_only["vwap"] = 999999.0
    sample_path = tmp_path / "nvda_iex_sample.csv"
    raw_only.to_csv(sample_path, index=False)

    spec = DatasetSpec(
        name="nvda_iex_fixture",
        relative_path="nvda_iex_sample.csv",
        feed="iex",
        symbol="NVDA",
    )
    loaded = load_dataset(spec, root=tmp_path)
    assert_snapshot_identity(loaded)
    assert loaded["feed"].iloc[0] == "iex"
    assert loaded["snapshot_source"].iloc[0] == "iex"
    assert loaded["snapshot_sha256"].iloc[0] == sha256(sample_path)
    for column in DERIVED_DATASET_COLUMNS:
        assert column not in loaded.columns

    # Mixing Yahoo and IEX frames must raise through snapshot identity check.
    mixed = pd.concat([source.head(2), loaded.head(2)], ignore_index=True)
    with pytest.raises(ValueError, match="mixed snapshots"):
        assert_snapshot_identity(mixed)

    overlap = compare_overlap(loaded, source)
    assert overlap["overlap_bars"] == len(source)
    assert overlap["overlap_close_mismatches"] == 0
    assert overlap["overlap_volume_mismatches"] > 0

    reports = replay_dataset(spec, root=tmp_path)
    assert len(reports) == 2
    for row in reports:
        assert row["dataset_name"] == "nvda_iex_fixture"
        assert row["feed"] == "iex"
        assert row["symbol"] == "NVDA"
        assert row["sha256"] == sha256(sample_path)
        assert row["verdict"] == "new_sample"
        assert row["overlap_volume_mismatches"] > 0
        assert row["rules_locked"] == {
            "stop": STOP,
            "target": TARGET,
            "hold": HOLD_BARS,
            "threshold": THRESH_FLOOR,
            "cap_multiple": CAP_MULTIPLE,
        }


def test_snapshot_identity_rejects_empty_and_blank_fields():
    bars = load_bars().head(2).copy()
    with pytest.raises(ValueError, match="empty snapshot"):
        assert_snapshot_identity(bars.iloc[0:0])

    for column in ("snapshot_sha256", "snapshot_timestamp"):
        blank = bars.copy()
        blank[column] = "   "
        with pytest.raises(ValueError, match=f"blank snapshot {column}"):
            assert_snapshot_identity(blank)

    eastmoney_blank = bars.copy()
    eastmoney_blank["snapshot_source"] = "eastmoney"
    eastmoney_blank["feed"] = "eastmoney"
    eastmoney_blank["symbol"] = "NVDA"
    eastmoney_blank["interval"] = " "
    with pytest.raises(ValueError, match="blank snapshot interval"):
        assert_snapshot_identity(eastmoney_blank)


def test_dataset_loader_and_overlap_reject_blank_unordered_or_duplicate_timestamps(tmp_path: Path):
    valid_row = {
        "ts": "2026-11-02T14:30:00Z",
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 100.0,
        "date": "2026-11-02",
        "time": "09:30",
    }
    ok_path = tmp_path / "ok.csv"
    pd.DataFrame([valid_row]).to_csv(ok_path, index=False)
    with pytest.raises(ValueError, match="name and symbol"):
        load_dataset(DatasetSpec(" ", "ok.csv", "iex", "NVDA"), root=tmp_path)
    with pytest.raises(ValueError, match="name and symbol"):
        load_dataset(DatasetSpec("ok", "ok.csv", "iex", " "), root=tmp_path)

    nan_ts = tmp_path / "nan_ts.csv"
    pd.DataFrame([valid_row, {**valid_row, "ts": None, "time": "09:31"}]).to_csv(nan_ts, index=False)
    with pytest.raises(ValueError, match="missing or blank ts"):
        load_dataset(DatasetSpec("nan_ts", "nan_ts.csv", "iex", "NVDA"), root=tmp_path)

    unordered = tmp_path / "unordered.csv"
    pd.DataFrame(
        [
            {**valid_row, "ts": "2026-11-02T14:31:00Z", "time": "09:31"},
            valid_row,
        ]
    ).to_csv(unordered, index=False)
    with pytest.raises(ValueError, match="unique, increasing ts"):
        load_dataset(DatasetSpec("unordered", "unordered.csv", "iex", "NVDA"), root=tmp_path)

    dup = tmp_path / "dup.csv"
    pd.DataFrame([valid_row, valid_row]).to_csv(dup, index=False)
    with pytest.raises(ValueError, match="unique, increasing ts"):
        load_dataset(DatasetSpec("dup", "dup.csv", "iex", "NVDA"), root=tmp_path)

    bad_date = tmp_path / "bad_date.csv"
    pd.DataFrame([{**valid_row, "date": "2026/11/02"}]).to_csv(bad_date, index=False)
    with pytest.raises(ValueError, match="invalid date format"):
        load_dataset(DatasetSpec("bad_date", "bad_date.csv", "iex", "NVDA"), root=tmp_path)

    wrong_et_date = tmp_path / "wrong_et_date.csv"
    pd.DataFrame([{**valid_row, "date": "2026-11-03"}]).to_csv(wrong_et_date, index=False)
    with pytest.raises(ValueError, match="date column disagrees"):
        load_dataset(DatasetSpec("wrong_et_date", "wrong_et_date.csv", "iex", "NVDA"), root=tmp_path)

    wrong_et_time = tmp_path / "wrong_et_time.csv"
    pd.DataFrame([{**valid_row, "time": "14:30"}]).to_csv(wrong_et_time, index=False)
    with pytest.raises(ValueError, match="time column disagrees"):
        load_dataset(DatasetSpec("wrong_et_time", "wrong_et_time.csv", "iex", "NVDA"), root=tmp_path)

    dup_frame = pd.DataFrame([valid_row, valid_row])
    single_frame = pd.DataFrame([valid_row])
    with pytest.raises(ValueError, match="duplicate timestamps"):
        compare_overlap(dup_frame, single_frame)
    with pytest.raises(ValueError, match="duplicate timestamps"):
        compare_overlap(single_frame, dup_frame)
