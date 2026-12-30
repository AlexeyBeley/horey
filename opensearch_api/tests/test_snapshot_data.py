"""
The data sections of the OpenSearch REST snapshot provider on the fake cluster: the plan, whole-index checks, per-day
fingerprints over the anchored window (exact [start, end) ranges), the live check, the load safeguards (one shard
request per node, the request cache on closed days, the governor's backoff, the duty cycle pause, the abort guard,
the ceiling under concurrency), the baseline replay and determinism. Offline.
"""

import json

import pytest
from snapshot_support import ANCHOR_MS, PROFILE, ThreadedCaptureContext, capture, make_provider, manifest_of

from horey.opensearch_api.snapshot_data import HEALTHY_TO_RESTORE, LoadGovernor
from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.snapshot_windows import DAY_MS, day_windows
from horey.opensearch_api.testing.opensearch_fake import FINGERPRINT_FIELD, FakeOpenSearch
from horey.snapshot_contract.model import SnapshotError

# pylint: disable= missing-function-docstring

DATA = OpenSearchSnapshotOptions(profile=PROFILE)
DECEMBER = "index_horey-2026.12"


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenSearch:
    return FakeOpenSearch("3.7.0").install(monkeypatch)


def searches(fake: FakeOpenSearch, index: str) -> list[tuple[str, str, dict[str, str]]]:
    return [call for call in fake.queries if call[0] == "POST" and call[1] == f"{index}/_search"]


@pytest.mark.unit
def test_data_files(fake: FakeOpenSearch) -> None:
    ctx = capture(make_provider(), DATA)
    plan = ctx.files["data/plan.json"]
    assert plan["indices"] == ["index_horey-2026.10", "index_horey-2026.11", DECEMBER, "index_horey-odd-1"] and plan["skipped"] is None
    assert plan["window"] == {"start_ms": ANCHOR_MS - 7 * DAY_MS, "end_ms": ANCHOR_MS, "days": 7}
    days = sorted(path for path in ctx.files if path.startswith(f"data/{DECEMBER}/") and not path.endswith("whole.json"))
    assert days == [f"data/{DECEMBER}/2026-12-{day}.json" for day in range(13, 21)], "only December has documents in the window"
    windows = {window.day: window for window in day_windows(ANCHOR_MS, 7)}
    for path in days:
        document = ctx.files[path]
        window = windows[path.rsplit("/", 1)[1][:-5]]
        expected = len(fake.query_times([fake.indices[DECEMBER]], {"range": {"t": {"gte": window.start_ms, "lt": window.end_ms}}}))
        assert document["count"] == expected and document["closed"] is window.closed, path
        assert sum(document["fingerprints"][FINGERPRINT_FIELD]["values"].values()) == expected and document["job_ids"] == 7
    whole = ctx.files[f"data/{DECEMBER}/whole.json"]
    assert whole["last_ms"] < ANCHOR_MS and whole["first_ms"] >= fake.indices[DECEMBER]["start_ms"]
    assert ctx.files["data/index_horey-2026.10/whole.json"]["count"] == fake.total_count(fake.indices["index_horey-2026.10"])
    live = ctx.files[f"live/{DECEMBER}.json"]
    assert live["count"] > 0 and live["end_ms"] - live["start_ms"] == 13 * 60000 and sorted(ctx.manifest["plan"]["live_indices"]) == [DECEMBER]
    assert len([path for path in ctx.files if path.startswith("alerting/dry_runs/")]) == 3
    assert ctx.manifest["progress"]["data"]["total"] == ctx.manifest["progress"]["data"]["done"] == 1 + 4 + 8


@pytest.mark.unit
def test_load_safeguards_on_every_search(fake: FakeOpenSearch) -> None:
    ctx = capture(make_provider(), DATA)
    calls = searches(fake, DECEMBER)
    assert len(calls) == 1 + 8 + 1, "one whole check, one search per day, one live check"
    assert all(query["max_concurrent_shard_requests"] == "1" for _, _, query in calls)
    day_bodies = [body for method, path, body in fake.calls if method == "POST" and path == f"{DECEMBER}/_search" and "aggs" in body
                  and "job_ids" in body["aggs"]]
    assert all(set(body["query"]["range"]["timestamp_horey"]) == {"gte", "lt", "format"} for body in day_bodies), "[start, end) exactly"
    caches = [query["request_cache"] for _, _, query in calls]
    assert caches.count("true") == 7, "the request cache on the 7 closed days only"
    assert all(body["size"] == 0 and body["timeout"] == "30s" for method, path, body in fake.calls if path.endswith("/_search") and method == "POST"
               and "track_total_hits" in body)
    assert ctx.clock.monotonic() >= len([call for call in fake.queries if call[1].endswith("/_search")]) * 0.005, "a pause as long as each took"


@pytest.mark.unit
def test_governor() -> None:
    sleeps: list[float] = []
    governor = LoadGovernor(4, 5000, sleeps.append)
    assert governor.limit == 2, "never above the ceiling"
    governor.acquire()
    governor.release(pressure=True)
    assert governor.limit == 1 and governor.backoffs == 1
    for _ in range(HEALTHY_TO_RESTORE):
        governor.acquire()
        governor.release(pressure=False)
    assert governor.limit == 2, "restored after healthy answers"
    assert governor.pressure({"took": 6000}) and governor.pressure({"took": 5, "timed_out": True}) and not governor.pressure({"took": 5})


@pytest.mark.unit
def test_429_is_a_capture_error_and_slows_down(fake: FakeOpenSearch) -> None:
    fake.failures[f"{DECEMBER}/_search"] = [(429, {"error": "too many requests horey"})]
    ctx = capture(make_provider(), DATA)
    assert ctx.files[f"data/{DECEMBER}/whole.json"]["capture_error"]["status_code"] == 429, "the engine retries it in a later attempt"
    assert not [path for path in ctx.files if path.startswith(f"data/{DECEMBER}/2026")], "no days without the whole check"


@pytest.mark.unit
@pytest.mark.parametrize("change, message", [({"cluster_status": "yellow"}, "the cluster is yellow"), ({"cluster_status": "red"}, "the cluster is red"),
                                             ({"pending_tasks": [{"source": "horey"}]}, "1 pending cluster tasks")])
def test_abort_guard(fake: FakeOpenSearch, change: dict, message: str) -> None:
    for name, value in change.items():
        setattr(fake, name, value)
    with pytest.raises(SnapshotError, match=message):
        capture(make_provider(), DATA)


@pytest.mark.unit
def test_yellow_allowed_on_request(fake: FakeOpenSearch) -> None:
    fake.cluster_status = "yellow"
    ctx = capture(make_provider(), OpenSearchSnapshotOptions(profile=PROFILE, allow_yellow_cluster=True))
    assert f"data/{DECEMBER}/whole.json" in ctx.files
    fake.cluster_status = "red"
    with pytest.raises(SnapshotError):
        capture(make_provider(), OpenSearchSnapshotOptions(profile=PROFILE, allow_yellow_cluster=True))


@pytest.mark.unit
def test_baseline_replay_uses_its_index_list(fake: FakeOpenSearch) -> None:
    del fake
    provider = make_provider()
    baseline = {"snapshot_id": "20261219T030700Z-horey-000001", "anchor_ms": ANCHOR_MS, "plan": {"data_indices": [DECEMBER]}}
    ctx = capture(provider, DATA, baseline=baseline)
    assert ctx.files["data/plan.json"]["indices"] == [DECEMBER] and ctx.files["data/plan.json"]["source"] == "baseline"
    assert not [path for path in ctx.files if path.startswith("data/index_horey-2026.10/")]


@pytest.mark.unit
def test_data_skipped_without_a_timestamp_field(fake: FakeOpenSearch) -> None:
    ctx = capture(make_provider(), OpenSearchSnapshotOptions(profile={"index_patterns": ["index_horey-*"]}))
    assert ctx.files["data/plan.json"]["skipped"] == "the profile has no timestamp_field"
    assert not searches(fake, DECEMBER) and not [path for path in ctx.files if path.startswith("live/")]


@pytest.mark.unit
def test_trial_window_of_one_day(fake: FakeOpenSearch) -> None:
    ctx = capture(make_provider(), OpenSearchSnapshotOptions(profile=PROFILE, data_window_days=1))
    assert sorted(path for path in ctx.files if path.startswith(f"data/{DECEMBER}/2026")) == [f"data/{DECEMBER}/2026-12-19.json",
                                                                                            f"data/{DECEMBER}/2026-12-20.json"]
    assert len(searches(fake, DECEMBER)) == 1 + 2 + 1


@pytest.mark.unit
def test_two_captures_with_data_are_equal(fake: FakeOpenSearch) -> None:
    del fake
    provider = make_provider()
    assert json.dumps(capture(provider, DATA).files, sort_keys=True) == json.dumps(capture(provider, DATA).files, sort_keys=True)


@pytest.mark.unit
def test_ceiling_under_concurrency_with_data(fake: FakeOpenSearch) -> None:
    fake.request_seconds = 0.003
    ctx = capture(make_provider(), DATA, context_class=ThreadedCaptureContext)
    assert ctx.manifest["opensearch"]["capture_errors"] == [] and fake.max_in_flight == 2
    assert len(searches(fake, DECEMBER)) == 10
    assert manifest_of(DATA)["anchor_ms"] == ANCHOR_MS
