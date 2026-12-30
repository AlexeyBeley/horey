"""
Testing the snapshot engine's runtime with the fake product: a complete run, resumable calls (a resumed snapshot equals an
uninterrupted one, also with seeded random budgets), the total time budget, retries, process wide slots, the preflight,
retention and the one-incomplete-snapshot rule. Offline.
"""

import random
import threading
from pathlib import Path
from typing import Any

import pytest
from fake_provider import FakeClock, FakeOptions, FakeProvider, FakeRetryableError, FakeServer

from horey.infrastructure_api.snapshot_engine.preflight import PreflightError
from horey.infrastructure_api.snapshot_engine.runtime import ResourceSlots, Snapshotter, snapshot_from_storage
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage
from horey.snapshot_contract.model import SnapshotError

# pylint: disable= missing-function-docstring, redefined-outer-name


@pytest.fixture(name="clock")
def fixture_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(name="server")
def fixture_server(clock: FakeClock) -> FakeServer:
    return FakeServer(clock)


@pytest.fixture(name="storage")
def fixture_storage(tmp_path: Path) -> SnapshotStorage:
    return SnapshotStorage(FakeProvider.storage_settings, tmp_path / "snapshots")


def snapshotter(storage: SnapshotStorage, clock: FakeClock, server: FakeServer, **kwargs: Any) -> Snapshotter:
    return Snapshotter(FakeProvider(server), storage, configuration_name="product_horey_configuration.json", clock=clock, **kwargs)


def item_files(storage: SnapshotStorage, snapshot_id: str) -> dict[str, Any]:
    return {name: storage.read_json(snapshot_id, f"items/{name}") for name in storage.list_files(snapshot_id, "items")}


@pytest.mark.unit
def test_complete_run(storage: SnapshotStorage, clock: FakeClock, server: FakeServer) -> None:
    progress: list[tuple[int, int]] = []
    snapshot = snapshotter(storage, clock, server, progress_callback=lambda done, total: progress.append((done, total))).create(
        "before-upgrade", FakeOptions(anchor="2026-12-20T02:05:00Z"))
    manifest = snapshot.manifest
    assert snapshot.status == "complete" and manifest["calls"] == 1 and manifest["counts"] == {"items": 12}
    assert manifest["product"] == "product_horey" and manifest["server_key"] == "https://product.horey.com:443" and manifest["anchor_source"] == "explicit"
    assert manifest["preflight"] == {"status": "passed", "version": "3.7.0"} and manifest["format_version"] == "1.0.0"
    assert snapshot.summary()["product_horey_version"] == "3.7.0" and snapshot.summary()["health"]["major"] == 1
    assert len(item_files(storage, snapshot.id)) == 12 and storage.verify(snapshot.id) == []
    assert storage.read_json(snapshot.id, "health/findings.json")["findings"][0]["category"] == "item_bad"
    assert storage.read_text(snapshot.id, "health/report.md").startswith("# Product Horey snapshot health:")
    assert set(manifest["timings"]) == {"list", "items", "summary"} and progress and progress[-1][0] == len(progress)
    assert snapshot_from_storage(storage, snapshot.id).summary()["status"] == "complete"


@pytest.mark.unit
def test_resumed_snapshot_equals_an_uninterrupted_one(storage: SnapshotStorage, clock: FakeClock, server: FakeServer) -> None:
    reference = snapshotter(storage, clock, server).create("reference", FakeOptions(anchor="2026-12-20T02:05:00Z"))
    server.seconds_per_request = 1.0
    snapshotter_ = snapshotter(storage, clock, server)
    snapshot = snapshotter_.create("resumed", FakeOptions(anchor="2026-12-20T02:05:00Z", concurrency=1, max_runtime_seconds=4, request_timeout_seconds=1))
    calls = 1
    while snapshot.status == "incomplete":
        started = clock.current
        snapshot = snapshotter_.create("resumed", FakeOptions(max_runtime_seconds=4), snapshot_id=snapshot.id)
        assert clock.current - started <= 4 + 1, "every call returns within its budget"
        calls += 1
        assert calls < 100
    assert snapshot.status == "complete" and calls > 3 and snapshot.manifest["calls"] == calls
    assert item_files(storage, snapshot.id) == item_files(storage, reference.id)


@pytest.mark.unit
@pytest.mark.parametrize("seed", [1, 7, 42])
def test_random_budget_chops_produce_the_same_files(storage: SnapshotStorage, clock: FakeClock, server: FakeServer, seed: int) -> None:
    reference = snapshotter(storage, clock, server).create("reference", FakeOptions(anchor="2026-12-20T02:05:00Z"))
    server.seconds_per_request = 0.5
    chopper = random.Random(seed)
    snapshotter_ = snapshotter(storage, clock, server)
    snapshot = snapshotter_.create("chopped", FakeOptions(anchor="2026-12-20T02:05:00Z", concurrency=3, max_runtime_seconds=chopper.uniform(1, 4),
                                                          request_timeout_seconds=0.6))
    while snapshot.status == "incomplete":
        snapshot = snapshotter_.create("chopped", FakeOptions(max_runtime_seconds=chopper.uniform(1, 4)), snapshot_id=snapshot.id)
    assert item_files(storage, snapshot.id) == item_files(storage, reference.id)


@pytest.mark.unit
def test_total_budget_records_the_rest_as_not_captured(storage: SnapshotStorage, clock: FakeClock, server: FakeServer) -> None:
    server.seconds_per_request = 1.0
    snapshotter_ = snapshotter(storage, clock, server)
    snapshot = snapshotter_.create("total", FakeOptions(concurrency=1, max_runtime_seconds=4, request_timeout_seconds=1, max_total_seconds=5))
    while snapshot.status == "incomplete":
        snapshot = snapshotter_.create("total", FakeOptions(max_runtime_seconds=4), snapshot_id=snapshot.id)
    abandoned = [name for name, document in item_files(storage, snapshot.id).items() if (document.get("capture_error") or {}).get("type") == "time_budget_exceeded"]
    assert snapshot.status == "complete" and abandoned and len(item_files(storage, snapshot.id)) == 12
    assert "max_total_seconds was used up: the next call records the rest as not captured" in snapshot.manifest["warnings"]
    assert snapshot.manifest["errors"] == {"capture_error": len(abandoned)}


@pytest.mark.unit
def test_retries_then_success_and_persistent_failures(storage: SnapshotStorage, clock: FakeClock, server: FakeServer) -> None:
    server.failures = {"item-horey-01": [FakeRetryableError("503 horey")], "item-horey-02": [FakeRetryableError("503 horey")] * 5,
                       "item-horey-03": [ValueError("not retried horey")]}
    snapshot = snapshotter(storage, clock, server).create("retries", FakeOptions(retry_attempts=2))
    files = item_files(storage, snapshot.id)
    assert files["item-horey-01.json"]["value"] == 10 and server.requests.count("item-horey-01") == 2
    assert files["item-horey-02.json"]["capture_error"]["type"] == "FakeRetryableError" and server.requests.count("item-horey-02") == 2
    assert files["item-horey-03.json"]["capture_error"]["type"] == "ValueError" and server.requests.count("item-horey-03") == 1
    assert snapshot.manifest["errors"] == {"capture_error": 2} and snapshot.status == "complete"


@pytest.mark.unit
def test_slots_never_exceed_the_ceiling_even_across_runs(tmp_path: Path, clock: FakeClock) -> None:
    ResourceSlots.reset()
    holders, peak, lock = [0], [0], threading.Lock()
    servers = []
    for index in range(2):
        server = FakeServer(clock, items=20)
        original = server.get

        def counted(name: str, deadline: float | None, original: Any = original) -> Any:
            with lock:
                holders[0] += 1
                peak[0] = max(peak[0], holders[0])
            try:
                threading.Event().wait(0.002)
                return original(name, deadline)
            finally:
                with lock:
                    holders[0] -= 1

        server.get = counted  # type: ignore[method-assign]
        servers.append((index, server))
    results = []

    def run(index: int, server: FakeServer) -> None:
        storage = SnapshotStorage(FakeProvider.storage_settings, tmp_path / f"snapshots-{index}")
        results.append(snapshotter(storage, clock, server).create(f"run-{index}", FakeOptions(concurrency=6, slot_ceiling=2)).status)

    threads = [threading.Thread(target=run, args=item) for item in servers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == ["complete", "complete"]
    assert ResourceSlots.max_holders("https://product.horey.com:443#group", 2) <= 2 and peak[0] <= 2 + 2, "the list requests hold no slot"


@pytest.mark.unit
def test_preflight_failures_create_nothing_and_are_all_listed(storage: SnapshotStorage, clock: FakeClock, server: FakeServer) -> None:
    server.preflight_failures = {"fake.connect": "cannot connect to product.horey.com"}
    with pytest.raises(PreflightError, match="^cannot connect to product.horey.com$"):
        snapshotter(storage, clock, server).create("before")
    server.preflight_failures["fake.items"] = "403 on items"
    with pytest.raises(PreflightError) as error_info:
        snapshotter(storage, clock, server).create("before")
    assert str(error_info.value).startswith("2 preflight checks failed:") and "[fake.items] 403 on items Fix: fix fake.items" in str(error_info.value)
    assert error_info.value.report.status == "preflight_failed" and storage.list() == []


@pytest.mark.unit
def test_one_incomplete_snapshot_per_server_and_baselines(storage: SnapshotStorage, clock: FakeClock, server: FakeServer) -> None:
    server.seconds_per_request = 1.0
    incomplete = snapshotter(storage, clock, server).create("slow", FakeOptions(concurrency=1, max_runtime_seconds=3, request_timeout_seconds=1))
    assert incomplete.status == "incomplete"
    with pytest.raises(SnapshotError, match="of this Product Horey server is incomplete. Continue it with snapshot_create"):  # the local preflight lane
        snapshotter(storage, clock, server).create("other")
    with pytest.raises(SnapshotError, match="Baseline snapshot .* is incomplete"):
        snapshotter(storage, clock, server).create("replay", baseline_id=incomplete.id)
    other_server = snapshotter(storage, clock, server).provider
    other_server.address = "https://product-2.horey.com"
    with pytest.raises(SnapshotError, match="is of https://product.horey.com:443"):
        Snapshotter(other_server, storage, clock=clock).create("x", snapshot_id=incomplete.id)
