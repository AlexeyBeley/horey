"""
Times of the horey.slack_api MCP tools and Slack message timestamps.

A Slack ts is "<epoch seconds>.<microseconds>", e.g. "1767225600.000100". It is unique per channel: it identifies
a message, and conversations.history takes ts strings as its oldest and latest bounds.
"""

import datetime
import re

RELATIVE_TIME_UNITS = {"s": 1, "m": 60, "h": 60 * 60, "d": 24 * 60 * 60, "w": 7 * 24 * 60 * 60}
TS_REGEX = re.compile(r"^\d{10}\.\d{6}$")
EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


def utc_now() -> datetime.datetime:
    """
    The current time, UTC.

    :return:
    """

    return datetime.datetime.now(datetime.timezone.utc)


def parse_time(value: str, now: datetime.datetime | None = None) -> datetime.datetime:
    """
    A point in time from a relative duration before now ("30s", "15m", "2h", "7d", "1w"), "now",
    or an ISO 8601 time ("2026-01-31T10:00:00Z", "2026-01-31"). Times without a time zone are UTC.

    :param value:
    :param now: Default: the current time.
    :return: aware UTC datetime.
    """

    now = now or utc_now()
    value = value.strip()
    if value.lower() in ("", "now"):
        return now

    match = re.fullmatch(r"(\d+)\s*([smhdw])", value.lower())
    if match:
        return now - datetime.timedelta(seconds=int(match.group(1)) * RELATIVE_TIME_UNITS[match.group(2)])

    try:
        ret = datetime.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value)
    except ValueError as error_inst:
        raise ValueError(f"Time expected as a duration (15m, 2h, 7d) or ISO 8601, received: {value!r}") from error_inst
    if ret.tzinfo is None:
        ret = ret.replace(tzinfo=datetime.timezone.utc)
    return ret.astimezone(datetime.timezone.utc)


def datetime_to_ts(value: datetime.datetime) -> str:
    """
    A time as a Slack ts, e.g. for the oldest and latest parameters of conversations.history.

    :param value: naive datetimes are UTC.
    :return: e.g. "1767225600.000100"
    """

    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return f"{value.timestamp():.6f}"


def ts_to_datetime(ts: str) -> datetime.datetime:
    """
    A Slack ts as an aware UTC datetime. Exact: the microseconds are not converted through a float.

    :param ts: e.g. "1767225600.000100"
    :return:
    """

    seconds, _, fraction = str(ts).strip().partition(".")
    if not seconds.isdigit() or (fraction and not fraction.isdigit()):
        raise ValueError(f"Slack ts expected, e.g. 1767225600.000100, received: {ts!r}")
    return EPOCH + datetime.timedelta(seconds=int(seconds), microseconds=int((fraction + "000000")[:6]))


def ts_to_iso(ts: str) -> str:
    """
    A Slack ts as an ISO 8601 UTC string.

    :param ts: e.g. "1767225600.000100"
    :return: e.g. "2026-01-01T00:00:00.000100+00:00"
    """

    return ts_to_datetime(ts).isoformat()


def check_ts(value: str, name: str = "ts") -> str:
    """
    Validate a message ts argument.

    :param value:
    :param name: the argument name, for the error message.
    :return: value, raises ValueError
    """

    if not isinstance(value, str) or not TS_REGEX.fullmatch(value):
        raise ValueError(f"{name} must be a Slack message ts like 1767225600.000100 (10 digits, a dot, 6 digits), "
                         f"got {value!r}")
    return value
