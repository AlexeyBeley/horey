"""
Testing the snapshot engine's storage with placeholder product settings: layout and permissions, ids and path safety,
retention, locks, integrity, comparisons, export and import, and messages that use the product's settings. Offline.
"""

import json
import os
import stat
import tarfile
from pathlib import Path
from typing import Any

import pytest

from horey.infrastructure_api.snapshot_engine.storage import (SnapshotIntegrityError, SnapshotLockedError, SnapshotNotFoundError, SnapshotStorage,
                                                             check_relative_path, default_root, safe_name)
from horey.snapshot_contract.model import StorageSettings

# pylint: disable= missing-function-docstring

SETTINGS = StorageSettings(product="product_horey", environment_variable="HOREY_PRODUCT_HOREY_SNAPSHOTS_DIR", version_block="product_horey",
                           server_label="Product Horey server", tool_names=(("list", "tool_horey_list"), ("create", "tool_horey_create")))


def manifest(snapshot_id: str, server_key: str = "server-horey", status: str = "complete", baseline: str | None = None, sequence: int = 0) -> dict[str, Any]:
    return {"snapshot_id": snapshot_id, "label": snapshot_id.split("-")[1], "created": "2026-12-20T03:07:00Z", "status": status,
            "server_key": server_key, "baseline_snapshot_id": baseline, "product_horey": {"version": "3.7.0"}, "sequence": sequence}


def snapshot(storage: SnapshotStorage, snapshot_id: str, **values: Any) -> str:
    storage.write_manifest(snapshot_id, manifest(snapshot_id, **values))
    storage.write_json(snapshot_id, "section_horey/item_horey.json", {"value": snapshot_id})
    document = storage.load_manifest(snapshot_id)
    document["files"] = storage.file_inventory(snapshot_id)
    storage.write_manifest(snapshot_id, document)
    return snapshot_id


@pytest.fixture(name="storage")
def fixture_storage(tmp_path: Path) -> SnapshotStorage:
    return SnapshotStorage(SETTINGS, tmp_path / "snapshots")


@pytest.mark.unit
def test_root_from_settings_environment_and_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SETTINGS.environment_variable, raising=False)
    assert default_root(SETTINGS).parts[-3:] == ("horey_mcp", "product_horey", "snapshots")
    assert SnapshotStorage(SETTINGS).root == default_root(SETTINGS) and SnapshotStorage(SETTINGS).is_temporary
    monkeypatch.setenv(SETTINGS.environment_variable, str(tmp_path / "environment"))
    assert SnapshotStorage(SETTINGS).root == tmp_path / "environment" and not SnapshotStorage(SETTINGS).is_temporary
    assert SnapshotStorage(SETTINGS, tmp_path / "argument").root == tmp_path / "argument"
    assert SnapshotStorage(SETTINGS).retention_limit == 3 and SnapshotStorage(SETTINGS, retention_limit=5).retention_limit == 5


@pytest.mark.unit
def test_files_are_private_sorted_json(storage: SnapshotStorage) -> None:
    snapshot_id = snapshot(storage, "20261220T030700Z-before-000001")
    path = storage.file_path(snapshot_id, "section_horey/item_horey.json")
    assert path.read_text(encoding="utf-8") == '{\n "value": "20261220T030700Z-before-000001"\n}\n'
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    assert storage.write_gzip_json(snapshot_id, "section_horey/rows.json.gz", {"b": 1, "a": 2}) > 0
    first = storage.file_path(snapshot_id, "section_horey/rows.json.gz").read_bytes()
    storage.write_gzip_json(snapshot_id, "section_horey/rows.json.gz", {"a": 2, "b": 1})
    assert storage.file_path(snapshot_id, "section_horey/rows.json.gz").read_bytes() == first, "byte-identical"
    assert storage.read_json(snapshot_id, "section_horey/rows.json.gz") == {"a": 2, "b": 1}
    assert storage.list_files(snapshot_id, "section_horey") == ["item_horey.json", "rows.json.gz"]


@pytest.mark.unit
def test_ids_paths_and_messages_use_the_settings(storage: SnapshotStorage) -> None:
    with pytest.raises(ValueError, match="list them with tool_horey_list"):
        storage.check_snapshot_id("../etc")
    with pytest.raises(SnapshotNotFoundError) as error_info:
        storage.load_manifest("20261220T030700Z-before-000001", "baseline snapshot")
    assert "Unknown baseline snapshot" in str(error_info.value) and "List the existing ones with tool_horey_list" in str(error_info.value)
    for path in ("/etc/passwd", "a/../b", "", ".."):
        with pytest.raises(ValueError):
            check_relative_path(path)
    assert safe_name("uid-horey") == "uid-horey" and safe_name("../uid horey").startswith("uid-horey-") and safe_name("..") != ".."


@pytest.mark.unit
def test_list_uses_the_version_block(storage: SnapshotStorage) -> None:
    snapshot(storage, "20261220T030700Z-before-000001")
    assert storage.list()[0]["product_horey_version"] == "3.7.0" and "grafana_version" not in storage.list()[0]


@pytest.mark.unit
def test_retention_deletes_failed_then_oldest_never_protected_or_a_baseline(storage: SnapshotStorage) -> None:
    first = snapshot(storage, "20261220T030700Z-first-000001", sequence=1)
    second = snapshot(storage, "20261220T030700Z-second-000002", status="failed", sequence=2)
    third = snapshot(storage, "20261220T030700Z-third-000003", baseline=first, sequence=3)
    snapshot(storage, "20261220T030700Z-other-000004", server_key="server-horey-other")
    assert [item["snapshot_id"] for item in storage.apply_retention("server-horey", {first})] == [second]
    assert [item["snapshot_id"] for item in storage.apply_retention("server-horey", {first})] == []
    fourth = snapshot(storage, "20261220T030700Z-fourth-000005", sequence=4)
    assert [item["snapshot_id"] for item in storage.apply_retention("server-horey", set())] == [third], "first is the baseline of third: kept"
    assert {item["snapshot_id"] for item in storage.list()} == {first, fourth, "20261220T030700Z-other-000004"}


@pytest.mark.unit
def test_locks_name_the_settings_tools(storage: SnapshotStorage) -> None:
    snapshot_id = snapshot(storage, "20261220T030700Z-before-000001")
    with storage.lock(snapshot_id):
        assert storage.is_locked(snapshot_id)
        with pytest.raises(SnapshotLockedError, match=f"continue with tool_horey_create\\(snapshot_id='{snapshot_id}'\\) or read it with snapshot_status"):
            with storage.lock(snapshot_id):
                pass
        with pytest.raises(SnapshotLockedError):
            storage.delete(snapshot_id)
    assert not storage.is_locked(snapshot_id)


@pytest.mark.unit
def test_verify_comparisons_and_delete(storage: SnapshotStorage) -> None:
    before = snapshot(storage, "20261220T030700Z-before-000001")
    after = snapshot(storage, "20261220T050700Z-after-000002")
    assert storage.verify(before) == []
    storage.file_path(before, "section_horey/item_horey.json").write_text("changed", encoding="utf-8")
    storage.write_json(before, "section_horey/extra.json", {})
    assert storage.verify(before) == ["modified: section_horey/item_horey.json", "unexpected: section_horey/extra.json"]
    comparison_id = storage.comparison_id(before, after)
    storage.write_comparison_file(comparison_id, "summary.json", json.dumps({"verdict": "PASS"}))
    assert json.loads(storage.read_comparison_file(comparison_id, "summary.json")) == {"verdict": "PASS"}
    with pytest.raises(SnapshotNotFoundError, match="Run snapshot_compare again"):
        storage.read_comparison_file(comparison_id, "report.md")
    assert storage.delete(after) == [comparison_id] and storage.list_comparisons() == []


@pytest.mark.unit
def test_export_and_import_check_integrity(storage: SnapshotStorage, tmp_path: Path) -> None:
    snapshot_id = snapshot(storage, "20261220T030700Z-before-000001")
    archive = storage.export(snapshot_id, tmp_path / "export.tar.gz")
    storage.delete(snapshot_id)
    assert storage.import_snapshot(archive) == snapshot_id and storage.verify(snapshot_id) == []
    with pytest.raises(ValueError, match="exists already"):
        storage.import_snapshot(archive)
    storage.delete(snapshot_id)
    with tarfile.open(tmp_path / "bad.tar.gz", "w:gz") as bad:
        bad.add(storage.root, arcname="../escape", recursive=False)
    with pytest.raises((ValueError, SnapshotIntegrityError)):
        storage.import_snapshot(tmp_path / "bad.tar.gz")
