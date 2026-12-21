"""Open bars are looser. One bad bar does not fail the file. No live call without keys."""

from datetime import datetime, timedelta, timezone

from pathlib import Path

import pandas as pd
import pytest

from legacy import alpaca_validate
from legacy.alpaca_validate import check
from engine.data import DatasetSpec, load_dataset


def _day(n=30, volume=1_000, start_hour=14, start_minute=30):
    start = datetime(2026, 11, 2, start_hour, start_minute, tzinfo=timezone.utc)
    # 14:30 UTC is 09:30 ET in November.
    rows = []
    for i in range(n):
        ts = start + timedelta(minutes=i)
        rows.append(
            {
                "ts": ts,
                "open": 100.0,
                "high": 100.2,
                "low": 99.8,
                "close": 100.0,
                "volume": volume,
                "feed": "iex",
            }
        )
    return pd.DataFrame(rows)


def test_open_bar_volume_is_looser_than_a_midday_bar():
    df = _day(40, volume=1_000)
    # 20x the day's median: inside the open multiple (30x), outside the regular multiple (10x).
    df.loc[0, "volume"] = 20_000
    df.loc[20, "volume"] = 20_000
    result = check(df, "NVDA")
    times = set(result["isolated_rows"]["time"])
    assert "09:30" not in times
    assert "09:50" in times
    assert result["verdict"] == "PASS_WITH_ISOLATED_BARS"


def test_one_bad_bar_does_not_fail_the_file_and_a_pile_of_them_does():
    ok = _day(40, volume=1_000)
    ok.loc[20, "volume"] = 50_000
    assert check(ok, "NVDA")["verdict"] == "PASS_WITH_ISOLATED_BARS"
    bad = _day(40, volume=1_000)
    bad.loc[10:, "volume"] = 50_000
    assert check(bad, "NVDA")["verdict"] == "FAIL"
    assert check(ok.iloc[0:0], "NVDA")["verdict"] == "FAIL"


def test_relative_check_uses_the_day_not_one_global_median():
    quiet = _day(60, volume=100)
    busy = _day(30, volume=10_000)
    busy["ts"] = busy["ts"] + timedelta(days=1)
    both = pd.concat([quiet, busy], ignore_index=True)
    # 1.5x the busy day's median, so a daily check leaves it. A single median of the
    # whole file sits near the quiet day's 100, and 15_000 would look like an outlier.
    both.loc[len(quiet) + 10, "volume"] = 15_000
    result = check(both, "NVDA")
    assert result["isolated"] == 0
    assert result["verdict"] == "PASS"


def test_missing_keys_do_not_call_the_network(monkeypatch):
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)

    def _boom(*args, **kwargs):
        raise AssertionError("live pull should be skipped when keys are unset")

    monkeypatch.setattr(alpaca_validate.requests, "get", _boom)
    with pytest.raises(SystemExit) as exc:
        alpaca_validate.main([])
    assert "APCA_API_KEY_ID" in str(exc.value)


def test_stale_failed_run_comment_is_gone_from_the_validator():
    text = (alpaca_validate.OUT_DIR and open(alpaca_validate.__file__, encoding="utf-8").read())
    assert "-3.58" not in text
    original = open(alpaca_validate.OUT_DIR + "/original/alpaca_validate.py", encoding="utf-8").read()
    assert "-3.58" in original


def test_fetch_rest_output_loads_via_dataset_adapter_and_validates_inputs(monkeypatch, tmp_path: Path):
    class _FakeResp:
        def __init__(self, payload):
            self.status_code = 200
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    payload = {
        "bars": {
            "NVDA": [
                {"t": "2026-11-02T14:30:00Z", "o": 100.0, "h": 100.5, "l": 99.8, "c": 100.2, "v": 1500},
                {"t": "2026-11-02T14:31:00Z", "o": 100.2, "h": 100.6, "l": 100.1, "c": 100.4, "v": 1600},
            ]
        },
        "next_page_token": None,
    }
    monkeypatch.setattr(alpaca_validate.requests, "get", lambda *a, **k: _FakeResp(payload))
    df = alpaca_validate.fetch_rest("nvda", "key", "secret", "2026-11-02", "2026-11-02")
    assert list(df.columns) == ["ts", "open", "high", "low", "close", "volume", "et", "date", "time", "feed"]

    csv_path = tmp_path / "alpaca_NVDA_1m_bars.csv"
    df.to_csv(csv_path, index=False)
    loaded = load_dataset(
        DatasetSpec("alpaca_nvda_fixture", "alpaca_NVDA_1m_bars.csv", "iex", "NVDA"),
        root=tmp_path,
    )
    assert len(loaded) == 2
    assert loaded["feed"].iloc[0] == "iex"
    assert check(pd.read_csv(csv_path), "NVDA")["verdict"] == "PASS"

    with pytest.raises(ValueError, match="invalid symbol"):
        alpaca_validate.fetch_rest("../evil", "key", "secret", "2026-11-02", "2026-11-02")
    with pytest.raises(ValueError, match="must not be after"):
        alpaca_validate.fetch_rest("NVDA", "key", "secret", "2026-11-05", "2026-11-02")

    loop_payload = {
        "bars": {"NVDA": payload["bars"]["NVDA"]},
        "next_page_token": "repeat-token",
    }
    monkeypatch.setattr(alpaca_validate.requests, "get", lambda *a, **k: _FakeResp(loop_payload))
    with pytest.raises(RuntimeError, match="repeated next_page_token"):
        alpaca_validate.fetch_rest("NVDA", "key", "secret", "2026-11-02", "2026-11-02")
