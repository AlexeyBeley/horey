"""
Testing horey.snapshot_contract.timeutil: time arguments, ISO 8601 and epoch milliseconds, the anchor. Offline.
"""

import datetime
from typing import Any

import pytest

from horey.snapshot_contract import timeutil
from horey.snapshot_contract.timeutil import (check_time_range, compute_anchor, from_milliseconds, iso_to_milliseconds, parse_time, to_iso,
                                              to_milliseconds, to_query_time, to_unix_milliseconds, to_unix_seconds)

# pylint: disable= missing-function-docstring

NOW = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
MIDNIGHT = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
MIDNIGHT_MS = 1767225600000


@pytest.fixture(autouse=True, name="now")
def fixture_now(monkeypatch: pytest.MonkeyPatch) -> datetime.datetime:
    monkeypatch.setattr(timeutil, "utc_now", lambda: NOW)
    return NOW


@pytest.mark.unit
@pytest.mark.parametrize("value, expected", [
    ("now", NOW), (" now-6h ", NOW - datetime.timedelta(hours=6)), ("now-30s", NOW - datetime.timedelta(seconds=30)),
    ("now-5m", NOW - datetime.timedelta(minutes=5)), ("now-2d", NOW - datetime.timedelta(days=2)),
    ("now-1w", NOW - datetime.timedelta(weeks=1)), (MIDNIGHT_MS, MIDNIGHT), (str(MIDNIGHT_MS), MIDNIGHT),
    (MIDNIGHT_MS + 500, MIDNIGHT + datetime.timedelta(milliseconds=500)), ("2026-01-01T00:00:00Z", MIDNIGHT),
    ("2026-01-01T02:00:00+02:00", MIDNIGHT), ("2026-01-01T00:00:00", MIDNIGHT), ("2026-01-01", MIDNIGHT),
    ("2026-01-01T00:00:00.123456789Z", MIDNIGHT + datetime.timedelta(microseconds=123456)),
], ids=["now", "hours", "seconds", "minutes", "days", "weeks", "epoch ms", "epoch ms string", "epoch ms fraction",
        "iso z", "iso offset", "iso naive is utc", "date", "go nanoseconds"])
def test_parse_time(value: Any, expected: datetime.datetime) -> None:
    parsed = parse_time(value)
    assert parsed == expected
    assert parsed.tzinfo is not None


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", "yesterday", "now-6", "now-6y", "now+1h", "now-1M", "2026-13-01T00:00:00Z", True, None,
                                   [], "١٢٣"])
def test_parse_time_invalid(value: Any) -> None:
    with pytest.raises(ValueError, match="Invalid time .*: expected \"now\", \"now-<n>\\[s\\|m\\|h\\|d\\|w\\]\""):
        parse_time(value)


@pytest.mark.unit
def test_conversions() -> None:
    assert to_unix_seconds("2026-01-01T00:00:00Z") == MIDNIGHT_MS // 1000
    assert to_unix_milliseconds("now-12h") == MIDNIGHT_MS
    assert to_unix_milliseconds(MIDNIGHT_MS) == MIDNIGHT_MS


@pytest.mark.unit
@pytest.mark.parametrize("value, expected", [
    ("now-6h", "now-6h"), (" now ", "now"), ("now-1d/d", "now-1d/d"), ("now-1M", "now-1M"), (MIDNIGHT_MS, str(MIDNIGHT_MS)),
    (str(MIDNIGHT_MS), str(MIDNIGHT_MS)), ("2026-01-01T00:00:00Z", str(MIDNIGHT_MS)),
], ids=["relative", "now", "grafana rounding", "grafana months", "epoch ms", "epoch ms string", "iso"])
def test_to_query_time(value: Any, expected: str) -> None:
    assert to_query_time(value) == expected


@pytest.mark.unit
def test_to_query_time_invalid() -> None:
    with pytest.raises(ValueError, match="Invalid time 'yesterday'"):
        to_query_time("yesterday")


@pytest.mark.unit
def test_check_time_range() -> None:
    assert check_time_range("now-12h", "now") == (MIDNIGHT, NOW)
    for time_from, time_to in [("now", "now-1h"), ("now", "now")]:
        with pytest.raises(ValueError, match=f"time_from '{time_from}' must be before time_to '{time_to}'"):
            check_time_range(time_from, time_to)


@pytest.mark.unit
@pytest.mark.parametrize("value, expected", [
    (NOW, "2026-01-01T12:00:00Z"), (MIDNIGHT_MS, "2026-01-01T00:00:00Z"), (MIDNIGHT_MS + 500, "2026-01-01T00:00:00.500Z"),
    ("2026-01-01T02:00:00+02:00", "2026-01-01T00:00:00Z"), ("2026-01-01T00:00:00.123456789Z", "2026-01-01T00:00:00.123Z"),
    ("not a time", "not a time"), (None, None),
], ids=["datetime", "epoch ms", "milliseconds", "offset", "nanoseconds", "other string", "none"])
def test_to_iso(value: Any, expected: str | None) -> None:
    assert to_iso(value) == expected


@pytest.mark.unit
def test_compute_anchor() -> None:
    now = datetime.datetime(2026, 12, 20, 3, 7, 41, tzinfo=datetime.timezone.utc)
    assert to_iso(compute_anchor(None, 60, 5, now)) == "2026-12-20T02:05:00Z"
    assert to_iso(compute_anchor("", 30, 15, now)) == "2026-12-20T02:30:00Z"
    assert to_iso(compute_anchor("2026-12-01T00:00:00Z", 60, 5, now)) == "2026-12-01T00:00:00Z"
    assert compute_anchor(1767225600000, 60, 5, now) == 1767225600000


@pytest.mark.unit
def test_milliseconds() -> None:
    assert to_milliseconds(MIDNIGHT) == MIDNIGHT_MS and from_milliseconds(MIDNIGHT_MS) == MIDNIGHT
    assert iso_to_milliseconds("2026-01-01T00:00:00Z") == MIDNIGHT_MS
    assert iso_to_milliseconds("") is None and iso_to_milliseconds(None) is None and iso_to_milliseconds("not a time") is None
