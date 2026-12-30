"""
Times of the horey.okta_api MCP tools and the Okta System Log.

utc_now and parse_time are copied from horey.slack_api.time_utils (no cross-package dependency).
"""

import datetime
import re

RELATIVE_TIME_UNITS = {"s": 1, "m": 60, "h": 60 * 60, "d": 24 * 60 * 60, "w": 7 * 24 * 60 * 60}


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


def to_okta_time(value: datetime.datetime) -> str:
    """
    A time in the format of the System Log since and until parameters.

    :param value: naive datetimes are UTC.
    :return: e.g. "2026-01-31T10:00:00.000Z"
    """

    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    value = value.astimezone(datetime.timezone.utc)
    return f"{value.strftime('%Y-%m-%dT%H:%M:%S')}.{value.microsecond // 1000:03d}Z"
