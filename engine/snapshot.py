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
        if df[column].isna().any() or df[column].nunique(dropna=False) != 1:
            values = sorted({str(value) for value in df[column].tolist()})
            raise ValueError(f"refusing mixed snapshots on {column}: {values}")
        value = str(df[column].iloc[0]).strip()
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

    from engine.clean import assert_single_feed

    assert_single_feed(df)
    if "feed" not in df.columns or df["feed"].isna().any() or df["feed"].nunique(dropna=False) != 1:
        raise ValueError("refusing run without a single feed stamp")
    feed_tape = tape_of(str(df["feed"].iloc[0]))
    if source_tape != feed_tape:
        raise ValueError(
            f"snapshot source {source_tape} differs from feed {feed_tape} (Yahoo, IEX, Eastmoney)"
        )
