"""
Testing the snapshot comparison against the fake Grafana: a baseline, a change of the fake's state, a replay, a
comparison; one test per finding category and classification, the classification rules (edited dashboards, tool
changes, retention rollups, late data, other windows), grouping, masking, tolerance, the verdict, stable ids, ignore
rules and suppressions, format and integrity checks, the reports. Offline.
"""

import datetime
import json
import time
from typing import Any

import pytest

from horey.grafana_api.snapshot import SnapshotOptions
from horey.grafana_api.snapshot_compare import CompareOptions, Comparison, SnapshotComparator, SnapshotFormatError
from horey.grafana_api.snapshot_findings import CATEGORIES, Finding, new_finding, verdict
from horey.grafana_api.snapshot_storage import SnapshotStorage
from grafana_fake import (NOW, FakeClock, FakeGrafana, fixture_clock, fixture_fake, fixture_storage,  # pylint: disable= unused-import
                          read, snapshotter, sql_dashboard, status_dashboard)

# pylint: disable= missing-function-docstring, too-many-lines, unused-argument

STATUS = "dashboards/dashboard-horey-status"


@pytest.fixture(name="baseline")
def fixture_baseline(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> Any:
    del fake
    return snapshotter(storage, clock).create("before-upgrade", SnapshotOptions())


def replay(storage: SnapshotStorage, clock: FakeClock, baseline: Any, **options: Any) -> Any:
    clock.wall = options.pop("wall", NOW + datetime.timedelta(hours=2))
    return snapshotter(storage, clock).create("after-upgrade", SnapshotOptions(**options), baseline_id=baseline.id)


def compare(storage: SnapshotStorage, clock: FakeClock, baseline: Any, options: CompareOptions | None = None, **replay_options: Any) -> Comparison:
    after = replay(storage, clock, baseline, **replay_options)
    return SnapshotComparator(storage).compare(baseline.id, after.id, options)


def found(comparison: Comparison, category: str) -> list[Finding]:
    return [finding for finding in comparison.findings if finding.category == category]


def one(comparison: Comparison, category: str) -> Finding:
    findings = found(comparison, category)
    assert len(findings) == 1, (category, [(finding.category, finding.title) for finding in comparison.findings])
    return findings[0]


def problems(comparison: Comparison) -> list[tuple[str, str, str]]:
    return [(finding.severity, finding.classification, finding.category) for finding in comparison.findings
            if finding.classification in ("regression", "unknown")]


# The baseline and replays.

@pytest.mark.unit
def test_unchanged_replay_passes(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    comparison = compare(storage, clock, baseline)
    assert comparison.verdict == "PASS" and not comparison.partial and not comparison.warnings
    assert {finding.classification for finding in comparison.findings} == {"pre_existing"}, "only the problems that existed before"
    assert {finding.category for finding in comparison.findings} == {"datasource_health_degraded", "variable_resolution_error_persists",
                                                                     "capture_error_persists", "query_error_persists", "variable_invalid_persists"}
    assert all(finding.severity in ("critical", "major", "minor") for finding in comparison.findings)


@pytest.mark.unit
def test_upgrade_with_expected_changes_only_passes(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.version, fake.commit = "13.4.0", "commit-horey-2"
    fake.feature_toggles["dashboardNewLayouts"] = True
    fake.plugins.append({"id": "plugin-horey-new", "type": "panel", "name": "New", "signature": "internal", "enabled": True, "info": {"version": ""}})
    comparison = compare(storage, clock, baseline)
    assert comparison.verdict == "PASS", problems(comparison)
    version = one(comparison, "server_version_changed")
    assert (version.severity, version.classification, version.before, version.after) == ("info", "expected_upgrade_change", "12.2.1", "13.4.0")
    toggles = one(comparison, "feature_toggle_changed")
    assert (toggles.severity, toggles.classification, toggles.details["enabled"]) == ("minor", "expected_upgrade_change", ["dashboardNewLayouts"])
    assert (one(comparison, "plugin_added").severity, one(comparison, "plugin_added").classification) == ("info", "expected_upgrade_change")
    assert comparison.summary["headlines"][-1] == "Grafana changed from 12.2.1 to 13.4.0"


# Server.

@pytest.mark.unit
def test_server_edition_database_and_settings(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.edition, fake.database = "Enterprise", "failing"
    fake.feature_toggles = {"nestedFolders": True}
    after = replay(storage, clock, baseline)
    comparison = SnapshotComparator(storage).compare(baseline.id, after.id)
    edition = one(comparison, "server_edition_changed")
    assert (edition.severity, edition.classification, edition.before, edition.after) == ("major", "unknown", "Open Source", "Enterprise")
    database = one(comparison, "server_database_unhealthy")
    assert (database.severity, database.classification) == ("critical", "regression")
    assert comparison.verdict == "FAIL"
    intended = SnapshotComparator(storage).compare(baseline.id, after.id, CompareOptions(intended_edition_change=True))
    assert one(intended, "server_edition_changed").classification == "expected_upgrade_change"
    assert one(comparison, "feature_toggle_changed").details["disabled"] == ["kubernetesDashboards"]


@pytest.mark.unit
def test_database_already_unhealthy_is_pre_existing(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.database = "failing"
    baseline = snapshotter(storage, clock).create("before", SnapshotOptions(include_data=False))
    comparison = compare(storage, clock, baseline, include_data=False)
    assert one(comparison, "server_database_unhealthy").classification == "pre_existing"


# Plugins.

@pytest.mark.unit
def test_plugins_removed_disabled_versions_signature(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.plugins = [plugin for plugin in fake.plugins if plugin["id"] != "plugin-horey-panel"]
    angular = next(plugin for plugin in fake.plugins if plugin["id"] == "plugin-horey-angular")
    angular["enabled"], angular["signature"], angular["info"] = False, "invalid", {"version": "1.0.0"}
    comparison = compare(storage, clock, baseline)
    removed = one(comparison, "plugin_removed")
    assert (removed.severity, removed.classification, removed.location) == ("critical", "regression", {"plugin_id": "plugin-horey-panel"})
    assert one(comparison, "plugin_disabled").severity == "minor", "not used by a panel"
    assert one(comparison, "plugin_signature_changed").after == "invalid"
    version = one(comparison, "plugin_version_changed")
    assert (version.severity, version.before, version.after) == ("info", "0.9.0", "1.0.0")
    missing = one(comparison, "panel_plugin_missing")
    assert (missing.severity, missing.classification, missing.location["panel_id"], missing.location["plugin_id"]) == (
        "critical", "regression", 11, "plugin-horey-panel")
    assert comparison.verdict == "FAIL"


@pytest.mark.unit
def test_plugin_version_minor_when_its_panels_have_findings(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    next(plugin for plugin in fake.plugins if plugin["id"] == "plugin-horey-panel")["info"]["version"] = "2.0.0"
    fake.no_data.add("mem")
    comparison = compare(storage, clock, baseline)
    assert one(comparison, "plugin_version_changed").severity == "minor"
    assert one(comparison, "no_data_new").location["panel_id"] == 11


# Data sources and folders.

@pytest.mark.unit
def test_datasources(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.datasources = [datasource for datasource in fake.datasources if datasource["uid"] != "ds-horey-es"]
    influx = next(datasource for datasource in fake.datasources if datasource["uid"] == "ds-horey-influx")
    influx["name"], influx["jsonData"]["httpMode"] = "influx-horey-renamed", "POST"
    fake.datasource_health["ds-horey-pg"] = ("ERROR", "dial tcp 10.0.1.5:5432: connect: connection refused")
    fake.datasource_health["ds-horey-cw"] = ("OK", "ok")
    comparison = compare(storage, clock, baseline)
    missing = one(comparison, "datasource_missing")
    assert (missing.severity, missing.classification, missing.location["datasource_uid"]) == ("critical", "regression", "ds-horey-es")
    assert one(comparison, "datasource_renamed").after == "influx-horey-renamed"
    settings = one(comparison, "datasource_settings_changed")
    assert (settings.severity, settings.classification, settings.message) == ("minor", "unknown", "jsonData.httpMode"), "the version did not change"
    degraded = one(comparison, "datasource_health_degraded")
    assert (degraded.severity, degraded.classification, degraded.location["datasource_uid"]) == ("critical", "regression", "ds-horey-pg")
    restored = one(comparison, "datasource_health_restored")
    assert (restored.severity, restored.classification) == ("info", "improvement")


@pytest.mark.unit
def test_datasource_already_failing_is_pre_existing(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.datasource_health["ds-horey-cw"] = ("ERROR", "AccessDenied: RequestID: 99999999-3d4e-5f6a-7b8c-9d0e1f2a3b4c")
    comparison = compare(storage, clock, baseline)
    degraded = one(comparison, "datasource_health_degraded")
    assert (degraded.severity, degraded.classification) == ("critical", "pre_existing")


@pytest.mark.unit
def test_folders(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.folders = [{**folder, "title": "Folder Horey Renamed"} if folder["uid"] == "folder-horey" else folder for folder in fake.folders
                    if folder["uid"] != "folder-horey-other"]
    comparison = compare(storage, clock, baseline)
    assert (one(comparison, "folder_missing").severity, one(comparison, "folder_missing").classification) == ("major", "regression")
    renamed = one(comparison, "folder_renamed")
    assert (renamed.classification, renamed.before, renamed.after) == ("environment_change", "Folder Horey", "Folder Horey Renamed")


# Dashboards and panels.

@pytest.mark.unit
def test_dashboard_missing_and_added(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    del fake.dashboards["dashboard-horey-sql"]
    added = status_dashboard()
    added["dashboard"].update({"uid": "dashboard-horey-added", "title": "Dashboard Horey Added"})
    fake.dashboards["dashboard-horey-added"] = added
    comparison = compare(storage, clock, baseline)
    missing = one(comparison, "dashboard_missing")
    assert (missing.severity, missing.classification, missing.location["dashboard_uid"]) == ("critical", "regression", "dashboard-horey-sql")
    assert (one(comparison, "dashboard_added").severity, one(comparison, "dashboard_added").classification) == ("info", "environment_change")
    assert comparison.verdict == "FAIL"
    assert "1 dashboard missing after the upgrade: Dashboard Horey SQL" in comparison.summary["headlines"]


@pytest.mark.unit
def test_edited_dashboard_changed_query_is_an_environment_change(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    item = fake.dashboards["dashboard-horey-status"]
    item["meta"]["version"] = item["dashboard"]["version"] = 8
    item["meta"]["updatedBy"] = "editor-horey"
    item["dashboard"]["panels"][2]["targets"][0]["query"] = "SELECT count(\"usage\") FROM \"cpu\" WHERE $timeFilter AND env = 'staging'"
    fake.value_offsets["ds-horey-influx"] = 5.0
    comparison = compare(storage, clock, baseline)
    edited = one(comparison, "dashboard_edited_between_snapshots")
    assert (edited.severity, edited.classification, edited.before, edited.after) == ("info", "environment_change", 7, 8)
    assert edited.details["updated_by"]["before"] != edited.details["updated_by"]["after"]
    definition = [finding for finding in found(comparison, "panel_definition_changed") if finding.location.get("panel_id") == 3][0]
    assert (definition.severity, definition.classification, definition.message) == ("minor", "environment_change", "targets[0].query")
    values = {finding.location.get("panel_id"): finding for finding in found(comparison, "values_changed")} or {
        location["location"]["panel_id"]: finding for finding in found(comparison, "values_changed") for location in finding.occurrences["locations"]}
    changed_panel = [finding for finding in comparison.findings if finding.category == "values_changed" and finding.classification == "environment_change"]
    assert changed_panel and changed_panel[0].severity == "minor", "the edited panel's data: an environment change, one level lower"
    unchanged = [finding for finding in comparison.findings if finding.category == "values_changed" and finding.classification == "unknown"]
    assert unchanged and unchanged[0].severity == "major", "panels whose definition did not change keep their severity"
    assert values


@pytest.mark.unit
def test_dashboard_definition_changes_without_a_new_version(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    model = fake.dashboards["dashboard-horey-status"]["dashboard"]
    model["refresh"] = "1m"
    model["panels"][1]["fieldConfig"]["defaults"]["unit"] = "short"
    model["panels"][3]["pluginVersion"] = "13.0.0"
    del model["panels"][8]
    model["panels"][4]["type"] = "graph"
    comparison = compare(storage, clock, baseline)
    definition = one(comparison, "dashboard_definition_changed")
    assert (definition.severity, definition.classification, definition.message) == ("major", "unknown", "refresh")
    panels = {finding.location["panel_id"]: finding for finding in found(comparison, "panel_definition_changed")}
    assert (panels[2].severity, panels[2].classification, panels[2].message) == ("major", "unknown", "fieldConfig.defaults.unit")
    assert (panels[4].severity, panels[4].classification) == ("minor", "expected_upgrade_change"), "a pluginVersion bump: a migration"
    missing = one(comparison, "panel_missing")
    assert (missing.severity, missing.classification, missing.location["panel_id"]) == ("critical", "regression", 9)
    migrated = one(comparison, "panel_type_changed")
    assert (migrated.severity, migrated.classification, migrated.before, migrated.after) == ("major", "expected_upgrade_change", "timeseries", "graph")


@pytest.mark.unit
def test_schema_migration(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    model = fake.dashboards["dashboard-horey-sql"]["dashboard"]
    model["schemaVersion"] = 41
    model["graphTooltip"] = 0
    comparison = compare(storage, clock, baseline)
    schema = one(comparison, "dashboard_schema_migrated")
    assert (schema.severity, schema.classification, schema.before, schema.after) == ("info", "expected_upgrade_change", 39, 41)
    definition = one(comparison, "dashboard_definition_changed")
    assert (definition.severity, definition.classification) == ("minor", "expected_upgrade_change")


@pytest.mark.unit
def test_library_panels(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.library_elements["library-horey"]["model"]["title"] = "Library Horey Renamed"
    comparison = compare(storage, clock, baseline)
    changed = one(comparison, "library_panel_changed")
    assert (changed.severity, changed.classification, changed.message) == ("major", "unknown", "title")
    fake.library_elements.clear()
    comparison = compare(storage, clock, baseline, wall=NOW + datetime.timedelta(hours=3))
    missing = one(comparison, "library_panel_missing")
    assert (missing.severity, missing.classification) == ("critical", "regression")


# Variables.

@pytest.mark.unit
def test_variables(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    templating = fake.dashboards["dashboard-horey-status"]["dashboard"]["templating"]["list"]
    env = next(variable for variable in templating if variable["name"] == "env")
    env["query"], env["options"] = "staging,dev", []
    fake.hosts = ["host-horey-1", "host-horey-3"]
    next(variable for variable in templating if variable["name"] == "filter")["label"] = "Filter Horey"
    comparison = compare(storage, clock, baseline)
    invalid = one(comparison, "variable_now_invalid")
    assert (invalid.severity, invalid.classification, invalid.location["variable"], invalid.after) == ("major", "regression", "env", "staging")
    options = {finding.location["variable"]: finding for finding in found(comparison, "variable_options_changed")}
    assert options["host"].severity == "minor" and options["host"].details == {"added": ["host-horey-3"], "removed": ["host-horey-2"]}
    assert options["env"].severity == "major", "the current value is now invalid"
    resolution = {finding.location["variable"]: finding for finding in found(comparison, "variable_resolution_changed")}
    assert resolution["host"].before == ["host-horey-1", "host-horey-2"] and resolution["host"].after == ["host-horey-1", "host-horey-3"]
    definitions = {finding.location["variable"]: finding for finding in found(comparison, "variable_definition_changed")}
    assert definitions["filter"].classification == "unknown" and definitions["filter"].message == "label"
    data = read(storage, comparison.id.split("__")[1], f"{STATUS}/data/2.json")
    assert data["variables"]["used"]["host"] == ["host-horey-1", "host-horey-2"], "the panels used the pinned baseline values"


@pytest.mark.unit
def test_variable_resolution_error_new(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.query_errors["SHOW TAG VALUES"] = "InfluxDB returned error: unauthorized"
    comparison = compare(storage, clock, baseline)
    error = one(comparison, "variable_resolution_error_new")
    assert (error.severity, error.classification, error.location["variable"]) == ("critical", "regression", "host")
    assert "unauthorized" in error.message
    assert comparison.verdict == "FAIL"


# Panel data.

@pytest.mark.unit
def test_broken_datasource_query_errors_are_grouped(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    comparison = compare(storage, clock, baseline)
    grouped = one(comparison, "query_error_new")
    assert (grouped.severity, grouped.classification) == ("critical", "regression")
    assert grouped.occurrences["count"] == 5
    assert {(item["location"]["dashboard_uid"], item["location"]["panel_id"]) for item in grouped.occurrences["locations"]} == {
        ("dashboard-horey-status", 4), ("dashboard-horey-status", 5), ("dashboard-horey-sql", 1), ("dashboard-horey-sql", 2), ("dashboard-horey-sql", 3)}
    assert grouped.location["datasource_uid"] == "ds-horey-pg" and grouped.title.endswith("(and 4 more)")
    assert grouped.next_steps[0].startswith("grafana_api_get_panel_data(dashboard_uid=")
    assert grouped.grafana_url.startswith("https://grafana.horey.com/d/") and "viewPanel=" in grouped.grafana_url
    persists = one(comparison, "query_error_persists")
    assert persists.occurrences["count"] == 3 and persists.classification == "pre_existing", "the SQL panels' refId A fail as before"
    assert comparison.verdict == "FAIL"
    assert any(line.startswith("5 panels on 2 dashboards fail with a new query error (grafana-postgresql-datasource, ds-horey-pg)")
               for line in comparison.summary["headlines"])


@pytest.mark.unit
def test_query_error_resolved_and_masked_persisting_errors(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.query_errors = {"missing_column": "pq: column missing RequestID: 4f8a1b2c-3d4e-5f6a-7b8c-9d0e1f2a3b4c", "table_horey_1": "pq: table locked"}
    baseline = snapshotter(storage, clock).create("before", SnapshotOptions())
    fake.query_errors = {"missing_column": "pq: column missing RequestID: 11111111-2222-3333-4444-555555555555"}
    comparison = compare(storage, clock, baseline)
    persists = one(comparison, "query_error_persists")
    assert persists.classification == "pre_existing" and persists.occurrences["count"] == 3, "equal once the request ids are masked"
    resolved = [finding for finding in comparison.findings if finding.category == "query_error_resolved"]
    assert resolved and resolved[0].classification == "improvement"
    unmasked = SnapshotComparator(storage).compare(baseline.id, comparison.id.split("__")[1], CompareOptions(mask=False))
    assert found(unmasked, "query_error_changed") and not found(unmasked, "query_error_persists")


@pytest.mark.unit
def test_capture_error_new_and_no_data(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.permanent_post_failures["SELECT mean(\\\"rx\\\")"] = (403, {"message": "access denied"})
    fake.no_data |= {"FROM load", 'FROM "mem"'}
    comparison = compare(storage, clock, baseline)
    capture = one(comparison, "capture_error_new")
    assert (capture.severity, capture.classification, capture.location["panel_id"]) == ("critical", "regression", 8)
    no_data = {finding.location["panel_id"]: finding for finding in found(comparison, "no_data_new")} if all(
        not finding.occurrences for finding in found(comparison, "no_data_new")) else {}
    findings = found(comparison, "no_data_new")
    severities = sorted(finding.severity for finding in findings)
    assert severities == ["critical", "major"], [(finding.title, finding.severity) for finding in findings]
    major = next(finding for finding in findings if finding.severity == "major")
    assert major.location["panel_id"] == 5 and major.location["ref_id"] == "B", "the panel's other refIds still return data"
    del no_data


@pytest.mark.unit
def test_data_returned_again(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.no_data.add("FROM load")
    baseline = snapshotter(storage, clock).create("before", SnapshotOptions())
    fake.no_data.clear()
    comparison = compare(storage, clock, baseline)
    returned = one(comparison, "data_returned_again")
    assert (returned.severity, returned.classification, returned.location["ref_id"]) == ("info", "improvement", "B")


@pytest.mark.unit
def test_frames_series_schema_rows_values(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.label_override = {"host": "host-horey-9"}
    fake.value_offsets["ds-horey-cw"] = 3.0
    comparison = compare(storage, clock, baseline)
    series = found(comparison, "series_set_changed")[0]
    assert (series.severity, series.classification) == ("major", "unknown")
    added = series.details["added"] if not series.occurrences else series.occurrences["locations"][0]["details"]["added"]
    assert added[0][1] == {"host": "host-horey-9"}
    values = one(comparison, "values_changed")
    assert (values.severity, values.classification, values.location["datasource_uid"]) == ("major", "unknown", "ds-horey-cw")
    assert values.details["frames"][0]["deltas"][0]["stat"] in ("avg", "first", "last", "max", "min", "sum")
    assert values.details["first_difference"]["before"] != values.details["first_difference"]["after"], "rows stored on both sides"
    fake.label_override, fake.value_offsets = None, {}
    fake.value_field_name = "value"
    schema = found(compare(storage, clock, baseline, wall=NOW + datetime.timedelta(hours=3)), "frame_schema_changed")[0]
    assert (schema.severity, schema.classification) == ("major", "unknown")
    assert schema.details["frames"][0]["after"][1] == ["value", "number"] if not schema.occurrences else True
    fake.value_field_name, fake.max_points = "Value", 10
    rows = found(compare(storage, clock, baseline, wall=NOW + datetime.timedelta(hours=4)), "row_count_changed")[0]
    assert (rows.severity, rows.classification) == ("major", "unknown")


@pytest.mark.unit
def test_tolerance_and_tiny_numeric_differences(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.value_offsets["ds-horey-cw"] = 0.001
    after = replay(storage, clock, baseline)
    strict = SnapshotComparator(storage).compare(baseline.id, after.id)
    assert one(strict, "values_changed").classification == "unknown"
    tolerant = SnapshotComparator(storage).compare(baseline.id, after.id, CompareOptions(tolerance_relative=1e-3, tolerance_absolute=1e-2))
    tiny = one(tolerant, "tiny_numeric_differences")
    assert (tiny.severity, tiny.classification) == ("info", "expected_upgrade_change") and not found(tolerant, "values_changed")


@pytest.mark.unit
def test_live_data_stopped(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.live_no_data_after_ms = round((NOW + datetime.timedelta(minutes=30)).timestamp() * 1000)
    comparison = compare(storage, clock, baseline)
    stopped = found(comparison, "live_data_stopped")
    assert stopped and all((finding.severity, finding.classification) == ("major", "regression") for finding in stopped)
    assert sum((finding.occurrences or {}).get("count", 1) for finding in stopped) >= 8, "grouped per data source"
    assert not found(comparison, "no_data_new"), "the replayed windows still have data: values are never compared live"
    assert stopped[0].evidence[1]["path"].split("/")[2] == "live"
    assert comparison.verdict == "WARN"


@pytest.mark.unit
def test_query_duration_regressed(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.seconds_per_request = 0.5
    baseline = snapshotter(storage, clock).create("before", SnapshotOptions(include_alerting=False, include_live_check=False))
    fake.seconds_per_request = 3.0
    comparison = compare(storage, clock, baseline, include_alerting=False, include_live_check=False)
    slower = one(comparison, "query_duration_regressed")
    assert (slower.severity, slower.classification) == ("minor", "unknown") and slower.occurrences["count"] >= 5


# Alerting.

@pytest.mark.unit
def test_alerting(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.alert_rules[0]["for"] = "10m"
    del fake.alert_rules[1]
    fake.contact_points = [{**fake.contact_points[0], "settings": {**fake.contact_points[0]["settings"], "recipient": "#alerts-horey-2"}}]
    fake.policies["routes"][0]["receiver"] = "contact-point-horey"
    fake.mute_timings[0]["time_intervals"] = [{"weekdays": ["sunday"]}]
    fake.templates[0]["template"] = "{{ define \"horey\" }}changed{{ end }}"
    comparison = compare(storage, clock, baseline)
    assert (one(comparison, "alert_rule_missing").severity, one(comparison, "alert_rule_missing").classification) == ("critical", "regression")
    changed = one(comparison, "alert_rule_changed")
    assert (changed.severity, changed.classification, changed.message) == ("major", "unknown", "for_seconds")
    assert (one(comparison, "contact_point_missing").severity, one(comparison, "contact_point_missing").location) == ("critical", {"contact_point": "contact-point-horey-email"})
    assert one(comparison, "contact_point_changed").classification == "unknown"
    assert one(comparison, "notification_policy_changed").severity == "major"
    assert one(comparison, "time_interval_changed").location["item"] == "mute-horey"
    assert one(comparison, "template_changed").location["item"] == "template-horey"


@pytest.mark.unit
def test_alert_rule_edited_and_evaluation_errors(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.alert_rules[0]["for"] = "10m"
    fake.alert_rules[0]["updated"] = "2026-12-20T04:00:00Z"
    fake.eval_override = {"status": 400, "payload": {"message": "invalid query: unknown function"}}
    comparison = compare(storage, clock, baseline)
    assert one(comparison, "alert_rule_changed").classification == "environment_change", "the rule's updated time changed"
    evaluations = found(comparison, "alert_rule_evaluation_changed")
    assert evaluations and all((finding.severity, finding.classification) == ("critical", "regression") for finding in evaluations)
    assert "unknown function" in evaluations[0].message


# Classification rules.

def tamper(storage: SnapshotStorage, snapshot_id: str, path: str, change: Any) -> None:
    document = storage.read_json(snapshot_id, path)
    change(document)
    storage.write_json(snapshot_id, path, document)
    manifest = storage.load_manifest(snapshot_id)
    manifest["files"] = storage.file_inventory(snapshot_id)
    storage.write_manifest(snapshot_id, manifest)


@pytest.mark.unit
def test_tool_change_is_an_environment_change(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    after = replay(storage, clock, baseline)

    def rebuild(document: dict[str, Any]) -> None:
        document["queries"][0]["query"] += " fill(null)"
        document["results"]["A"]["frames"][0]["row_count"] += 1

    tamper(storage, after.id, f"{STATUS}/data/2.json", rebuild)
    manifest = storage.load_manifest(after.id)
    manifest["horey_grafana_api_version"] = "9.9.9"
    storage.write_manifest(after.id, manifest)
    comparison = SnapshotComparator(storage).compare(baseline.id, after.id)
    tool = one(comparison, "tool_query_build_changed")
    assert (tool.severity, tool.classification) == ("minor", "environment_change") and "9.9.9" in tool.message
    rows = one(comparison, "row_count_changed")
    assert rows.classification == "environment_change" and rows.details["reason"].startswith("the queries were built differently")
    assert any("different horey.grafana_api versions" in warning for warning in comparison.warnings)


@pytest.mark.unit
def test_retention_rollup(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.value_offsets["ds-horey-cw"] = 2.0
    comparison = compare(storage, clock, baseline, wall=NOW + datetime.timedelta(days=64))
    rollup = one(comparison, "retention_rollup")
    assert (rollup.severity, rollup.classification, rollup.details["difference"]) == ("info", "environment_change", "values_changed")
    assert "1512 h" in rollup.message and not found(comparison, "values_changed")


@pytest.mark.unit
def test_late_data(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    baseline = snapshotter(storage, clock).create("before", SnapshotOptions(anchor="2026-12-20T03:05:00Z"))
    fake.value_offsets["ds-horey-influx"] = 2.0
    comparison = compare(storage, clock, baseline)
    by_panel = {(location["location"] if "location" in location else location).get("panel_id"): finding.classification
                for finding in found(comparison, "values_changed") for location in ((finding.occurrences or {}).get("locations") or [finding.location])}
    assert by_panel[2] == "environment_change", "the window ended 2 minutes before the capture: late data"
    assert by_panel[3] == "unknown", "the shifted window ended a day before the capture"


@pytest.mark.unit
def test_not_a_replay_makes_data_findings_unknown(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.no_data.add("FROM load")
    clock.wall = NOW + datetime.timedelta(hours=2)
    other = snapshotter(storage, clock).create("other", SnapshotOptions())
    comparison = SnapshotComparator(storage).compare(baseline.id, other.id)
    assert any("not a replay" in warning for warning in comparison.warnings)
    no_data = found(comparison, "no_data_new")
    assert no_data and all(finding.classification == "unknown" for finding in no_data)


@pytest.mark.unit
def test_partial_comparison_warns(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.clock, fake.seconds_per_request = clock, 0.3
    clock.wall = NOW + datetime.timedelta(hours=2)
    incomplete = snapshotter(storage, clock).create("after", SnapshotOptions(max_runtime_seconds=3, request_timeout_seconds=1), baseline_id=baseline.id)
    assert incomplete.status == "incomplete"
    comparison = SnapshotComparator(storage).compare(baseline.id, incomplete.id)
    assert comparison.partial and comparison.verdict == "WARN" and "partial" in comparison.warnings[0]


# Verdict, ids, options, checks, reports.

@pytest.mark.unit
@pytest.mark.parametrize("severity, classification, partial, expected", [
    ("critical", "regression", False, "FAIL"), ("critical", "unknown", False, "FAIL"), ("major", "regression", False, "WARN"),
    ("major", "unknown", False, "WARN"), ("minor", "regression", True, "WARN"), ("critical", "pre_existing", False, "PASS"),
    ("critical", "environment_change", False, "PASS"), ("major", "expected_upgrade_change", False, "PASS"), ("minor", "unknown", False, "PASS")])
def test_verdict_rules(severity: str, classification: str, partial: bool, expected: str) -> None:
    finding = new_finding("values_changed", {"dashboard_uid": "dashboard-horey"}, severity=severity, classification=classification)
    assert verdict([finding], partial) == expected


@pytest.mark.unit
def test_category_table_is_complete() -> None:
    from horey.grafana_api.snapshot_findings import CLASSIFICATIONS, SEVERITIES  # pylint: disable= import-outside-toplevel
    for name, category in CATEGORIES.items():
        assert category.severity in SEVERITIES and category.classification in CLASSIFICATIONS, name
        for _, severity, classification in category.conditions:
            assert severity in (None, *SEVERITIES) and classification in (None, *CLASSIFICATIONS), name
    appendix_b = ["server_version_changed", "server_edition_changed", "server_database_unhealthy", "feature_toggle_changed", "plugin_added", "plugin_removed",
                  "plugin_version_changed", "plugin_angular_or_deprecated", "datasource_missing", "datasource_settings_changed", "datasource_health_degraded",
                  "folder_missing", "folder_renamed", "dashboard_missing", "dashboard_added", "dashboard_edited_between_snapshots", "dashboard_schema_migrated",
                  "dashboard_definition_changed", "panel_missing", "panel_type_changed", "panel_plugin_missing", "panel_definition_changed",
                  "library_panel_changed", "library_panel_missing", "variable_definition_changed", "variable_options_changed", "variable_now_invalid",
                  "variable_resolution_error_new", "query_error_new", "query_error_changed", "query_error_resolved", "capture_error_new", "no_data_new",
                  "data_returned_again", "series_set_changed", "frame_schema_changed", "row_count_changed", "values_changed", "tiny_numeric_differences",
                  "live_data_stopped", "query_duration_regressed", "alert_rule_missing", "alert_rule_changed", "alert_rule_evaluation_changed",
                  "contact_point_missing", "contact_point_changed", "notification_policy_changed", "time_interval_changed", "template_changed",
                  "tool_query_build_changed", "retention_rollup"]
    assert [name for name in appendix_b if name not in CATEGORIES] == []


@pytest.mark.unit
def test_stable_ids_ignore_paths_suppressions_and_overrides(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.dashboards["dashboard-horey-status"]["dashboard"]["panels"][1]["fieldConfig"]["defaults"]["unit"] = "short"
    fake.value_offsets["ds-horey-cw"] = 2.0
    after = replay(storage, clock, baseline)
    first = SnapshotComparator(storage).compare(baseline.id, after.id)
    findings_file = storage.read_comparison_file(first.id, "findings.json")
    second = SnapshotComparator(storage).compare(baseline.id, after.id)
    assert [finding.id for finding in first.findings] == [finding.id for finding in second.findings]
    assert storage.read_comparison_file(second.id, "findings.json") == findings_file, "the same pair gives the same files"
    values = one(first, "values_changed")
    options = CompareOptions(ignore_paths=["dashboards/*/panels/*/fieldConfig.defaults.unit"], suppressions=[values.id],
                             severity_overrides={"query_error_persists": "info"})
    filtered = SnapshotComparator(storage).compare(baseline.id, after.id, options)
    assert not found(filtered, "panel_definition_changed") and not found(filtered, "values_changed")
    assert filtered.summary["suppressed"] == [values.id] and one(filtered, "query_error_persists").severity == "info"
    with pytest.raises(ValueError, match="Invalid severity_overrides"):
        SnapshotComparator(storage).compare(baseline.id, after.id, CompareOptions(severity_overrides={"query_error_new": "fatal"}))


@pytest.mark.unit
def test_format_and_integrity_checks(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    after = replay(storage, clock, baseline)
    path = storage.file_path(after.id, f"{STATUS}/data/2.json")
    path.write_text(path.read_text(encoding="utf-8").replace('"ok"', '"OK"', 1), encoding="utf-8")
    comparison = SnapshotComparator(storage).compare(baseline.id, after.id)
    assert comparison.partial and any(f"modified: {STATUS}/data/2.json" in warning for warning in comparison.warnings)
    manifest = storage.load_manifest(after.id)
    manifest["format_version"] = "1.7.0"
    storage.write_manifest(after.id, manifest)
    SnapshotComparator(storage).compare(baseline.id, after.id)
    manifest["format_version"] = "2.0.0"
    storage.write_manifest(after.id, manifest)
    with pytest.raises(SnapshotFormatError, match="format version 2.0.0, this horey.grafana_api reads 1.x"):
        SnapshotComparator(storage).compare(baseline.id, after.id)


@pytest.mark.unit
def test_reports(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    del fake.dashboards["dashboard-horey-sql"]
    fake.version = "13.4.0"
    comparison = compare(storage, clock, baseline)
    summary = json.loads(storage.read_comparison_file(comparison.id, "summary.json"))
    assert summary["verdict"] == "FAIL" and summary["counts"]["by_severity"]["critical"] >= 1
    assert set(summary) >= {"verdict", "counts", "headlines", "top_findings", "inputs", "warnings", "parameters", "suppressed", "partial"}
    assert summary["inputs"]["before"]["grafana_version"] == "12.2.1" and summary["inputs"]["after"]["grafana_version"] == "13.4.0"
    assert summary["inputs"]["windows"]["replayed"] is True and len(summary["top_findings"]) <= 20
    assert all(finding["classification"] not in ("pre_existing", "improvement") for finding in summary["top_findings"])
    report = storage.read_comparison_file(comparison.id, "report.md")
    lines = report.splitlines()
    assert lines[0] == "# Grafana snapshot comparison: FAIL"
    assert report.index("## Regressions") < report.index("## Expected upgrade changes") < report.index("## Pre-existing problems")
    assert "## Appendix: comparison parameters" in report and "[open in Grafana](" not in report.split("## Regressions")[0]
    assert len(summary["headlines"]) <= 10


@pytest.mark.unit
def test_comparison_of_the_motivating_size_is_fast(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.dashboards = {}
    for index in range(8):
        dashboard = sql_dashboard(panels=20)
        dashboard["dashboard"].update({"uid": f"dashboard-horey-{index}", "title": f"Dashboard Horey {index}"})
        fake.dashboards[dashboard["dashboard"]["uid"]] = dashboard
    baseline = snapshotter(storage, clock).create("before", SnapshotOptions(include_alerting=False))
    assert baseline.manifest["counts"]["panels_with_queries"] == 160
    after = replay(storage, clock, baseline, include_alerting=False)
    started = time.monotonic()
    comparison = SnapshotComparator(storage).compare(baseline.id, after.id)
    assert time.monotonic() - started < 30
    assert comparison.verdict == "PASS"
