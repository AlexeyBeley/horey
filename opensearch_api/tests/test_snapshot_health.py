"""
The health checks of the OpenSearch REST snapshot provider on snapshots of the fake cluster: a healthy cluster shows only
its known oddity (pre_existing); each seeded problem is found once; the version-pair rules table. Offline.
"""

import dataclasses
from typing import Any

import pytest
from snapshot_support import PROFILE, capture, make_provider

from horey.opensearch_api import snapshot_rules
from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.snapshot_provider import OPENSEARCH_DESCRIPTOR
from horey.opensearch_api.snapshot_rules import OPENSEARCH_VERSION_MASK, matches_any, pair_rules
from horey.opensearch_api.testing.opensearch_fake import FakeOpenSearch
from horey.snapshot_contract.findings import Finding
from horey.snapshot_contract.testing import FakeHealthContext, FakeSnapshotView

# pylint: disable= missing-function-docstring

OPTIONS = OpenSearchSnapshotOptions(profile=PROFILE, target_version="3.9")


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenSearch:
    return FakeOpenSearch("3.7.0").install(monkeypatch)


def snapshot(options: OpenSearchSnapshotOptions = OPTIONS) -> FakeSnapshotView:
    ctx = capture(make_provider(), options)
    return FakeSnapshotView(ctx.snapshot_id, ctx.manifest, ctx.files)


def health(view: FakeSnapshotView, target_version: str | None = None) -> list[Finding]:
    ctx = FakeHealthContext(OPENSEARCH_DESCRIPTOR, view, target_version)
    OPENSEARCH_DESCRIPTOR.health_checks(ctx)
    return ctx.findings


def problems(findings: list[Finding]) -> dict[str, Finding]:
    return {f"{finding.category}:{finding.location.get('item')}": finding for finding in findings if finding.classification != "pre_existing"}


@pytest.mark.unit
def test_a_healthy_cluster_shows_only_its_known_oddity(fake: FakeOpenSearch) -> None:
    del fake
    findings = health(snapshot())
    assert [(finding.category, finding.location["item"], finding.classification) for finding in findings] == [
        ("index_not_green", "index_horey-odd-1", "pre_existing")]


@pytest.mark.unit
def test_cluster_and_index_health(fake: FakeOpenSearch) -> None:
    fake.cluster_status = "yellow"
    fake.indices["index_horey-2026.11"]["health"] = "red"
    found = problems(health(snapshot(dataclasses.replace(OPTIONS, allow_yellow_cluster=True))))
    assert set(found) == {"cluster_not_green:cluster", "index_not_green:index_horey-2026.11"}
    assert found["cluster_not_green:cluster"].severity == "major" and found["index_not_green:index_horey-2026.11"].classification == "current_state"


@pytest.mark.unit
def test_seeded_problems(fake: FakeOpenSearch) -> None:
    fake.indices["index_horey-2026.12"]["ism_failed"] = True
    fake.snapshots = [{**fake.snapshots[0], "state": "FAILED"}]
    view = snapshot()
    view.file_documents["cluster/allocation.json"]["nodes"][0]["disk.percent"] = "91"
    view.file_documents["cluster/nodes_stats.json"]["node-horey-2"]["heap_used_percent"] = 92
    view.file_documents["alerting/dry_runs/monitor-horey-2.json"]["error"] = "script_exception: horey"
    view.file_documents["cluster/tasks.json"] = {"tasks": [{"id": "node-id-horey-1:7", "action": "indices:data/write/reindex",
                                                   "running_time_in_nanos": 900_000_000_000, "description": "reindex horey"}], "pending_tasks": []}
    view.file_documents["indices/index_horey-2026.10.json"]["settings"]["index.version.created"] = str(1030099 ^ OPENSEARCH_VERSION_MASK)
    found = problems(health(view))
    assert set(found) == {"disk_watermark:node-horey-1", "jvm_pressure_high:node-horey-2", "ism_index_failing:index_horey-2026.12",
                          "monitor_in_error:monitor-horey-2", "backup_stale:cs-automated-horey", "heavy_task_running:indices:data/write/reindex",
                          "index_too_old_for_target:index_horey-2026.10"}
    assert found["disk_watermark:node-horey-1"].title == "Node node-horey-1: disk 91% used (watermark 85%)"
    assert found["monitor_in_error:monitor-horey-2"].title == "Monitor Monitor Horey 2 (monitor-horey-2) errors now: script_exception: horey"
    old = found["index_too_old_for_target:index_horey-2026.10"]
    assert (old.severity, old.before, old.after) == ("critical", "OpenSearch 1.3.0", "OpenSearch 3.9.0")
    assert found["backup_stale:cs-automated-horey"].before == "never"
    assert found["backup_stale:cs-automated-horey"].next_steps == ["opensearch_api_list_snapshots(repository='cs-automated-horey')"]
    assert found["heavy_task_running:indices:data/write/reindex"].after == 900


@pytest.mark.unit
def test_target_version_argument_wins(fake: FakeOpenSearch) -> None:
    del fake
    view = snapshot()
    view.file_documents["indices/index_horey-2026.10.json"]["settings"]["index.version.created"] = str(2110099 ^ OPENSEARCH_VERSION_MASK)
    assert not problems(health(view)), "an OpenSearch 2.11 index is readable by 3.9"
    assert set(problems(health(view, "4.0"))) == {"index_too_old_for_target:index_horey-2026.10"}


@pytest.mark.unit
def test_version_pair_rules(fake: FakeOpenSearch, monkeypatch: pytest.MonkeyPatch) -> None:
    del fake
    assert pair_rules("3.7.0", "3.9.0") == {}, "no rule is invented"
    rules: dict[Any, Any] = {("3.7", "3.9"): {"removed_settings": ("cluster.routing.allocation.disk.watermark.*",)}}
    monkeypatch.setattr(snapshot_rules, "VERSION_PAIR_RULES", rules)
    assert pair_rules("3.7.0", "OpenSearch_3.9") == rules[("3.7", "3.9")]
    assert matches_any("cluster.routing.allocation.disk.watermark.low", ("cluster.routing.allocation.disk.watermark.*",))
    assert not matches_any("cluster.routing.allocation.enable", ("cluster.routing.allocation.disk.watermark.*",))
    found = problems(health(snapshot()))
    assert set(found) == {"deprecated_setting:cluster.routing.allocation.disk.watermark.high", "deprecated_setting:cluster.routing.allocation.disk.watermark.low"}
