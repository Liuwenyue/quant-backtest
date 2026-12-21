"""Identity of one bar-file snapshot.

A run is locked to a single sha256, source tape, and timestamp. Mixing two
snapshots, or mixing Yahoo full-market volume with Alpaca IEX volume, raises.
"""

from __future__ import annotations

import pandas as pd

SNAPSHOT_COLUMNS = ("snapshot_sha256", "snapshot_source", "snapshot_timestamp")

_YAHOO = {"yahoo"}
_IEX = {"iex", "alpaca", "alpaca_iex"}


def tape_of(name: str) -> str:
    key = str(name).strip().lower()
    if key == "eastmoney":
        return key
    if key in _YAHOO:
        return "yahoo"
    if key in _IEX:
        return "iex"
    raise ValueError(f"unknown volume tape {name!r}")


def assert_snapshot_identity(df: pd.DataFrame) -> None:
    """Refuse a frame that is unlocked or that mixes snapshots or tapes."""
    missing = [column for column in SNAPSHOT_COLUMNS if column not in df.columns]
    if missing:
        raise ValueError(f"refusing run without snapshot identity; missing {missing}")
    if df.empty:
        raise ValueError("refusing run on empty snapshot")

    def require_single_value(column: str) -> str:
        series = df[column]
        first = series.iloc[0]
        if pd.isna(first) or not bool(series.eq(first).fillna(False).all()):
            values = sorted({str(value) for value in series.tolist()})
            raise ValueError(f"refusing mixed snapshots on {column}: {values}")
        value = str(first).strip()
        if not value:
            raise ValueError(f"refusing blank snapshot {column}")
        return value

    for column in SNAPSHOT_COLUMNS:
        require_single_value(column)
    source_tape = tape_of(df["snapshot_source"].iloc[0])
    if source_tape == "eastmoney":
        for field in ("symbol", "interval"):
            if field not in df:
                raise ValueError(f"missing Eastmoney {field}")
            require_single_value(field)

    if "feed" not in df.columns:
        raise ValueError("refusing run without a single feed stamp")
    feed_series = df["feed"]
    first_feed = feed_series.iloc[0]
    if pd.isna(first_feed) or not bool(feed_series.eq(first_feed).fillna(False).all()):
        from engine.clean import assert_single_feed

        assert_single_feed(df)
        raise ValueError("refusing run without a single feed stamp")
    feed_tape = tape_of(str(first_feed))
    if source_tape != feed_tape:
        raise ValueError(
            f"snapshot source {source_tape} differs from feed {feed_tape} (Yahoo, IEX, Eastmoney)"
        )
