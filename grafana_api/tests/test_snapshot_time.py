"""
Testing the snapshot time handling: Grafana's date math resolved against an anchor (rounding, time zones, week start,
fiscal years), the anchor, dashboard and panel windows (relative time, time shift, maximum length) and Grafana's
interval calculation. Offline.
"""

import datetime
from typing import Any

import pytest

from horey.grafana_api.snapshot_windows import (calculate_interval, compute_anchor, dashboard_window, describe_text_range, interval_to_ms,
                                                panel_window, query_parameters, round_interval, seconds_to_hms)
from horey.grafana_api.time_utils import CalendarSettings, resolve_grafana_time, resolve_grafana_time_range

# pylint: disable= missing-function-docstring

UTC = datetime.timezone.utc
# Sunday 2026-12-20 02:00 UTC.
ANCHOR = datetime.datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
ANCHOR_MS = round(ANCHOR.timestamp() * 1000)
HOUR, DAY = 3600000, 86400000


def iso(milliseconds: int) -> str:
    value = datetime.datetime.fromtimestamp(milliseconds / 1000, tz=UTC)
    return value.isoformat(timespec="milliseconds" if value.microsecond else "seconds").replace("+00:00", "Z")


@pytest.mark.unit
@pytest.mark.parametrize("expression, round_up, calendar, expected", [
    ("now", False, None, "2026-12-20T02:00:00Z"),
    ("now-6h", False, None, "2026-12-19T20:00:00Z"),
    ("now-7d", False, None, "2026-12-13T02:00:00Z"),
    ("now+1h", False, None, "2026-12-20T03:00:00Z"),
    ("now/d", False, None, "2026-12-20T00:00:00Z"),
    ("now/d", True, None, "2026-12-20T23:59:59.999000Z"),
    ("now-1d/d", False, None, "2026-12-19T00:00:00Z"),
    ("now-1d/d", True, None, "2026-12-19T23:59:59.999000Z"),
    ("now-1M/M", False, None, "2026-11-01T00:00:00Z"),
    ("now-1M/M", True, None, "2026-11-30T23:59:59.999000Z"),
    ("now-1y/y", False, None, "2025-01-01T00:00:00Z"),
    ("now/Q", False, None, "2026-10-01T00:00:00Z"),
    ("now-30s", False, None, "2026-12-20T01:59:30Z"),
    ("now-90m", False, None, "2026-12-20T00:30:00Z"),
    ("now - 1h", False, None, "2026-12-20T01:00:00Z"),
    ("now/w", False, CalendarSettings(week_start="monday"), "2026-12-14T00:00:00Z"),
    ("now/w", False, CalendarSettings(week_start="saturday"), "2026-12-19T00:00:00Z"),
    ("now/w", False, CalendarSettings(week_start="sunday"), "2026-12-20T00:00:00Z"),
    ("now/w", True, CalendarSettings(week_start="monday"), "2026-12-20T23:59:59.999000Z"),
    ("now/fy", False, CalendarSettings(fiscal_year_start_month=3), "2026-04-01T00:00:00Z"),
    ("now/fy", True, CalendarSettings(fiscal_year_start_month=3), "2027-03-31T23:59:59.999000Z"),
    ("now-1fy/fy", False, CalendarSettings(fiscal_year_start_month=9), "2025-10-01T00:00:00Z"),
    ("now/fQ", False, CalendarSettings(fiscal_year_start_month=1), "2026-11-01T00:00:00Z"),
    ("now/fQ", True, CalendarSettings(fiscal_year_start_month=1), "2027-01-31T23:59:59.999000Z"),
    ("now/d", False, CalendarSettings(time_zone="America/New_York"), "2026-12-19T05:00:00Z"),
    ("now/d", False, CalendarSettings(time_zone="Asia/Tokyo"), "2026-12-19T15:00:00Z"),
    ("now/d", False, CalendarSettings(time_zone="browser"), "2026-12-20T00:00:00Z"),
    ("2026-01-01T00:00:00Z", False, None, "2026-01-01T00:00:00Z"),
    ("1767225600000", False, None, "2026-01-01T00:00:00Z"),
])
def test_resolve_grafana_time(expression: str, round_up: bool, calendar: CalendarSettings | None, expected: str) -> None:
    milliseconds, _ = resolve_grafana_time(expression, ANCHOR, round_up=round_up, calendar=calendar)
    assert iso(milliseconds) == expected.replace(".999000Z", ".999Z")


@pytest.mark.unit
def test_month_arithmetic_clamps_the_day() -> None:
    anchor = datetime.datetime(2026, 3, 31, 12, 0, tzinfo=UTC)
    assert iso(resolve_grafana_time("now-1M", anchor)[0]) == "2026-02-28T12:00:00Z"
    assert iso(resolve_grafana_time("now+1y", datetime.datetime(2028, 2, 29, tzinfo=UTC))[0]) == "2029-02-28T00:00:00Z"


@pytest.mark.unit
def test_time_zone_day_arithmetic_keeps_the_wall_time_across_dst() -> None:
    # 2026-03-08 is the DST start in New York: a calendar day is 23 hours there.
    anchor = datetime.datetime(2026, 3, 9, 12, 0, tzinfo=UTC)
    milliseconds, _ = resolve_grafana_time("now-1d/d", anchor, calendar=CalendarSettings(time_zone="America/New_York"))
    assert iso(milliseconds) == "2026-03-08T05:00:00Z"


@pytest.mark.unit
@pytest.mark.parametrize("calendar, expression, warning", [
    (CalendarSettings(time_zone="browser"), "now/d", "the dashboard time zone 'browser' (the browser's) is handled as UTC"),
    (CalendarSettings(time_zone=""), "now/d", "the dashboard time zone 'default' (the browser's) is handled as UTC"),
    (CalendarSettings(time_zone="Mars/Horey"), "now/d", "unknown time zone 'Mars/Horey' is handled as UTC"),
    (CalendarSettings(), "now/w", "the dashboard has no week start: weeks start on sunday, Grafana's en-US default"),
])
def test_resolve_grafana_time_warnings(calendar: CalendarSettings, expression: str, warning: str) -> None:
    assert resolve_grafana_time(expression, ANCHOR, calendar=calendar)[1] == [warning]
    assert not resolve_grafana_time("now-6h", ANCHOR, calendar=calendar)[1], "no rounding: the time zone does not matter"


@pytest.mark.unit
@pytest.mark.parametrize("expression", ["", "yesterday", "now-2d/2d", "now-1x", "now/fd", "now*2", "2026-13-45"])
def test_resolve_grafana_time_invalid(expression: str) -> None:
    with pytest.raises(ValueError):
        resolve_grafana_time(expression, ANCHOR)


@pytest.mark.unit
def test_resolve_grafana_time_range() -> None:
    assert resolve_grafana_time_range("now/d", "now/d", ANCHOR) == (ANCHOR_MS - 2 * HOUR, ANCHOR_MS - 2 * HOUR + DAY - 1, [])
    with pytest.raises(ValueError, match="empty or reversed"):
        resolve_grafana_time_range("now", "now-1h", ANCHOR)


@pytest.mark.unit
def test_compute_anchor() -> None:
    now = datetime.datetime(2026, 12, 20, 3, 7, 41, tzinfo=UTC)
    assert iso(compute_anchor(None, 60, 5, now)) == "2026-12-20T02:05:00Z"
    assert iso(compute_anchor("", 30, 15, now)) == "2026-12-20T02:30:00Z"
    assert iso(compute_anchor("2026-12-01T00:00:00Z", 60, 5, now)) == "2026-12-01T00:00:00Z"
    assert compute_anchor(1767225600000, 60, 5, now) == 1767225600000


@pytest.mark.unit
def test_dashboard_window() -> None:
    dashboard = {"time": {"from": "now-6h", "to": "now"}, "timezone": "utc"}
    assert dashboard_window(dashboard, ANCHOR_MS) == {"from": ANCHOR_MS - 6 * HOUR, "to": ANCHOR_MS, "raw_from": "now-6h", "raw_to": "now",
                                                      "source": "dashboard", "time_zone": "utc"}
    assert dashboard_window({}, ANCHOR_MS)["from"] == ANCHOR_MS - 6 * HOUR, "no time range: Grafana's default"
    fixed = dashboard_window(dashboard, ANCHOR_MS, fixed=("now-1h", "now"))
    assert (fixed["from"], fixed["source"]) == (ANCHOR_MS - HOUR, "fixed")
    cut = dashboard_window({"time": {"from": "now-30d", "to": "now"}}, ANCHOR_MS, max_window_ms=7 * DAY)
    assert (cut["from"], cut["cut_from"], cut["to"]) == (ANCHOR_MS - 7 * DAY, ANCHOR_MS - 30 * DAY, ANCHOR_MS)
    invalid = dashboard_window({"time": {"from": "now-bad", "to": "now"}}, ANCHOR_MS)
    assert invalid["from"] == ANCHOR_MS - 6 * HOUR and "could not be resolved" in invalid["warnings"][0]


@pytest.mark.unit
@pytest.mark.parametrize("text, expected", [("1h", ("now-1h", "now")), ("+2h", ("now", "now+2h")), ("now-1d/d", ("now-1d/d", "now")),
                                            ("now/d", ("now/d", "now")), ("horey", None), ("now/x", None)])
def test_describe_text_range(text: str, expected: Any) -> None:
    assert describe_text_range(text) == expected


@pytest.mark.unit
def test_panel_window_overrides() -> None:
    window = dashboard_window({"time": {"from": "now-6h", "to": "now"}}, ANCHOR_MS)
    calendar = CalendarSettings()

    def same(text: str) -> str:
        return text

    assert panel_window({}, window, ANCHOR_MS, calendar, same) == {"from": ANCHOR_MS - 6 * HOUR, "to": ANCHOR_MS}
    assert panel_window({"timeFrom": "1h"}, window, ANCHOR_MS, calendar, same) == {"from": ANCHOR_MS - HOUR, "to": ANCHOR_MS, "time_from": "1h"}
    assert panel_window({"timeShift": "1d"}, window, ANCHOR_MS, calendar, same) == {
        "from": ANCHOR_MS - 6 * HOUR - DAY, "to": ANCHOR_MS - DAY, "time_shift": "1d"}
    both = panel_window({"timeFrom": "2h", "timeShift": "1h", "hideTimeOverride": True}, window, ANCHOR_MS, calendar, same)
    assert both == {"from": ANCHOR_MS - 3 * HOUR, "to": ANCHOR_MS - HOUR, "time_from": "2h", "time_shift": "1h", "hide_time_override": True}
    rounded = panel_window({"timeShift": "1d/d"}, window, ANCHOR_MS, calendar, same)
    assert (iso(rounded["from"]), iso(rounded["to"])) == ("2026-12-18T00:00:00Z", "2026-12-19T23:59:59.999Z")
    variable = panel_window({"timeFrom": "$range"}, window, ANCHOR_MS, calendar, lambda text: text.replace("$range", "30m"))
    assert variable["from"] == ANCHOR_MS - 30 * 60000
    invalid = panel_window({"timeFrom": "horey"}, window, ANCHOR_MS, calendar, same)
    assert invalid["from"] == ANCHOR_MS - 6 * HOUR and "invalid relative time" in invalid["warnings"][0]
    absolute = dashboard_window({"time": {"from": "2026-12-01T00:00:00Z", "to": "2026-12-02T00:00:00Z"}}, ANCHOR_MS)
    not_applied = panel_window({"timeFrom": "1h"}, absolute, ANCHOR_MS, calendar, same)
    assert not_applied["from"] == absolute["from"] and "absolute" in not_applied["warnings"][0]
    cut = panel_window({"timeFrom": "30d"}, window, ANCHOR_MS, calendar, same, max_window_ms=7 * DAY)
    assert (cut["from"], cut["cut_from"]) == (ANCHOR_MS - 7 * DAY, ANCHOR_MS - 30 * DAY)


@pytest.mark.unit
@pytest.mark.parametrize("raw, expected", [(5, 1), (12, 10), (30, 20), (3400, 2000), (3600, 5000), (21600, 20000), (36000, 30000),
                                           (86400, 60000), (604800, 600000), (2592000, 1800000), (99999999999, 31536000000)])
def test_round_interval(raw: int, expected: int) -> None:
    assert round_interval(raw) == expected


@pytest.mark.unit
@pytest.mark.parametrize("text, expected", [("10s", 10000), (">1m", 60000), ("500ms", 500), ("30", 30000), ("1.5h", 3600000), ("2d", 172800000),
                                            ("", None), (None, None), ("horey", None)])
def test_interval_to_ms(text: Any, expected: Any) -> None:
    assert interval_to_ms(text) == expected


@pytest.mark.unit
def test_calculate_interval_and_query_parameters() -> None:
    assert calculate_interval(0, 6 * HOUR, 1000) == (20000, "20s")
    assert calculate_interval(0, 6 * HOUR, 1000, "1m") == (60000, "1m")
    assert calculate_interval(0, HOUR, 1000, ">10s") == (10000, "10s")
    assert calculate_interval(0, 7 * DAY, 1000) == (600000, "10m")
    assert seconds_to_hms(0.5) == "500ms" and seconds_to_hms(86400 * 3) == "3d"
    window = {"from": 0, "to": 6 * HOUR}
    assert query_parameters({}, window, 1000, "10s", lambda text: text) == {"max_data_points": 1000, "interval_ms": 20000, "interval": "20s",
                                                                           "min_interval": "10s"}
    assert query_parameters({"maxDataPoints": 100, "interval": "$step"}, window, 1000, "10s", lambda text: text.replace("$step", "5m")) == {
        "max_data_points": 100, "interval_ms": 300000, "interval": "5m", "min_interval": "5m"}
