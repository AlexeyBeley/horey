"""
Time arguments and instants: "now", "now-<n>[s|m|h|d|w]", epoch milliseconds or ISO 8601, parsed to aware UTC datetimes
and converted to what an endpoint expects; ISO 8601 UTC strings; epoch milliseconds; the anchor every window of a
snapshot ends at.
"""

import datetime
import re
from typing import Any

RELATIVE_TIME_REGEX = re.compile(r"^now(?:-(\d+)([smhdw]))?$")
# The relative date math syntax a query API takes as is: e.g. "now-1d/d", "now-1M".
DATE_MATH_TIME_REGEX = re.compile(r"^now(?:[+-]\d+[smhdwMy])*(?:/[smhdwMy])?$")
EPOCH_MILLISECONDS_REGEX = re.compile(r"^[0-9]{1,15}$")
UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
TIME_FORMATS = ('"now", "now-<n>[s|m|h|d|w]" (e.g. "now-6h"), epoch milliseconds (e.g. 1767225600000) or ISO 8601 '
                '(e.g. "2026-01-01T00:00:00Z")')


def utc_now() -> datetime.datetime:
    """
    The current time, UTC. Patched by the tests.

    :return:
    """

    return datetime.datetime.now(datetime.timezone.utc)


def parse_time(value: str | int | float) -> datetime.datetime:
    """
    Parse a time argument.

    :param value: "now", "now-<n>[s|m|h|d|w]", epoch milliseconds (number or digits) or ISO 8601 (UTC when no offset).
    :return: aware UTC datetime
    """

    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"Invalid time {value!r}: expected {TIME_FORMATS}")
    try:
        if isinstance(value, (int, float)):
            return datetime.datetime.fromtimestamp(value / 1000, tz=datetime.timezone.utc)
        text = value.strip()
        match = RELATIVE_TIME_REGEX.fullmatch(text)
        if match:
            if match.group(1) is None:
                return utc_now()
            return utc_now() - datetime.timedelta(seconds=int(match.group(1)) * UNIT_SECONDS[match.group(2)])
        if EPOCH_MILLISECONDS_REGEX.fullmatch(text):
            return datetime.datetime.fromtimestamp(int(text) / 1000, tz=datetime.timezone.utc)
        parsed = parse_iso(text)
    except (ValueError, OverflowError, OSError):
        parsed = None
    if parsed is None:
        raise ValueError(f"Invalid time {value!r}: expected {TIME_FORMATS}")
    return parsed


def parse_iso(text: str) -> datetime.datetime | None:
    """
    ISO 8601 / RFC 3339 to an aware UTC datetime. Fractions longer than microseconds (Go's nanoseconds) are cut.

    :param text:
    :return: None if it is not ISO 8601
    """

    text = re.sub(r"(\.\d{6})\d+", r"\1", text.strip())
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=datetime.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(datetime.timezone.utc)


def to_unix_seconds(value: str | int | float) -> int:
    """
    For the endpoints taking Unix seconds.

    :param value: see parse_time
    :return:
    """

    return int(parse_time(value).timestamp())


def to_unix_milliseconds(value: str | int | float) -> int:
    """
    For the endpoints taking epoch milliseconds.

    :param value: see parse_time
    :return:
    """

    return round(parse_time(value).timestamp() * 1000)


def to_query_time(value: str | int | float) -> str:
    """
    A query API's from and to: relative date math ("now-6h", also "now-1d/d") as it is, the other formats as epoch
    milliseconds.

    :param value: see parse_time
    :return:
    """

    if isinstance(value, str) and DATE_MATH_TIME_REGEX.fullmatch(value.strip()):
        return value.strip()
    return str(to_unix_milliseconds(value))


def check_time_range(time_from: str | int | float, time_to: str | int | float) -> tuple[datetime.datetime, datetime.datetime]:
    """
    Parse and check a time range.

    :param time_from:
    :param time_to:
    :return: (from, to)
    """

    start, end = parse_time(time_from), parse_time(time_to)
    if start >= end:
        raise ValueError(f"time_from {time_from!r} must be before time_to {time_to!r}")
    return start, end


def to_iso(value: Any) -> str | None:
    """
    ISO 8601 UTC string, e.g. "2026-01-01T00:00:00Z", milliseconds only when not zero.

    :param value: datetime, epoch milliseconds, or an ISO 8601 string. Other strings are returned unchanged.
    :return: None for None
    """

    if value is None:
        return None
    if isinstance(value, str):
        parsed = parse_iso(value)
        if parsed is None:
            return value
        value = parsed
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        value = datetime.datetime.fromtimestamp(value / 1000, tz=datetime.timezone.utc)
    if not isinstance(value, datetime.datetime):
        return str(value)
    value = value.astimezone(datetime.timezone.utc)
    return value.isoformat(timespec="milliseconds" if value.microsecond else "seconds").replace("+00:00", "Z")


def to_milliseconds(value: datetime.datetime) -> int:
    """
    Epoch milliseconds of an aware datetime.

    :param value:
    :return:
    """

    return round(value.timestamp() * 1000)


def from_milliseconds(value: int) -> datetime.datetime:
    """
    UTC datetime of epoch milliseconds.

    :param value:
    :return:
    """

    return datetime.datetime.fromtimestamp(value / 1000, tz=datetime.timezone.utc)


def iso_to_milliseconds(iso: Any) -> int | None:
    """
    Epoch milliseconds of an ISO 8601 time.

    :param iso:
    :return: None when it is empty or not ISO 8601
    """

    parsed = parse_iso(str(iso)) if iso else None
    return round(parsed.timestamp() * 1000) if parsed else None


def compute_anchor(anchor: str | int | None, lag_minutes: float, granularity_minutes: float, now: datetime.datetime) -> int:
    """
    The instant all baseline windows end at: the given anchor (ISO 8601 or epoch milliseconds), else
    floor(now - lag, granularity). The lag lets late data land before the baseline is taken.

    :param anchor:
    :param lag_minutes:
    :param granularity_minutes:
    :param now:
    :return: epoch milliseconds
    """

    if anchor not in (None, ""):
        return to_milliseconds(parse_time(anchor))
    granularity = max(int(granularity_minutes * 60000), 1)
    return (to_milliseconds(now) - int(lag_minutes * 60000)) // granularity * granularity


def utc_now_iso() -> str:
    """
    The current UTC time, ISO 8601, seconds (the real clock: manifest and lock times).

    :return:
    """

    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
