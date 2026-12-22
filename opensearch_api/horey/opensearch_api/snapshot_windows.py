"""
The time windows of an OpenSearch snapshot, all fixed by the anchor (the engine's: by default one hour before the first
capture, rounded down to 5 minutes; an after snapshot reuses its baseline's): the data window of the last
data_window_days before the anchor, split at UTC midnights into day windows (closed days are complete before the
anchor's day), the monitors' period end, and the live window just before now (not anchored).
"""

import dataclasses

from horey.snapshot_contract.timeutil import from_milliseconds

DAY_MS = 86400000
MINUTE_MS = 60000


@dataclasses.dataclass(frozen=True)
class DayWindow:
    """
    One day of the data window: [start_ms, end_ms), the UTC day it belongs to, and whether it is closed (the whole
    UTC day lies before the anchor's day).
    """

    day: str
    start_ms: int
    end_ms: int
    closed: bool

    @property
    def name(self) -> str:
        """
        The file name part of the day ("2026-12-19").
        """

        return self.day


def day_name(milliseconds: int) -> str:
    """
    The UTC date of an instant, "YYYY-MM-DD".
    """

    return from_milliseconds(milliseconds).strftime("%Y-%m-%d")


def data_window(anchor_ms: int, data_window_days: int) -> tuple[int, int]:
    """
    [anchor - data_window_days, anchor).
    """

    return anchor_ms - data_window_days * DAY_MS, anchor_ms


def day_windows(anchor_ms: int, data_window_days: int) -> list[DayWindow]:
    """
    The data window split at UTC midnights, oldest first: a partial first day, whole days, the anchor's partial day.
    """

    start, end = data_window(anchor_ms, data_window_days)
    anchor_day_start = anchor_ms - anchor_ms % DAY_MS
    windows = []
    moment = start
    while moment < end:
        day_start = moment - moment % DAY_MS
        window_end = min(day_start + DAY_MS, end)
        windows.append(DayWindow(day=day_name(day_start), start_ms=moment, end_ms=window_end, closed=day_start + DAY_MS <= anchor_day_start))
        moment = window_end
    return windows


def live_window(now_ms: int, window_minutes: int = 15, lag_minutes: int = 2) -> tuple[int, int]:
    """
    The live check's window: [now - window_minutes, now - lag_minutes), rounded down to the minute.
    """

    now_ms -= now_ms % MINUTE_MS
    return now_ms - window_minutes * MINUTE_MS, now_ms - lag_minutes * MINUTE_MS
