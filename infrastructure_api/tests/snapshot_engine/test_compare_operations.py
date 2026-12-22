"""
Testing the snapshot engine's comparison and operations with the fake product: findings from the provider's areas,
inputs checks (partial, other server, not a replay, other tool version, modified files), ignore paths, severity
overrides and suppressions, stable ids, the stored comparison, the format check, and the plain operations (status, list,
read a file, a finding with its evidence, health, delete, export, import). Offline.
"""

from pathlib import Path

import pytest
from fake_provider import FakeClock, FakeOptions, FakeProvider, FakeServer

from horey.infrastructure_api.snapshot_engine import operations
from horey.infrastructure_api.snapshot_engine.compare import SnapshotComparator, SnapshotFormatError
from horey.infrastructure_api.snapshot_engine.runtime import Snapshotter
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage
from horey.snapshot_contract.model import CompareOptionsBase

# pylint: disable= missing-function-docstring


@pytest.fixture(name="setup")
def fixture_setup(tmp_path: Path) -> dict:
    clock = FakeClock()
    server = FakeServer(clock)
    storage = SnapshotStorage(FakeProvider.storage_settings, tmp_path / "snapshots")
    snapshotter = Snapshotter(FakeProvider(server), storage, clock=clock)
    before = snapshotter.create("before", FakeOptions(anchor="2026-12-20T02:05:00Z"))
    server.items["item-horey-02"] = 999
    server.items["item-horey-05"] = 555
    after = snapshotter.create("after", baseline_id=before.id)
    return {"storage": storage, "server": server, "snapshotter": snapshotter, "before": before.id, "after": after.id, "provider": snapshotter.provider}


@pytest.mark.unit
def test_comparison_findings_verdict_and_files(setup: dict) -> None:
    comparison = SnapshotComparator(setup["storage"], setup["provider"]).compare(setup["before"], setup["after"])
    assert comparison.verdict == "WARN" and comparison.partial is False and not comparison.warnings
    assert [(finding.category, finding.location["item"] if finding.location else None) for finding in comparison.findings] == [("item_changed", None)]
    grouped = comparison.findings[0]
    assert grouped.occurrences["count"] == 2 and grouped.message == "value changed at <time>", "grouped by the masked message"
    summary = comparison.summary
    assert summary["inputs"]["before"]["product_horey_version"] == "3.7.0" and summary["inputs"]["windows"]["replayed"] is True
    assert summary["inputs"]["after"]["horey_product_horey_version"] == "1.0.0"
    assert set(Path(comparison.paths["report.md"]).parent.iterdir()) == {Path(comparison.paths[name]) for name in ("findings.json", "summary.json", "report.md")}
    again = SnapshotComparator(setup["storage"], setup["provider"]).compare(setup["before"], setup["after"])
    assert [finding.id for finding in again.findings] == [finding.id for finding in comparison.findings], "stable ids"
    loaded = SnapshotComparator(setup["storage"], setup["provider"]).load(comparison.id)
    assert loaded.verdict == "WARN" and loaded.findings[0].occurrences["count"] == 2 and loaded.findings[0].settings is not None


@pytest.mark.unit
def test_options_ignore_override_suppress(setup: dict) -> None:
    comparator = SnapshotComparator(setup["storage"], setup["provider"])
    assert comparator.compare(setup["before"], setup["after"], CompareOptionsBase(ignore_paths=["items/*"])).verdict == "PASS"
    overridden = comparator.compare(setup["before"], setup["after"], CompareOptionsBase(severity_overrides={"item_changed": "critical"}))
    assert overridden.verdict == "FAIL"
    finding_id = overridden.findings[0].id
    suppressed = comparator.compare(setup["before"], setup["after"], CompareOptionsBase(suppressions=[finding_id]))
    assert not suppressed.findings and suppressed.summary["suppressed"] == [finding_id] and suppressed.verdict == "PASS"
    with pytest.raises(ValueError, match="Invalid severity_overrides"):
        comparator.compare(setup["before"], setup["after"], CompareOptionsBase(severity_overrides={"unknown_horey": "minor"}))


@pytest.mark.unit
def test_inputs_checks(setup: dict) -> None:
    storage = setup["storage"]
    manifest = storage.load_manifest(setup["before"])
    storage.write_manifest(setup["before"], {**manifest, "horey_product_horey_version": "0.9.0", "server_key": "https://other.horey.com:443"})
    storage.file_path(setup["after"], "items/item-horey-01.json").write_text("{}", encoding="utf-8")
    comparison = SnapshotComparator(storage, setup["provider"]).compare(setup["after"], setup["before"])
    text = " ".join(comparison.warnings)
    assert "different servers" in text and "not a replay" in text and "different horey.product_horey versions: 1.0.0 and 0.9.0" in text
    assert "corrupted or modified files" in text and comparison.partial and comparison.verdict == "WARN"
    storage.write_manifest(setup["before"], {**manifest, "format_version": "2.0.0"})
    with pytest.raises(SnapshotFormatError, match="this horey.product_horey reads 1.x"):
        SnapshotComparator(storage, setup["provider"]).compare(setup["before"], setup["after"])


@pytest.mark.unit
def test_operations(setup: dict, tmp_path: Path) -> None:
    storage, provider = setup["storage"], setup["provider"]
    snapshot, being_written = operations.status(storage, setup["after"])
    assert snapshot.status == "complete" and being_written is False
    assert [item["snapshot_id"] for item in operations.list_snapshots(storage)] == [setup["after"], setup["before"]]
    assert [item["snapshot_id"] for item in operations.list_snapshots(storage, label_contains="BEF")] == [setup["before"]]
    assert operations.list_snapshots(storage, server_key="https://other.horey.com:443") == []
    text = operations.read_file_text(storage, setup["after"], "items/item-horey-02.json")
    assert '"value": 999' in text
    assert operations.text_page("line 1\nline 2\nline 3\n", 0, 10) == ("line 1\n", 7) and operations.text_page("abc", 1, 10) == ("bc", None)
    comparison = operations.compare(storage, provider, setup["before"], setup["after"])
    assert operations.compare(storage, provider, setup["before"], setup["after"], reuse=True).id == comparison.id
    assert operations.read_file_text(storage, comparison.id, "summary.json").startswith("{")
    full = operations.get_finding(storage, provider, comparison.id, comparison.findings[0].id)
    assert full["product_horey_urls"] == {} and {item["side"] for item in full["evidence"]} == {"before", "after"}
    assert full["evidence"][1]["fragment"] in (999, 555)
    health = operations.health(storage, provider, setup["before"])
    assert [finding.category for finding in health] == ["item_bad"]
    assert operations.get_finding(storage, provider, setup["before"], health[0].id)["category"] == "item_bad"
    with pytest.raises(ValueError, match="not found"):
        operations.get_finding(storage, provider, comparison.id, "f-000000000000")
    archive = operations.export(storage, setup["before"], tmp_path / "before.tar.gz")
    assert operations.delete(storage, setup["before"]) == {"snapshot_id": setup["before"], "deleted": True, "comparisons_deleted": [comparison.id]}
    assert operations.delete(storage, setup["before"])["deleted"] is False
    assert operations.import_snapshot(storage, archive) == setup["before"]
