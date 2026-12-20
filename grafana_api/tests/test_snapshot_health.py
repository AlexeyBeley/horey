"""
Testing the single-snapshot health check against the fake Grafana: the problems that exist now and the upgrade risks,
grouped, classification current_state; and the Grafana version requirement checks of plugins. Offline.
"""

from typing import Any

import pytest

from horey.grafana_api.snapshot import SnapshotOptions
from horey.grafana_api.snapshot_findings import Finding, filter_findings
from horey.grafana_api.snapshot_health import health_check, version_satisfies
from horey.grafana_api.snapshot_storage import SnapshotStorage
from grafana_fake import FakeClock, FakeGrafana, fixture_clock, fixture_fake, fixture_storage, snapshotter  # pylint: disable= unused-import

# pylint: disable= missing-function-docstring, unused-argument


def by_category(findings: list[Finding]) -> dict[str, list[Finding]]:
    ret: dict[str, list[Finding]] = {}
    for finding in findings:
        ret.setdefault(finding.category, []).append(finding)
    return ret


def locations(findings: list[Finding], key: str) -> set[Any]:
    """The values of a location key over findings and their occurrences."""
    return {occurrence["location"].get(key) for finding in findings for occurrence in (finding.occurrences or {}).get("locations") or []} | {
        finding.location.get(key) for finding in findings if not finding.occurrences}


@pytest.fixture(name="snapshot")
def fixture_snapshot(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> Any:
    status = fake.dashboards["dashboard-horey-status"]["dashboard"]
    status["panels"].append({"id": 30, "type": "graph", "title": "Old graph", "datasource": {"uid": "ds-horey-gone", "type": "influxdb"},
                             "targets": [{"refId": "A", "query": "SELECT 1"}]})
    status["panels"].append({"id": 31, "type": "plugin-horey-missing", "title": "Missing plugin", "options": {}})
    status["panels"].append({"id": 32, "type": "timeseries", "title": "Broken library", "libraryPanel": {"uid": "library-horey-gone", "name": "Gone"}})
    fake.no_data.add("FROM \"net\"")
    return snapshotter(storage, clock).create("before-upgrade", SnapshotOptions())


@pytest.mark.unit
def test_problems_that_exist_now(storage: SnapshotStorage, snapshot: Any) -> None:
    findings = health_check(storage, snapshot.id)
    assert all(finding.classification == "current_state" for finding in findings)
    categories = by_category(findings)
    unhealthy = categories["datasource_unhealthy"][0]
    assert (unhealthy.severity, unhealthy.location["datasource_uid"], unhealthy.message) == ("critical", "ds-horey-cw", "AccessDenied: RequestID: <masked>")
    query_errors = categories["panel_query_error"]
    assert len(query_errors) == 1 and query_errors[0].occurrences["count"] == 3, "the same error on 3 panels is one finding"
    assert query_errors[0].location["dashboard_uid"] == "dashboard-horey-sql" and query_errors[0].location["ref_id"] == "A"
    assert query_errors[0].message == 'pq: column "missing_column" does not exist (SQLSTATE 42703)'
    assert query_errors[0].next_steps[0].startswith("grafana_api_get_panel_data(dashboard_uid='dashboard-horey-sql', panel_id=")
    assert {3, 30} <= locations(categories["panel_capture_error"], "panel_id"), "the unresolvable variable and the missing data source"
    no_data = categories["panel_no_data"][0]
    assert no_data.location["panel_id"] == 8 and no_data.severity == "minor"
    assert locations(categories["variable_invalid"], "variable") == {"region", "service"}
    assert categories["variable_options_error"][0].location["variable"] == "index"
    assert categories["dashboard_missing_datasource"][0].location["datasource_uid"] == "ds-horey-gone"
    assert categories["dashboard_missing_plugin"][0].location["plugin_id"] == "plugin-horey-missing"
    assert categories["library_panel_load_error"][0].location["library_panel_uid"] == "library-horey-gone"
    assert categories["alert_rule_error_state"][0].location["alert_rule_uid"] == "rule-horey-sql"
    assert categories["contact_point_reference_missing"][0].location == {"contact_point": "contact-point-horey-gone", "item": "notification policy tree user-defined"}
    severities = [("critical", "major", "minor", "info").index(finding.severity) for finding in findings]
    assert severities == sorted(severities), "most severe first"


@pytest.mark.unit
def test_upgrade_risks(storage: SnapshotStorage, snapshot: Any) -> None:
    categories = by_category(health_check(storage, snapshot.id, target_version="13.4.0"))
    migrated = categories["panel_type_auto_migrated"][0]
    assert (migrated.location["plugin_id"], migrated.details["migrates_to"], migrated.severity) == ("graph", "timeseries", "minor")
    angular = categories["plugin_angular_or_deprecated"][0]
    assert (angular.location["plugin_id"], angular.severity) == ("plugin-horey-angular", "minor"), "not used by a panel"
    assert categories["plugin_unsigned"][0].location["plugin_id"] == "plugin-horey-angular"
    assert categories["dashboard_old_schema"][0].location["dashboard_uid"] == "dashboard-horey-cw" and categories["dashboard_old_schema"][0].before == 30
    incompatible = categories["plugin_incompatible"][0]
    assert (incompatible.location["plugin_id"], incompatible.before, incompatible.after) == ("plugin-horey-panel", ">=10.0.0 <13.0.0", "13.4.0")
    assert "plugin_incompatible" not in by_category(health_check(storage, snapshot.id, target_version="12.4.0"))


@pytest.mark.unit
def test_health_files_and_filters(storage: SnapshotStorage, snapshot: Any) -> None:
    stored = storage.read_json(snapshot.id, "health/findings.json")["findings"]
    computed = health_check(storage, snapshot.id)
    assert [item["id"] for item in stored] == [finding.id for finding in computed], "health_check is deterministic"
    report = storage.read_text(snapshot.id, "health/report.md")
    assert report.startswith(f"# Grafana snapshot health: {snapshot.id}") and "## Upgrade risks" in report
    assert snapshot.manifest["health_summary"]["critical"] == 1
    majors = filter_findings(computed, "major")
    assert majors and all(finding.severity in ("critical", "major") for finding in majors)
    assert all(finding.location.get("dashboard_uid") == "dashboard-horey-sql" or any(
        occurrence["location"].get("dashboard_uid") == "dashboard-horey-sql" for occurrence in (finding.occurrences or {}).get("locations") or [])
        for finding in filter_findings(computed, "info", dashboard_uid="dashboard-horey-sql"))
    with pytest.raises(ValueError, match="min_severity must be one of"):
        filter_findings(computed, "fatal")
    with pytest.raises(ValueError, match="Unknown categories"):
        filter_findings(computed, "info", categories=["horey"])


@pytest.mark.unit
def test_incomplete_snapshot_health(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.seconds_per_request = 0.5
    snapshot = snapshotter(storage, clock).create("before", SnapshotOptions(max_runtime_seconds=3, request_timeout_seconds=1))
    assert snapshot.status == "incomplete"
    assert by_category(health_check(storage, snapshot.id))["snapshot_incomplete"][0].message == "incomplete"


@pytest.mark.unit
@pytest.mark.parametrize("version, requirement, expected", [
    ("13.4.0", ">=10.0.0", True), ("13.4.0", ">=10.0.0 <13.0.0", False), ("12.2.1", ">=10.0.0 <13.0.0", True), ("13.4.0", "^13.0.0", True),
    ("14.0.0", "^13.0.0", False), ("12.2.1", "~12.2.0", True), ("12.3.0", "~12.2.0", False), ("12.2.1", "12.x", True), ("13.0.0", "12.x", False),
    ("13.4.0", ">=9.0.0 <10.0.0 || >=13.0.0", True), ("13.4.0", "horey", None), ("13.4.0-pre", ">=13.0.0", True)])
def test_version_satisfies(version: str, requirement: str, expected: bool | None) -> None:
    assert version_satisfies(version, requirement) is expected
