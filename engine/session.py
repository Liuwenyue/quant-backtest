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


def session_ends(dates, times) -> dict[str, str]:
    last: dict[str, str] = {}
    for day, bar_time in zip(dates, times):
        day = str(day)
        bar_time = str(bar_time)
        if day not in last or bar_time > last[day]:
            last[day] = bar_time
    return {day: signal_end(bar) for day, bar in last.items()}
