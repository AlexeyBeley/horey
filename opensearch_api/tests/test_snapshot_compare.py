"""
The comparison of the OpenSearch REST snapshot provider on two captures of the fake cluster, each category triggered by a
deliberate change between them (the fake's time travel): identical snapshots find nothing; an upgrade's plugin
versions are expected; ISM retention explains a missing index and the next month's index is added; plugins, monitors,
fields, channels, security, saved objects, settings, templates, aliases, ISM, data, live and routes. Offline.
"""

import dataclasses
from typing import Any, Callable

import pytest
from snapshot_support import ANCHOR_MS, PROFILE, capture, make_provider, manifest_of

from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.snapshot_provider import OPENSEARCH_DESCRIPTOR
from horey.opensearch_api.snapshot_windows import DAY_MS
from horey.opensearch_api.testing.opensearch_fake import FakeOpenSearch
from horey.snapshot_contract.findings import Finding
from horey.snapshot_contract.testing import FakeCompareContext, FakeSnapshotView

# pylint: disable= missing-function-docstring

OPTIONS = OpenSearchSnapshotOptions(profile=PROFILE, kind="engine_upgrade", target_version="3.9")
DECEMBER = "index_horey-2026.12"


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenSearch:
    return FakeOpenSearch("3.7.0").install(monkeypatch)


def view(fake: FakeOpenSearch, snapshot_id: str, options: OpenSearchSnapshotOptions = OPTIONS) -> FakeSnapshotView:
    ctx = capture(make_provider(), options, manifest=manifest_of(options, snapshot_id, fake=fake))
    return FakeSnapshotView(snapshot_id, ctx.manifest, ctx.files)


def compare(fake: FakeOpenSearch, change: Callable[[], Any] | None = None, after_options: OpenSearchSnapshotOptions = OPTIONS,
            edit: Callable[[FakeSnapshotView, FakeSnapshotView], None] | None = None) -> FakeCompareContext:
    before = view(fake, "20261220T030700Z-horey-000001")
    if change is not None:
        change()
    after = view(fake, "20261220T040700Z-horey-000002", after_options)
    after.manifest["baseline_snapshot_id"] = before.id
    if edit is not None:
        edit(before, after)
    ctx = FakeCompareContext(OPENSEARCH_DESCRIPTOR, before, after)
    ctx.run_areas()
    return ctx


def found(ctx: FakeCompareContext) -> dict[str, Finding]:
    return {f"{finding.category}:{finding.location.get('item')}" + (f":{finding.location['key']}" if finding.location.get("key") else ""): finding
            for finding in ctx.findings}


@pytest.mark.unit
def test_identical_snapshots_find_nothing(fake: FakeOpenSearch) -> None:
    ctx = compare(fake)
    assert not ctx.findings and not ctx.warnings


@pytest.mark.unit
def test_upgrade_changes_plugin_versions_as_expected(fake: FakeOpenSearch) -> None:
    findings = found(compare(fake, lambda: fake.upgrade("3.9.0")))
    plugins = {key: finding for key, finding in findings.items() if key.startswith("plugin_version_changed:")}
    assert len(plugins) == len(fake.plugins) and set(findings) == set(plugins), sorted(findings)
    alerting = plugins["plugin_version_changed:opensearch-alerting"]
    assert (alerting.severity, alerting.classification, alerting.before, alerting.after) == ("info", "expected_upgrade_change", "3.7.0", "3.9.0")
    assert alerting.next_steps == ["opensearch_api_list_plugins()"]


@pytest.mark.unit
def test_plugin_version_without_an_upgrade_is_unknown(fake: FakeOpenSearch) -> None:
    def change() -> None:
        fake.plugins["opensearch-sql"] = "3.7.1"
        del fake.plugins["opensearch-notifications"]

    findings = found(compare(fake, change))
    assert (findings["plugin_version_changed:opensearch-sql"].severity, findings["plugin_version_changed:opensearch-sql"].classification) == ("major", "unknown")
    removed = findings["plugin_removed:opensearch-notifications"]
    assert (removed.severity, removed.classification) == ("major", "regression")


@pytest.mark.unit
def test_retention_and_month_rollover(fake: FakeOpenSearch) -> None:
    findings = found(compare(fake, fake.rollover))
    missing = findings["index_missing:index_horey-2026.10"]
    assert (missing.severity, missing.classification, missing.message) == ("info", "environment_change", "deleted by its ISM retention policy")
    assert findings["index_added:index_horey-2027.01"].classification == "environment_change"
    assert not [key for key in findings if key.startswith(("doc_count_decreased", "daily_histogram"))], "the deleted index's data is not compared"


@pytest.mark.unit
def test_indices_and_cluster(fake: FakeOpenSearch) -> None:
    def change() -> None:
        fake.cluster_status = "yellow"
        fake.indices["index_horey-2026.11"]["health"] = "yellow"
        fake.indices[DECEMBER]["mapping"]["properties"]["value_horey"]["type"] = "keyword"
        fake.indices[DECEMBER]["aliases"] = {}
        fake.settings["persistent"]["cluster"]["routing"]["allocation"]["disk"]["watermark"]["low"] = "80%"
        fake.templates.clear()
        fake.nodes.pop()

    findings = found(compare(fake, change, dataclasses.replace(OPTIONS, allow_yellow_cluster=True)))
    expected = {"cluster_status_worse:cluster", "shards_unassigned:shards", "index_health_worse:index_horey-2026.11",
                f"field_type_changed:{DECEMBER}:value_horey", f"alias_missing:{DECEMBER}:index_horey-current",
                "cluster_setting_changed:cluster.routing.allocation.disk.watermark.low:persistent", "template_missing:template-horey:composable",
                "node_count_changed:nodes"}
    assert expected <= set(findings), sorted(expected - set(findings))
    assert findings[f"field_type_changed:{DECEMBER}:value_horey"].title == f"Index {DECEMBER}: field value_horey long -> keyword"
    assert findings["cluster_status_worse:cluster"].severity == "critical"
    assert findings["cluster_setting_changed:cluster.routing.allocation.disk.watermark.low:persistent"].classification == "unknown"


@pytest.mark.unit
def test_alerting_security_and_dashboards(fake: FakeOpenSearch) -> None:
    def change() -> None:
        fake.monitors["monitor-horey-1"]["enabled"] = False
        del fake.monitors["monitor-horey-3"]
        fake.channels.clear()
        del fake.roles["role-horey-read"]
        fake.role_mappings["role-horey-read"]["users"] = []
        fake.internal_users["user-horey"]["backend_roles"] = []
        fake.saved_objects["global_tenant"].pop(0)
        fake.ism_policies["policy-horey-retention"]["description"] = "retention horey changed"
        fake.indices[DECEMBER]["ism_failed"] = True

    findings = found(compare(fake, change))
    expected = {"monitor_disabled:monitor-horey-1", "monitor_missing:monitor-horey-3", "notification_channel_missing:channel-horey-1",
                "security_role_missing:role-horey-read", "security_mapping_changed:role-horey-read", "security_user_changed:user-horey",
                "saved_object_missing:dashboard-horey-1:dashboard", "ism_policy_changed:policy-horey-retention", f"ism_index_failed:{DECEMBER}:rollover"}
    assert expected == set(findings), sorted(set(findings) ^ expected)
    assert findings["monitor_disabled:monitor-horey-1"].title == "Monitor Monitor Horey 1 (monitor-horey-1) disabled"
    assert findings["notification_channel_missing:channel-horey-1"].severity == "critical"
    assert findings["saved_object_missing:dashboard-horey-1:dashboard"].next_steps == [
        "opensearch_api_list_saved_objects(object_type='dashboard', tenant='global_tenant')"]


@pytest.mark.unit
def test_dry_runs(fake: FakeOpenSearch) -> None:
    def edit(_before: FakeSnapshotView, after: FakeSnapshotView) -> None:
        after.file_documents["alerting/dry_runs/monitor-horey-1.json"]["error"] = "script_exception: horey"
        trigger = next(iter(after.file_documents["alerting/dry_runs/monitor-horey-2.json"]["triggers"].values()))
        trigger["triggered"] = not trigger["triggered"]
        after.file_documents["alerting/dry_runs/monitor-horey-3.json"]["inputs"][0]["total"] -= 1

    findings = found(compare(fake, edit=edit))
    error = findings["monitor_dry_run_error:monitor-horey-1"]
    assert (error.severity, error.message) == ("critical", "script_exception: horey")
    assert error.next_steps[0] == f"opensearch_api_execute_monitor_dry_run(monitor_id='monitor-horey-1', period_end={ANCHOR_MS})"
    assert [key for key in findings if key.startswith("monitor_trigger_changed:monitor-horey-2")]
    replay = findings["monitor_replay_count_changed:monitor-horey-3"]
    assert (replay.severity, replay.classification) == ("major", "unknown"), "fewer hits are not late data"


@pytest.mark.unit
def test_data_late_and_lost_documents(fake: FakeOpenSearch) -> None:
    anchor_day = ANCHOR_MS - ANCHOR_MS % DAY_MS
    closed_day = anchor_day - 3 * DAY_MS

    def change() -> None:
        fake.late_documents[(DECEMBER, anchor_day)] = 100  # spread over the day: about 9 land before the anchor
        fake.late_documents[(DECEMBER, closed_day)] = -10

    tolerant = OpenSearchSnapshotOptions(profile={**PROFILE, "thresholds": {"late_data_tolerance": 0.1}}, kind="engine_upgrade", target_version="3.9")
    findings = found(compare(fake, change, tolerant))
    late = findings[f"daily_histogram_mismatch:{DECEMBER}:2026-12-20"]
    assert (late.severity, late.classification) == ("minor", "environment_change") and late.after > late.before
    lost = findings[f"daily_histogram_mismatch:{DECEMBER}:2026-12-17"]
    assert (lost.severity, lost.classification, lost.before - lost.after) == ("critical", "regression", 10)
    assert lost.next_steps == [f"opensearch_api_count(index='{DECEMBER}', query=None, time_from='{closed_day}', time_to='{closed_day + DAY_MS}', "
                               f"time_field='timestamp_horey')"]
    assert findings[f"doc_count_decreased:{DECEMBER}"].severity == "critical"


@pytest.mark.unit
def test_live_ingestion_and_latency(fake: FakeOpenSearch) -> None:
    def change() -> None:
        fake.now = fake.now.replace(hour=2, minute=7)
        fake.took_ms = 500

    findings = found(compare(fake, change))
    assert findings[f"live_ingestion_stopped:{DECEMBER}"].severity == "critical"
    latency = findings[f"query_latency_regression:{DECEMBER}"]
    assert (latency.before, latency.after, latency.classification) == (5, 500, "unknown")


@pytest.mark.unit
def test_routes(fake: FakeOpenSearch) -> None:
    def change() -> None:
        fake.upgrade("3.9.0")
        fake.permanent_failures["_plugins/_security/api/internalusers"] = (403, {"error": "no permissions"})

    def edit(before: FakeSnapshotView, after: FakeSnapshotView) -> None:
        before.manifest["preflight"] = {"outcomes": {"opensearch.alerting.findings": "passed"}}
        after.manifest["preflight"] = {"outcomes": {"opensearch.alerting.findings": "not_available"}}

    findings = found(compare(fake, change, edit=edit))
    removed = findings["api_removed_by_upgrade:opensearch.alerting.findings"]
    assert (removed.severity, removed.classification) == ("info", "expected_upgrade_change")
    assert findings["preflight_regression_candidate:security/internal_users.json"].classification == "regression"


@pytest.mark.unit
def test_data_windows_must_match(fake: FakeOpenSearch) -> None:
    ctx = compare(fake, after_options=dataclasses.replace(OPTIONS, data_window_days=3))
    assert ctx.warnings == ["The data windows differ (the after snapshot was not anchored at its baseline's anchor): data not compared"]
    assert not [finding for finding in ctx.findings if finding.location.get("section") == "data"]
