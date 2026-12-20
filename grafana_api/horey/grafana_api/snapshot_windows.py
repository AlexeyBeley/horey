"""
The time windows and query parameters of a snapshot, computed as Grafana computes them in the browser, but against a
fixed anchor instead of now so a later snapshot can replay them: the anchor, each dashboard's default time range,
the panels' relative time and time shift, the maximum window length, maxDataPoints and intervalMs.
"""

import datetime
import re
from typing import Any, Callable

from horey.grafana_api.time_utils import (CalendarSettings, apply_date_math, grafana_time_zone, parse_time,
                                          resolve_grafana_time_range)

DEFAULT_TIME_FROM = "now-6h"
DEFAULT_TIME_TO = "now"
# rangeUtil.describeTextRange: "1h" -> now-1h to now, "+1h" -> now to now+1h; valid when it starts like now-<n><unit>,
# or is one of the time picker's "so far" ranges.
TIME_OVERRIDE_REGEX = re.compile(r"^now([-+])(\d+)(\w)")
SO_FAR_RANGES = ("now/d", "now/w", "now/M", "now/Q", "now/y", "now/fQ", "now/fy")
# rangeUtil.describeInterval: the count is parsed as an integer, the unit regex is not anchored (">10s" is 10s).
INTERVAL_REGEX = re.compile(r"(-?\d+(?:\.\d+)?)(ms|[Mwdhmsy])")
INTERVAL_SECONDS = {"y": 31536000, "M": 2592000, "w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1, "ms": 0.001}
# rangeUtil.roundInterval: (upper bound, interval) in milliseconds.
ROUND_INTERVALS = ((10, 1), (15, 10), (35, 20), (75, 50), (150, 100), (350, 200), (750, 500), (1500, 1000), (3500, 2000),
                   (7500, 5000), (12500, 10000), (17500, 15000), (25000, 20000), (45000, 30000), (90000, 60000),
                   (210000, 120000), (450000, 300000), (750000, 600000), (1050000, 900000), (1500000, 1200000),
                   (2700000, 1800000), (5400000, 3600000), (9000000, 7200000), (16200000, 10800000), (32400000, 21600000),
                   (86400000, 43200000), (604800000, 86400000), (1814400000, 604800000), (3628800000, 2592000000))
ROUND_INTERVAL_MAX = 31536000000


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


def _cut(window: dict[str, Any], max_window_ms: int | None) -> dict[str, Any]:
    """
    Cut a window longer than max_window_ms to its last max_window_ms, recording the original start.

    :param window: {"from", "to", ...}, changed in place
    :param max_window_ms:
    :return: window
    """

    if max_window_ms and window["to"] - window["from"] > max_window_ms:
        window["cut_from"] = window["from"]
        window["from"] = window["to"] - max_window_ms
    return window


def dashboard_window(dashboard: dict[str, Any], anchor_ms: int, fixed: tuple[Any, Any] | None = None,
                     max_window_ms: int | None = None) -> dict[str, Any]:
    """
    A dashboard's window: its default time range (time.from / time.to, default now-6h to now), or the fixed range
    of all dashboards, resolved against the anchor in the dashboard's time zone; longer than max_window_ms - cut.

    :param dashboard: JSON model
    :param anchor_ms:
    :param fixed: (from, to) for every dashboard, None - the dashboard's own range
    :param max_window_ms:
    :return: {"from", "to" (epoch ms), "raw_from", "raw_to", "source": "dashboard" or "fixed", "time_zone",
        "cut_from" (when cut), "warnings" (when any)}
    """

    calendar = CalendarSettings.from_dashboard(dashboard)
    time_range = dashboard.get("time") if isinstance(dashboard.get("time"), dict) else {}
    raw_from, raw_to = fixed if fixed else (time_range.get("from") or DEFAULT_TIME_FROM, time_range.get("to") or DEFAULT_TIME_TO)
    anchor = from_milliseconds(anchor_ms)
    try:
        start, end, warnings = resolve_grafana_time_range(raw_from, raw_to, anchor, calendar)
    except ValueError as error_inst:
        warnings = [f"the time range {raw_from!r} to {raw_to!r} could not be resolved ({error_inst}): "
                    f"{DEFAULT_TIME_FROM} to {DEFAULT_TIME_TO} is used"]
        raw_from, raw_to = DEFAULT_TIME_FROM, DEFAULT_TIME_TO
        start, end, _ = resolve_grafana_time_range(raw_from, raw_to, anchor, calendar)
    window: dict[str, Any] = {"from": start, "to": end, "raw_from": raw_from, "raw_to": raw_to,
                              "source": "fixed" if fixed else "dashboard", "time_zone": calendar.time_zone or "browser"}
    if warnings:
        window["warnings"] = warnings
    return _cut(window, max_window_ms)


def describe_text_range(text: str) -> tuple[str, str] | None:
    """
    rangeUtil.describeTextRange: a panel's relative time ("1h", "now-1d/d", "+2h") as a range.

    :param text:
    :return: (from, to), None when invalid
    """

    expression = text.strip()
    is_last = not expression.startswith("+")
    if "now" not in expression:
        expression = ("now-" if is_last else "now") + expression
    if not TIME_OVERRIDE_REGEX.match(expression) and expression not in SO_FAR_RANGES:
        return None
    return (expression, "now") if is_last else ("now", expression)


def panel_window(panel: dict[str, Any], window: dict[str, Any], anchor_ms: int, calendar: CalendarSettings,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 interpolate: Callable[[str], str], max_window_ms: int | None = None) -> dict[str, Any]:
    """
    A panel's window: the dashboard window with the panel's relative time (timeFrom, only when the dashboard range is
    relative) and time shift (timeShift) applied as Grafana's applyPanelTimeOverrides does; longer than
    max_window_ms - cut.

    :param panel:
    :param window: dashboard_window
    :param anchor_ms:
    :param calendar: the dashboard's
    :param interpolate: replaces the variables of timeFrom / timeShift
    :param max_window_ms:
    :return: {"from", "to", "time_from", "time_shift", "hide_time_override", "cut_from", "warnings"} (the optional keys
        only when set)
    """

    ret: dict[str, Any] = {"from": window.get("cut_from", window["from"]), "to": window["to"]}
    warnings: list[str] = []
    time_from, time_shift = panel.get("timeFrom"), panel.get("timeShift")
    if time_from:
        text = interpolate(str(time_from))
        described = describe_text_range(text)
        if described is None:
            warnings.append(f"invalid relative time {text!r}: the dashboard window is used, as Grafana does")
        elif isinstance(window.get("raw_from"), str) and window["raw_from"].strip().startswith("now"):
            try:
                ret["from"], ret["to"], resolve_warnings = resolve_grafana_time_range(described[0], described[1], from_milliseconds(anchor_ms), calendar)
                warnings += resolve_warnings
                ret["time_from"] = text
            except ValueError as error_inst:
                warnings.append(f"invalid relative time {text!r} ({error_inst}): the dashboard window is used")
        else:
            warnings.append(f"relative time {text!r} not applied: the dashboard time range is absolute, as in Grafana")
    if time_shift:
        text = interpolate(str(time_shift))
        if describe_text_range(text) is None:
            warnings.append(f"invalid time shift {text!r}: not applied, as in Grafana")
        else:
            zone, _ = grafana_time_zone(calendar.time_zone)
            try:
                shifted_from = to_milliseconds(apply_date_math(f"-{text}", from_milliseconds(ret["from"]).astimezone(zone), False, calendar))
                shifted_to = to_milliseconds(apply_date_math(f"-{text}", from_milliseconds(ret["to"]).astimezone(zone), True, calendar))
                ret.update({"from": shifted_from, "to": shifted_to, "time_shift": text})
            except ValueError as error_inst:
                warnings.append(f"invalid time shift {text!r} ({error_inst}): not applied")
    if panel.get("hideTimeOverride"):
        ret["hide_time_override"] = True
    if warnings:
        ret["warnings"] = warnings
    return _cut(ret, max_window_ms)


def round_interval(interval_ms: float) -> int:
    """
    rangeUtil.roundInterval: a raw interval to Grafana's nice intervals.

    :param interval_ms:
    :return:
    """

    for bound, interval in ROUND_INTERVALS:
        if interval_ms < bound:
            return interval
    return ROUND_INTERVAL_MAX


def interval_to_ms(text: Any) -> int | None:
    """
    rangeUtil.intervalToMs: "10s", ">1m" (the ">" is ignored), "500ms", "30" (seconds).

    :param text:
    :return: None when it is not an interval
    """

    value = str(text).strip() if text not in (None, "") else ""
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        number = 0.0
    if number:
        return int(number) * 1000
    match = INTERVAL_REGEX.search(value)
    if match is None:
        return None
    return round(int(float(match.group(1))) * INTERVAL_SECONDS[match.group(2)] * 1000)


def seconds_to_hms(seconds: float) -> str:
    """
    rangeUtil.secondsToHms: the largest whole unit, e.g. 60 -> "1m", 0.5 -> "500ms".

    :param seconds:
    :return:
    """

    for unit_seconds, unit in ((31536000, "y"), (86400, "d"), (3600, "h"), (60, "m"), (1, "s")):
        if seconds >= unit_seconds:
            return f"{int(seconds // unit_seconds)}{unit}"
    milliseconds = int(seconds * 1000)
    return f"{milliseconds}ms" if milliseconds else "less than a millisecond"


def calculate_interval(from_ms: int, to_ms: int, max_data_points: int, low_limit: Any = None) -> tuple[int, str]:
    """
    rangeUtil.calculateInterval: the window divided by maxDataPoints, rounded to a nice interval, at least the low
    limit (the panel's min interval, else the data source's timeInterval).

    :param from_ms:
    :param to_ms:
    :param max_data_points:
    :param low_limit: e.g. "10s", ">1m"
    :return: (intervalMs, interval text)
    """

    interval_ms = round_interval((to_ms - from_ms) / max(max_data_points, 1))
    low_limit_ms = interval_to_ms(low_limit) or 1
    interval_ms = max(interval_ms, low_limit_ms)
    return interval_ms, seconds_to_hms(interval_ms / 1000)


def query_parameters(panel: dict[str, Any], window: dict[str, Any], default_max_data_points: int,
                     datasource_interval: Any, interpolate: Callable[[str], str]) -> dict[str, Any]:
    """
    maxDataPoints (the panel's, else the default) and intervalMs as Grafana computes them for a panel's window.

    :param panel:
    :param window: panel_window
    :param default_max_data_points:
    :param datasource_interval: the panel data source's jsonData.timeInterval
    :param interpolate: replaces the variables of the panel's min interval
    :return: {"max_data_points", "interval_ms", "interval", "min_interval"}
    """

    max_data_points = panel.get("maxDataPoints")
    if not isinstance(max_data_points, int) or isinstance(max_data_points, bool) or max_data_points <= 0:
        max_data_points = default_max_data_points
    min_interval = interpolate(str(panel["interval"])) if panel.get("interval") else datasource_interval or None
    interval_ms, interval = calculate_interval(window["from"], window["to"], max_data_points, min_interval)
    return {"max_data_points": max_data_points, "interval_ms": interval_ms, "interval": interval, "min_interval": min_interval}
