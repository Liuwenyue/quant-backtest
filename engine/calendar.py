"""NYSE session closes from a pinned exchange_calendars build.

Early closes and holidays are read from that calendar. They are not inferred
from the last bar present in a file, so a truncated series cannot move the
signal window. pandas_market_calendars is not imported; it delegates to this
library, and the pin below is the calendar the engine actually calls.
"""

from __future__ import annotations

import pandas as pd

PINNED_EXCHANGE_CALENDARS = "4.13.1"
NYSE_CALENDAR = "XNYS"

_CALENDAR = None
_CLOSE_CACHE: dict[tuple[int, str], str | None] = {}


def nyse():
    """Return the pinned XNYS calendar. A different installed version raises."""
    global _CALENDAR
    import exchange_calendars as xcals

    if xcals.__version__ != PINNED_EXCHANGE_CALENDARS:
        raise RuntimeError(
            f"exchange_calendars {xcals.__version__} is installed; "
            f"this engine pins {PINNED_EXCHANGE_CALENDARS}"
        )
    if _CALENDAR is None:
        # The library default moves with the system clock and drops older history.
        _CALENDAR = xcals.get_calendar(NYSE_CALENDAR, start="1970-01-01", end="2035-12-31")
    return _CALENDAR


def is_session(day: str) -> bool:
    return session_close_hhmm(day) is not None


def session_close_hhmm(day: str) -> str | None:
    """Official close in America/New_York, or None when the date is not a session."""
    cal = nyse()
    day_key = str(day)
    cache_key = (id(cal), day_key)
    if cache_key in _CLOSE_CACHE:
        return _CLOSE_CACHE[cache_key]
    ts = pd.Timestamp(day_key)
    if not cal.is_session(ts):
        _CLOSE_CACHE[cache_key] = None
        return None
    close = cal.session_close(ts).tz_convert("America/New_York")
    result = f"{close.hour:02d}:{close.minute:02d}"
    _CLOSE_CACHE[cache_key] = result
    return result
