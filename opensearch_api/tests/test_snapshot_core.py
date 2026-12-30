"""
The core of the OpenSearch REST snapshot provider: options and the profile (validation, round trips, no deployment
default), the windows (days at UTC midnights, closed days, live window), the version rules (version ids, readable
index majors), the identity, the error classifier and the run's client (read-only, own timeout and deadline, no
retries of its own), built against the fake cluster. Offline.
"""

import pytest
import requests

from horey.opensearch_api.opensearch_api import OpensearchAPIError, OpensearchDeadlineError, OpensearchReadOnlyError
from horey.opensearch_api.snapshot_options import DEFAULT_THRESHOLDS, OpenSearchSnapshotOptions, SnapshotProfile
from horey.opensearch_api.snapshot_provider import OPENSEARCH_DESCRIPTOR, OpenSearchSnapshotProvider
from horey.opensearch_api.snapshot_rules import index_created_version, parse_opensearch_version, readable_by
from horey.opensearch_api.snapshot_windows import DAY_MS, day_windows, live_window
from horey.opensearch_api.testing.opensearch_fake import FakeOpenSearch, make_api
from horey.snapshot_contract.testing import FakeClock

# pylint: disable= missing-function-docstring

PROFILE = {"index_patterns": ["index_horey-*"], "timestamp_field": "timestamp_horey", "fingerprint_fields": ["field_horey"],
           "job_id_field": "job_id_horey", "known_oddities": ["index_horey-odd*"], "live_check": {"window_minutes": 10},
           "thresholds": {"late_data_tolerance": 0.05}}
ANCHOR_MS = 1797732300000  # 2026-12-20T02:05:00Z


@pytest.mark.unit
def test_default_options_hold_no_deployment_data() -> None:
    options = OpenSearchSnapshotOptions()
    options.validate()
    assert (options.concurrency, options.request_timeout_seconds, options.max_runtime_seconds, options.data_window_days) == (2, 30, 50, 7)
    assert not options.profile and not options.data_patterns and options.target_version is None
    assert OpenSearchSnapshotOptions.from_dict(OpenSearchSnapshotOptions(profile=PROFILE).to_dict()) == OpenSearchSnapshotOptions(profile=PROFILE)


@pytest.mark.unit
@pytest.mark.parametrize("values, message", [
    ({"data_window_days": 0}, "data_window_days must be a positive integer"),
    ({"data_window_days": 40}, "data_window_days must be at most 31"),
    ({"index_include": "index_horey-*"}, "index_include and index_exclude must be lists"),
    ({"kind": "rollback"}, "kind must be one of"),
    ({"target_version": "next"}, "target_version must be a version"),
    ({"include_data": "yes"}, "include_data must be true or false"),
    ({"profile": {"index_pattern": ["index_horey-*"]}}, "Unknown profile keys: index_pattern"),
    ({"profile": {"fingerprint_fields": ["field_horey"]}}, "need timestamp_field"),
    ({"profile": {"live_check": {"window_minutes": 2, "lag_minutes": 2}}}, "lag_minutes < window_minutes"),
    ({"profile": {"thresholds": {"latency_ratio": -1}}}, "non-negative numbers"),
    ({"profile": {"thresholds": {"speed": 1}}}, "Unknown profile live_check / thresholds keys: speed"),
])
def test_invalid_options(values: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        OpenSearchSnapshotOptions(**values).validate()


@pytest.mark.unit
def test_profile_values() -> None:
    profile = SnapshotProfile.from_dict(PROFILE)
    assert profile.live_window_minutes == (10, 2) and profile.threshold("late_data_tolerance") == 0.05
    assert profile.threshold("latency_ratio") == DEFAULT_THRESHOLDS["latency_ratio"]
    options = OpenSearchSnapshotOptions(profile=PROFILE, index_include=["index_horey-2026.*"])
    assert options.data_patterns == ["index_horey-2026.*"] and OpenSearchSnapshotOptions(profile=PROFILE).data_patterns == ["index_horey-*"]


@pytest.mark.unit
def test_day_windows() -> None:
    windows = day_windows(ANCHOR_MS, 7)
    assert [window.day for window in windows] == [f"2026-12-{day}" for day in range(13, 21)]
    assert windows[0].start_ms == ANCHOR_MS - 7 * DAY_MS and windows[-1].end_ms == ANCHOR_MS
    assert [window.closed for window in windows] == [True] * 7 + [False], "only the anchor's day is open"
    assert all(window.end_ms - window.start_ms <= DAY_MS for window in windows)
    assert sum(window.end_ms - window.start_ms for window in windows) == 7 * DAY_MS
    assert [window.day for window in day_windows(ANCHOR_MS - ANCHOR_MS % DAY_MS, 1)] == ["2026-12-19"], "an anchor at midnight"
    assert live_window(ANCHOR_MS + 31_000) == (ANCHOR_MS - 15 * 60000, ANCHOR_MS - 2 * 60000)


@pytest.mark.unit
def test_versions() -> None:
    assert parse_opensearch_version("3.9") == (3, 9, 0) and parse_opensearch_version("OpenSearch_3.9") == (3, 9, 0)
    assert index_created_version("3070099") == ("opensearch", (3, 7, 0))
    assert index_created_version(str(2110099 ^ 0x08000000)) == ("opensearch", (2, 11, 0)), "OpenSearch's masked ids"
    assert index_created_version("7100299") == ("elasticsearch", (7, 10, 2)) and index_created_version("x") is None
    assert readable_by(("opensearch", (2, 11, 0)), (3, 9, 0)) and not readable_by(("opensearch", (1, 3, 0)), (3, 9, 0))
    assert not readable_by(("elasticsearch", (7, 10, 2)), (3, 9, 0)) and readable_by(("elasticsearch", (7, 10, 2)), (2, 19, 0))


@pytest.mark.unit
def test_identity_and_version_of(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeOpenSearch("3.7.0").install(monkeypatch)
    provider = OpenSearchSnapshotProvider(make_api(read_only=False), "opensearch_api_configuration_horey.json")
    identity = provider.identity()
    assert (identity.server_key, identity.server_host, identity.server_url) == ("https://search.horey.com:443", "search.horey.com",
                                                                                "https://search.horey.com")
    assert OPENSEARCH_DESCRIPTOR.version_of({"opensearch": {"version": "3.7.0"}}) == (3, 7, 0) and OPENSEARCH_DESCRIPTOR.version_of({}) is None


@pytest.mark.unit
def test_error_classifier() -> None:
    classifier = OpenSearchSnapshotProvider.error_classifier()
    assert classifier.is_budget_stop(OpensearchDeadlineError("no time left")) and not classifier.is_budget_stop(TimeoutError())
    for error, retryable in ((OpensearchAPIError(429, "POST", "index_horey-1/_search", ""), True), (OpensearchAPIError(503, "GET", "_cat/indices", ""), True),
                             (OpensearchAPIError(403, "GET", "_plugins/_security/api/roles", ""), False), (requests.Timeout("slow"), True),
                             (requests.ConnectionError("refused"), True), (OpensearchReadOnlyError("refused"), False)):
        assert classifier.is_retryable(error) is retryable, error
    described = classifier.describe(OpensearchAPIError(403, "GET", "_plugins/_security/api/roles", "no permissions for user-horey@horey.com password=password-horey"))
    assert described["type"] == "http_error" and described["status_code"] == 403
    assert "password-horey" not in described["message"] and "user-horey@horey.com" not in described["message"]


@pytest.mark.unit
def test_run_client(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOpenSearch("3.7.0").install(monkeypatch)
    original = make_api(read_only=False)
    provider = OpenSearchSnapshotProvider(original)
    clock = FakeClock()
    client = provider.configure_client(12, clock.monotonic() + 100, clock)
    assert client.read_only and client.request_timeout == 12 and client.retry_attempts == 1 and client is not original
    assert original.read_only is False and original.deadline is None, "the original client is never changed"
    with pytest.raises(OpensearchReadOnlyError):
        client.put("index_horey-1", {})
    fake.failures["_cluster/health"] = [(503, {"error": "horey"})]
    with pytest.raises(OpensearchAPIError):
        client.get("_cluster/health")
    assert len(fake.requests_of("GET", "_cluster/health")) == 1, "the run's client leaves the retries to the engine"
    late = provider.configure_client(12, clock.monotonic() - 1, clock)
    with pytest.raises(OpensearchDeadlineError):
        late.get("_cluster/health")
