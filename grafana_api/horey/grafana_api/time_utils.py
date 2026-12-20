"""
Time arguments of the GrafanaAPI methods and the MCP tools: "now", "now-<n>[s|m|h|d|w]", epoch milliseconds or ISO 8601,
converted to what each Grafana endpoint expects. Times are returned as ISO 8601 UTC strings.

resolve_grafana_time resolves Grafana's own date math ("now-1d/d", "now-1M/M", "now/fy"...) against a fixed anchor
instead of now, as Grafana's dateMath does in the browser, so a time range can be replayed later.
"""

import dataclasses
import datetime
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

RELATIVE_TIME_REGEX = re.compile(r"^now(?:-(\d+)([smhdw]))?$")
# Grafana's own relative syntax, passed through to /api/ds/query as is: e.g. "now-1d/d", "now-1M".
GRAFANA_RELATIVE_TIME_REGEX = re.compile(r"^now(?:[+-]\d+[smhdwMy])*(?:/[smhdwMy])?$")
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
    For the endpoints taking Unix seconds, e.g. the alert state history.

    :param value: see parse_time
    :return:
    """

    return int(parse_time(value).timestamp())


def to_unix_milliseconds(value: str | int | float) -> int:
    """
    For the endpoints taking epoch milliseconds, e.g. /api/annotations.

    :param value: see parse_time
    :return:
    """

    return round(parse_time(value).timestamp() * 1000)


def to_query_time(value: str | int | float) -> str:
    """
    /api/ds/query from and to: Grafana's own relative strings ("now-6h", also "now-1d/d") as they are, the other formats
    as epoch milliseconds.

    :param value: see parse_time
    :return:
    """

    if isinstance(value, str) and GRAFANA_RELATIVE_TIME_REGEX.fullmatch(value.strip()):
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


# Grafana's date math (packages/grafana-data/src/datetime/datemath.ts): units, rounding with "/", fiscal "f" prefix.
DATE_MATH_UNITS = ("y", "M", "w", "d", "h", "m", "s", "Q")
DATE_MATH_NUMBER_REGEX = re.compile(r"\d+")
# Python weekday numbers of the dashboard weekStart values. Empty: Grafana's en-US default, sunday.
WEEK_START_DAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
DEFAULT_WEEK_START = "sunday"
ONE_MILLISECOND = datetime.timedelta(milliseconds=1)


@dataclasses.dataclass(frozen=True)
class CalendarSettings:
    """
    What calendar rounding depends on: the dashboard's timezone ("utc", "browser", "" or an IANA name), weekStart
    ("monday", "sunday", "saturday" or "") and fiscalYearStartMonth (0 - January).
    """

    time_zone: str = "utc"
    week_start: str = ""
    fiscal_year_start_month: int = 0

    @classmethod
    def from_dashboard(cls, dashboard: dict[str, Any]) -> "CalendarSettings":
        """
        The settings of a dashboard JSON model.

        :param dashboard:
        :return:
        """

        fiscal = dashboard.get("fiscalYearStartMonth")
        return cls(time_zone=str(dashboard.get("timezone") or ""), week_start=str(dashboard.get("weekStart") or ""),
                   fiscal_year_start_month=fiscal if isinstance(fiscal, int) and not isinstance(fiscal, bool) and 0 <= fiscal <= 11 else 0)


def grafana_time_zone(name: str | None) -> tuple[datetime.tzinfo, str | None]:
    """
    The tzinfo of a dashboard timezone. "browser" and "" (the default, which is the browser's) are handled as UTC, an
    unknown name too: the warning says so.

    :param name:
    :return: (tzinfo, warning or None)
    """

    text = (name or "").strip()
    if text.lower() in ("utc", "gmt"):
        return datetime.timezone.utc, None
    if text.lower() in ("", "browser"):
        return datetime.timezone.utc, f"the dashboard time zone {text or 'default'!r} (the browser's) is handled as UTC"
    try:
        return ZoneInfo(text), None
    except (ZoneInfoNotFoundError, ValueError):
        return datetime.timezone.utc, f"unknown time zone {text!r} is handled as UTC"


def _localize(naive: datetime.datetime, zone: datetime.tzinfo) -> datetime.datetime:
    """
    A naive wall time in the zone.

    :param naive:
    :param zone:
    :return:
    """

    return naive.replace(tzinfo=zone)


def _add_months(naive: datetime.datetime, months: int) -> datetime.datetime:
    """
    Calendar month arithmetic, the day clamped to the month's last day as moment does (Jan 31 + 1M = Feb 28).

    :param naive:
    :param months:
    :return:
    """

    month_index = naive.year * 12 + naive.month - 1 + months
    year, month = divmod(month_index, 12)
    next_month = datetime.date(year + (month + 1) // 12, (month + 1) % 12 + 1, 1)
    last_day = (next_month - datetime.timedelta(days=1)).day
    return naive.replace(year=year, month=month + 1, day=min(naive.day, last_day))


def date_math_add(value: datetime.datetime, amount: int, unit: str) -> datetime.datetime:
    """
    moment's add: s, m, h are absolute durations; d, w, M, Q, y calendar arithmetic in the value's time zone.

    :param value: aware datetime
    :param amount: negative subtracts
    :param unit: one of DATE_MATH_UNITS
    :return:
    """

    if unit in ("s", "m", "h"):
        seconds = {"s": 1, "m": 60, "h": 3600}[unit] * amount
        return (value.astimezone(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)).astimezone(value.tzinfo)
    zone = value.tzinfo or datetime.timezone.utc
    naive = value.replace(tzinfo=None)
    if unit in ("d", "w"):
        naive += datetime.timedelta(days=amount * (7 if unit == "w" else 1))
    else:
        naive = _add_months(naive, amount * {"M": 1, "Q": 3, "y": 12}[unit])
    return _localize(naive, zone)


def date_math_start_of(value: datetime.datetime, unit: str, week_start: str = "") -> datetime.datetime:
    """
    moment's startOf in the value's time zone. Weeks start on week_start (default sunday).

    :param value: aware datetime
    :param unit: one of DATE_MATH_UNITS
    :param week_start: monday, sunday, saturday...
    :return:
    """

    zone = value.tzinfo or datetime.timezone.utc
    naive = value.replace(tzinfo=None, microsecond=0)
    if unit == "s":
        return _localize(naive, zone)
    naive = naive.replace(second=0)
    if unit == "m":
        return _localize(naive, zone)
    naive = naive.replace(minute=0)
    if unit == "h":
        return _localize(naive, zone)
    naive = naive.replace(hour=0)
    if unit == "w":
        first_day = WEEK_START_DAYS.get((week_start or DEFAULT_WEEK_START).lower(), WEEK_START_DAYS[DEFAULT_WEEK_START])
        naive -= datetime.timedelta(days=(naive.weekday() - first_day) % 7)
    elif unit == "M":
        naive = naive.replace(day=1)
    elif unit == "Q":
        naive = naive.replace(month=(naive.month - 1) // 3 * 3 + 1, day=1)
    elif unit == "y":
        naive = naive.replace(month=1, day=1)
    return _localize(naive, zone)


def date_math_end_of(value: datetime.datetime, unit: str, week_start: str = "") -> datetime.datetime:
    """
    moment's endOf: the start of the next unit minus one millisecond.

    :param value:
    :param unit:
    :param week_start:
    :return:
    """

    return date_math_add(date_math_start_of(value, unit, week_start), 1, unit) - ONE_MILLISECOND


def _round_to_fiscal(value: datetime.datetime, unit: str, fiscal_year_start_month: int, round_up: bool) -> datetime.datetime:
    """
    Grafana's roundToFiscal: fiscal years (fy) and quarters (fQ) starting at fiscal_year_start_month.

    :param value:
    :param unit: "y" or "Q"
    :param fiscal_year_start_month: 0 - January
    :param round_up: end of the period instead of its start
    :return:
    """

    period = {"y": 12, "Q": 3}.get(unit)
    if period is None:
        raise ValueError(f"fiscal rounding supports only fy and fQ, not f{unit}")
    start = date_math_start_of(date_math_add(value, -((value.month - 1 - fiscal_year_start_month + period) % period), "M"), "M")
    return date_math_add(start, period, "M") - ONE_MILLISECOND if round_up else start


def apply_date_math(math_text: str, value: datetime.datetime, round_up: bool = False,
                    calendar: CalendarSettings | None = None) -> datetime.datetime:
    """
    Grafana's parseDateMath: a sequence of "+<n><unit>", "-<n><unit>" and "/<unit>" (rounding, a single unit, "f" for
    fiscal years and quarters).

    :param math_text: e.g. "-1d/d", whitespace ignored
    :param value: aware datetime in the dashboard's time zone
    :param round_up: rounding goes to the end of the unit (the "to" of a time range)
    :param calendar: week start and fiscal year start month
    :return:
    """

    calendar = calendar or CalendarSettings()
    text = re.sub(r"\s", "", math_text)
    index = 0
    while index < len(text):
        operation = text[index]
        index += 1
        if operation not in "/+-":
            raise ValueError(f"Invalid date math {math_text!r}: expected +, - or / at position {index}")
        number_match = DATE_MATH_NUMBER_REGEX.match(text, index)
        amount = int(number_match.group(0)) if number_match else 1
        index = number_match.end() if number_match else index
        if operation == "/" and amount != 1:
            raise ValueError(f"Invalid date math {math_text!r}: rounding takes a single unit, e.g. /d")
        unit, fiscal = text[index:index + 1], False
        index += 1
        if unit == "f":
            unit, fiscal = text[index:index + 1], True
            index += 1
        if unit not in DATE_MATH_UNITS:
            raise ValueError(f"Invalid date math {math_text!r}: unknown unit {unit!r}, expected one of {', '.join(DATE_MATH_UNITS)}")
        if operation == "/" and fiscal:
            value = _round_to_fiscal(value, unit, calendar.fiscal_year_start_month, round_up)
        elif operation == "/":
            value = date_math_end_of(value, unit, calendar.week_start) if round_up else date_math_start_of(value, unit, calendar.week_start)
        else:
            value = date_math_add(value, amount if operation == "+" else -amount, unit)
    return value


def resolve_grafana_time(value: str | int | float, anchor: datetime.datetime, round_up: bool = False,
                         calendar: CalendarSettings | None = None) -> tuple[int, list[str]]:
    """
    Resolve a Grafana time expression against an anchor instead of now, as Grafana's dateMath.parse does: "now" is the
    anchor, "now-6h", "now-7d", "now+1h", "now/d" (start of the day, or its end with round_up), "now-1d/d",
    "now-1M/M", "now/w" (calendar.week_start), "now/fy" and "now-1fQ/fQ" (calendar.fiscal_year_start_month), units
    s m h d w M Q y. Rounding uses calendar.time_zone (UTC, an IANA name; "browser" is handled as UTC and reported).
    Absolute times (epoch milliseconds, ISO 8601, "<ISO 8601>||<math>") do not depend on the anchor.

    :param value: the expression
    :param anchor: aware datetime "now" stands for
    :param round_up: True for the "to" of a range: "/d" goes to the end of the day
    :param calendar: the dashboard's time zone, week start, fiscal year start month
    :return: (epoch milliseconds, warnings)
    """

    calendar = calendar or CalendarSettings()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value), []
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid time expression {value!r}")
    text = re.sub(r"\s", "", value)
    zone, zone_warning = grafana_time_zone(calendar.time_zone)
    warnings = []
    if text.startswith("now"):
        base, math_text = anchor.astimezone(zone), text[3:]
    else:
        parse_text, _, math_text = text.partition("||")
        if EPOCH_MILLISECONDS_REGEX.fullmatch(parse_text):
            parsed = datetime.datetime.fromtimestamp(int(parse_text) / 1000, tz=datetime.timezone.utc)
        else:
            parsed = parse_iso(parse_text) if re.match(r"^\d{4}-\d{2}-\d{2}", parse_text) else None
        if parsed is None:
            raise ValueError(f"Invalid time expression {value!r}: expected now[+-<n><unit>][/<unit>], epoch milliseconds or ISO 8601")
        base = parsed.astimezone(zone)
    if zone_warning and "/" in math_text:
        warnings.append(zone_warning)
    if "/w" in math_text and not calendar.week_start:
        warnings.append(f"the dashboard has no week start: weeks start on {DEFAULT_WEEK_START}, Grafana's en-US default")
    resolved = apply_date_math(math_text, base, round_up=round_up, calendar=calendar)
    return round(resolved.timestamp() * 1000), warnings


def resolve_grafana_time_range(time_from: str | int | float, time_to: str | int | float, anchor: datetime.datetime,
                               calendar: CalendarSettings | None = None) -> tuple[int, int, list[str]]:
    """
    A time range as the time picker resolves it: from rounded down, to rounded up, both against the anchor.

    :param time_from:
    :param time_to:
    :param anchor:
    :param calendar:
    :return: (from epoch ms, to epoch ms, warnings)
    """

    start, start_warnings = resolve_grafana_time(time_from, anchor, round_up=False, calendar=calendar)
    end, end_warnings = resolve_grafana_time(time_to, anchor, round_up=True, calendar=calendar)
    if start >= end:
        raise ValueError(f"The time range {time_from!r} to {time_to!r} is empty or reversed")
    return start, end, list(dict.fromkeys(start_warnings + end_warnings))
