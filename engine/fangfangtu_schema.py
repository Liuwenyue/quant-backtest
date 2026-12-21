"""Keep zero-observation exports readable with the same key columns."""

import pandas as pd

from engine.fangfangtu_v11 import FIELDS as QUALITY
from engine.fangfangtu_v12 import FIELDS as ADAPTIVE

BASE = [
    "side",
    "first_bar",
    "failure_bar",
    "signal_bar",
    "valid_from",
    "valid_through",
    "extreme",
    "entry_stop",
    "initial_stop",
    "structure_stop",
    "fraction",
    "ambiguous",
]
ORDERS = BASE + ["status", "event_time", "fill", "version", "symbol", "date"]
TRADES = (
    BASE
    + [
        "entry_time",
        "entry",
        "exit_time",
        "exit",
        "reason",
        "gross",
        "net",
        "net_tick",
        "version",
        "symbol",
        "date",
        "exit_model",
        "half_limit",
        "full_limit",
        "half_time",
        "half_price",
        "last_price",
        "open_bias",
        "dir15",
        "dir60",
        "always_in",
        "bias_age",
        "phase",
        "style",
        "reviews",
        "strong_reviews",
        "last_regime",
        "touch_bar",
        "confirmed_at",
        "half_reason",
    ]
    + list(QUALITY + ADAPTIVE)
)


def screens(versions):
    fields = [
        "regime",
        "relative_direction",
        "location",
        "rejected_level",
        "room_ok",
        "window_low",
        "window_high",
        "entry_stop",
        "initial_stop",
        "obstacle",
        "target",
        "room_r",
        "local_level",
        "session_level",
        "opening_level",
        "signal_bar",
        "valid_from",
        "side",
        "good",
        "decision",
        "net_room_r",
        "cost_ok",
        "open_bias",
        "dir15",
        "dir60",
        "always_in",
        "bias_age",
        "phase",
        "style",
        "opening_ok",
        "higher_ok",
        "always_ok",
        "climax_ok",
        "style_cost_ok",
    ]
    return (
        fields
        + list(QUALITY + ADAPTIVE)
        + [f"{v}_status" for v in versions]
        + ["symbol", "date", "previous_level"]
    )


def as_table(records, fields):
    return pd.DataFrame(records) if records else pd.DataFrame(columns=fields)
