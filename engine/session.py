"""Signal window. Early-close sessions end the window before the regular 15:30 bound."""

from __future__ import annotations

from engine.constants import EARLY_CLOSE_BUFFER_MIN, EARLY_CLOSE_LAST_BEFORE, SIGNAL_END_REGULAR, SIGNAL_START


def _minutes(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def signal_end(last_bar: str) -> str:
    """Regular sessions keep 15:30. An early close ends 30 minutes before the last bar."""
    if last_bar >= EARLY_CLOSE_LAST_BEFORE:
        return SIGNAL_END_REGULAR
    return _hhmm(_minutes(last_bar) - EARLY_CLOSE_BUFFER_MIN)


def in_signal_window(bar_time: str, end: str, start: str = SIGNAL_START) -> bool:
    return start <= bar_time <= end


def signal_end_for_day(day: str) -> str | None:
    """Signal-window end from the pinned NYSE close, or None on a closed day.

    A regular 16:00 close keeps 15:30. An early close ends 30 minutes before
    the official close. The last bar in a file is not an input.
    """
    from engine.calendar import session_close_hhmm

    close = session_close_hhmm(day)
    if close is None:
        return None
    return signal_end(close)


def session_ends(dates, times=None) -> dict[str, str]:
    """Map each date to its signal-window end.

    ``times`` is accepted and ignored. Inferring the close from the last
    observed bar would treat a truncated series as an early close.
    A holiday maps to 00:00, which lets no bar through.
    """
    del times
    if hasattr(dates, "unique"):
        unique_days = (str(value) for value in dates.unique())
    else:
        unique_days = dict.fromkeys(str(value) for value in dates)
    out: dict[str, str] = {}
    for day in unique_days:
        end = signal_end_for_day(day)
        out[day] = end if end is not None else "00:00"
    return out
