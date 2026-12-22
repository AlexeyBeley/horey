"""
Testing snapshot creation against the fake Grafana (grafana_fake): what is captured and how (layout, counts, API
fallbacks per Grafana version, read-only requests), determinism, the bounded resumable calls, error capture and
retries, secrets, retention, locks, pre-flight checks and the replay of a baseline. Offline.
"""

import dataclasses
import gzip
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any

import pytest
import requests
from grafana_fake import (ANCHOR_MS, NOW, SECRETS, FakeClock, FakeGrafana, fixture_clock, fixture_fake, fixture_storage,  # pylint: disable= unused-import
                          make_api, read, snapshotter, status_dashboard, without_timing)

from horey.grafana_api import snapshot_provider as provider_module
from horey.grafana_api.snapshot import (FORMAT_VERSION, TESTED_GRAFANA_VERSIONS, PreflightError, SnapshotClock, SnapshotError, SnapshotOptions,
                                        snapshot_from_storage)
from horey.grafana_api.snapshot_compare import SnapshotComparator
from horey.grafana_api.snapshot_storage import GRAFANA_STORAGE_SETTINGS, SNAPSHOT_ID_REGEX, SnapshotLockedError, SnapshotNotFoundError, SnapshotStorage

# pylint: disable= missing-function-docstring, too-many-lines, unused-argument

CONFIGURATION = "grafana_api_configuration.json"
STATUS = "dashboards/dashboard-horey-status"
CW = "dashboards/dashboard-horey-cw"
SQL = "dashboards/dashboard-horey-sql"


def create(storage: SnapshotStorage, clock: FakeClock, label: str = "before-upgrade", **options: Any) -> Any:
    baseline_id = options.pop("baseline_id", None)
    return snapshotter(storage, clock).create(label, SnapshotOptions(**options), baseline_id=baseline_id)


def all_text(path: Path) -> str:
    texts = []
    for file_path in sorted(path.rglob("*")):
        if file_path.is_file():
            data = file_path.read_bytes()
            texts.append((gzip.decompress(data) if file_path.suffix == ".gz" else data).decode("utf-8", errors="replace"))
    return "\n".join(texts)


# What is captured.

@pytest.mark.unit
def test_snapshot_is_complete_with_the_expected_layout_and_counts(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock, context={"image_tag": "tag-horey"})
    manifest = snapshot.manifest
    assert snapshot.status == "complete" and SNAPSHOT_ID_REGEX.fullmatch(snapshot.id) and snapshot.id.startswith("20261220T030700Z-before-upgrade-")
    assert manifest["format_version"] == FORMAT_VERSION and manifest["label"] == "before-upgrade"
    assert (manifest["configuration_name"], manifest["server_host"], manifest["server_key"]) == (
        CONFIGURATION, "grafana.horey.com", "https://grafana.horey.com:443|default")
    assert manifest["context"] == {"image_tag": "tag-horey"} and manifest["anchor"] == "2026-12-20T02:05:00Z" and manifest["anchor_ms"] == ANCHOR_MS
    assert manifest["grafana"] == {"version": "12.2.1", "commit": "commit-horey-1", "edition": "Open Source", "database": "ok"}
    assert manifest["counts"] == {"dashboards": 3, "dashboards_missing": 0, "panels": 17, "panels_with_queries": 14, "targets": 19, "variables": 11,
                                  "datasources": 4, "folders": 3, "library_panels": 1, "plugins": 11, "alert_rules": 2}
    assert all(manifest["options"][key] == value for key, value in {"include_data": True, "include_alerting": True, "include_live_check": True,
                                                                    "store_rows": True, "max_data_points": 1000, "concurrency": 4,
                                                                    "concurrency_per_datasource": 2}.items())
    assert manifest["horey_grafana_api_version"] and manifest["preflight"]["identity"].startswith("user:")
    for path in ["server/health.json", "server/build_info.json", "server/settings.json", "server/feature_toggles.json", "server/plugins.json",
                 "datasources/list.json", "datasources/ds-horey-influx/health.json", "folders.json", "dashboards/list.json", f"{STATUS}/model.json",
                 f"{STATUS}/meta.json", f"{STATUS}/summary.json", f"{STATUS}/panels/11.json", f"{STATUS}/variables/host.json", f"{STATUS}/data/2.json",
                 f"{STATUS}/data/2.rows.json.gz", f"{STATUS}/live/2.json", "library_panels/library-horey.json", "alerting/rules/rule-horey-cpu.json",
                 "alerting/evaluations/rule-horey-cpu.json", "alerting/states.json", "alerting/contact_points.json", "alerting/policies.json",
                 "alerting/time_intervals.json", "alerting/templates.json", "health/findings.json", "health/report.md"]:
        assert path in manifest["files"], path
        assert len(manifest["files"][path]["sha256"]) == 64
    for uid in ("dashboard-horey-status", "dashboard-horey-cw", "dashboard-horey-sql"):
        panels = set(storage.list_files(snapshot.id, f"dashboards/{uid}/panels"))
        data = {name for name in storage.list_files(snapshot.id, f"dashboards/{uid}/data") if not name.endswith(".gz")}
        with_queries = {name for name in panels if read(storage, snapshot.id, f"dashboards/{uid}/panels/{name}")["has_queries"]}
        assert data == with_queries, "every panel with queries has a data file, rows and text panels do not"
    assert {name for name in storage.list_files(snapshot.id, f"{STATUS}/data") if not name.endswith(".gz")} == {
        "2.json", "3.json", "4.json", "5.json", "6.json", "8.json", "9.json", "11.json"}
    assert manifest["progress"]["panels"] == {"done": 14, "total": 14, "errors": 4}
    assert storage.verify(snapshot.id) == []


@pytest.mark.unit
def test_files_format_and_permissions(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock)
    base = storage.snapshot_path(snapshot.id)
    text = (base / "datasources" / "list.json").read_text(encoding="utf-8")
    assert text.endswith("}\n") and json.loads(text) == json.loads(json.dumps(json.loads(text), sort_keys=True))
    assert text.index('"datasources"') < text.index('"source"'), "keys are sorted"
    for path in [base, *base.rglob("*")]:
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == (0o700 if path.is_dir() else 0o600), path
    assert stat.S_IMODE(storage.root.stat().st_mode) == 0o700
    assert storage.created_at() is not None
    uids = [item["uid"] for item in read(storage, snapshot.id, "datasources/list.json")["datasources"]]
    assert uids == sorted(uids)


@pytest.mark.unit
def test_panel_data_file(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock)
    data = read(storage, snapshot.id, f"{STATUS}/data/2.json")
    assert data["window"] == {"from": ANCHOR_MS - 6 * 3600000, "to": ANCHOR_MS} and data["window_source"] == "computed"
    assert data["query_parameters"] == {"max_data_points": 1000, "interval_ms": 20000, "interval": "20s", "min_interval": "10s"}
    assert [query["refId"] for query in data["queries"]] == ["A"], "hidden targets are not sent"
    assert data["queries"][0]["query"] == 'SELECT mean("usage") FROM "cpu" WHERE "host" =~ /^(host-horey-1|host-horey-2)$/ AND $timeFilter GROUP BY time($__interval)'
    assert data["queries"][0]["intervalMs"] == 20000 and data["queries"][0]["maxDataPoints"] == 1000
    assert data["variables"] == {"used": {"host": ["host-horey-1", "host-horey-2"]}, "pinned": False}
    result = data["results"]["A"]
    assert result["status"] == "ok" and result["row_count"] == 20 and result["frames"][0]["fields"][1]["labels"] == {"host": "host-horey-1"}
    rows = read(storage, snapshot.id, f"{STATUS}/data/2.rows.json.gz")
    assert rows["frames"][0]["row_count"] == 20 and len(rows["frames"][0]["columns"][0]) == 20
    shifted = read(storage, snapshot.id, f"{STATUS}/data/3.json")
    assert shifted["window"] == {"from": ANCHOR_MS - 3600000 - 86400000, "to": ANCHOR_MS - 86400000, "time_from": "1h", "time_shift": "1d"}
    assert shifted["queries"][0]["datasource"] == {"uid": "ds-horey-influx", "type": "influxdb"}, "${ds} resolved"
    sql = read(storage, snapshot.id, f"{STATUS}/data/4.json")
    assert sql["query_parameters"]["max_data_points"] == 500 and sql["query_parameters"]["interval_ms"] == 60000
    assert sql["queries"][0]["rawSql"].endswith("host IN ('host-horey-1','host-horey-2') LIMIT 10")
    mixed = read(storage, snapshot.id, f"{STATUS}/data/5.json")
    assert [(query["refId"], query["datasource"]["uid"]) for query in mixed["queries"]] == [("A", "ds-horey-influx"), ("B", "ds-horey-pg"), ("C", "__expr__")]
    assert len([call for call in fake.requests_of("POST", "/api/ds/query") if call[2]["queries"][0].get("expression") == "$A * 2" or
                any(query["refId"] == "C" for query in call[2]["queries"])]) >= 1, "expressions in the same request"
    reused = read(storage, snapshot.id, f"{STATUS}/data/6.json")
    assert reused["results"] == {"A": {"status": "skipped", "reason": "the -- Dashboard -- data source reuses another panel's results", "source_panel_id": 2}}
    library = read(storage, snapshot.id, f"{STATUS}/data/8.json")
    assert library["queries"][0]["query"] == 'SELECT mean("rx") FROM "net" WHERE $timeFilter', "the library panel's model"
    nested = read(storage, snapshot.id, f"{STATUS}/panels/11.json")
    assert nested["model"]["type"] == "plugin-horey-panel" and read(storage, snapshot.id, f"{STATUS}/panels/8.json")["library_panel_uid"] == "library-horey"


@pytest.mark.unit
def test_variables_and_cloudwatch(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock)
    host = read(storage, snapshot.id, f"{STATUS}/variables/host.json")
    assert host["options"]["count"] == 2 and host["options"]["values"] == [{"text": "host-horey-1", "value": "host-horey-1"},
                                                                         {"text": "host-horey-2", "value": "host-horey-2"}]
    assert host["current_is_valid"] is True and host["used"]["value"] == ["host-horey-1", "host-horey-2"] and host["pinned"] is None
    region = read(storage, snapshot.id, f"{STATUS}/variables/region.json")
    assert (region["current_is_valid"], region["fallback_value"], region["used"]["value"]) == (False, "region-horey-1", "region-horey-1")
    assert "the saved value 'gone-horey' is not an option" in region["warnings"][0]
    assert read(storage, snapshot.id, f"{STATUS}/variables/limit.json")["used"]["value"] == "10"
    service = read(storage, snapshot.id, f"{CW}/variables/service.json")
    assert service["current_is_valid"] is False and service["used"]["value"] == ["service-horey-1"]
    cloudwatch = read(storage, snapshot.id, f"{CW}/data/1.json")
    assert cloudwatch["queries"][0]["dimensions"] == {"ServiceName": ["service-horey-1"]} and cloudwatch["queries"][0]["region"] == "us-east-1"
    assert cloudwatch["window"]["to"] - cloudwatch["window"]["from"] == 86400000 - 1, "now-1d/d to now-1d/d: yesterday"
    assert "handled as UTC" in read(storage, snapshot.id, f"{CW}/meta.json")["capture"]["window"]["warnings"][0]
    logs = read(storage, snapshot.id, f"{CW}/data/2.json")
    assert logs["rows"]["file"] is None and logs["results"]["A"]["frames"][0]["logs"] is True, "log rows are not stored by default"
    assert not storage.has_file(snapshot.id, f"{CW}/data/2.rows.json.gz")
    index = read(storage, snapshot.id, f"{CW}/variables/index.json")
    assert index["options_error"]["type"] == "variable_resolution" and "elasticsearch" in index["options_error"]["message"]
    assert snapshot.manifest["query_counts"]["cloudwatch"] == {"queries": 2, "costly": {"cloudwatch_logs_insights": 1}, "live_queries": 2}


@pytest.mark.unit
def test_server_plugins_datasources_and_alerting(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock)
    assert read(storage, snapshot.id, "server/build_info.json") == {"version": "12.2.1", "commit": "commit-horey-1", "edition": "Open Source", "env": "production"}
    assert read(storage, snapshot.id, "server/settings.json") == {"defaultDatasource": "influx-horey", "minRefreshInterval": "5s",
                                                                  "unifiedAlertingEnabled": True, "angularSupportEnabled": False}
    assert read(storage, snapshot.id, "server/feature_toggles.json") == {"source": "frontend_settings", "enabled": ["kubernetesDashboards", "nestedFolders"]}
    plugin = next(item for item in read(storage, snapshot.id, "server/plugins.json")["plugins"] if item["id"] == "plugin-horey-angular")
    assert plugin["angular_detected"] and plugin["signature"] == "unsigned" and not plugin["core"]
    influx = next(item for item in read(storage, snapshot.id, "datasources/list.json")["datasources"] if item["uid"] == "ds-horey-influx")
    assert influx["url"] == "https://[redacted]@influx.horey.com:8086" and influx["jsonData"] == {"httpMode": "GET", "timeInterval": "10s"}
    assert influx["secureJsonFields"] == ["password"] and influx["version"] == 1
    assert read(storage, snapshot.id, "datasources/ds-horey-cw/health.json")["status"] == "ERROR"
    assert read(storage, snapshot.id, "datasources/ds-horey-cw/health.json")["message_masked"] == "AccessDenied: RequestID: <masked>"
    folders = read(storage, snapshot.id, "folders.json")["folders"]
    assert next(item for item in folders if item["uid"] == "folder-horey-child")["path"] == ["Folder Horey", "Folder Horey Child"]
    rule = read(storage, snapshot.id, "alerting/rules/rule-horey-cpu.json")
    assert rule["api_variant"] == "provisioning" and rule["normalized"]["interval_seconds"] == 60 and rule["normalized"]["for_seconds"] == 300
    assert [query["ref_id"] for query in rule["normalized"]["queries"]] == ["A", "B", "C"]
    evaluation = read(storage, snapshot.id, "alerting/evaluations/rule-horey-cpu.json")
    assert evaluation["status"] == "ok" and evaluation["evaluated_at"] == "2026-12-20T02:05:00Z" and evaluation["condition"] == "C"
    assert any(call[1] == "/api/v1/eval" and call[2]["now"] == "2026-12-20T02:05:00Z" for call in fake.calls), "evaluated at the anchor"
    assert read(storage, snapshot.id, "alerting/states.json")["states"]["rule-horey-sql"]["health"] == "error"
    contact_points = read(storage, snapshot.id, "alerting/contact_points.json")["contact_points"]
    assert [item["title"] for item in contact_points] == ["contact-point-horey", "contact-point-horey-email"]
    assert contact_points[0]["integrations"][0]["secure_fields"] == ["url"] and "settings" in contact_points[0]["integrations"][0]
    assert read(storage, snapshot.id, "alerting/templates.json")["templates"][0]["name"] == "template-horey"
    assert len(read(storage, snapshot.id, "alerting/templates.json")["templates"][0]["content_sha256"]) == 64


# API versions.

@pytest.mark.unit
@pytest.mark.parametrize("version", TESTED_GRAFANA_VERSIONS)
def test_every_tested_version(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, version: str) -> None:
    fake.version = version
    snapshot = create(storage, clock)
    assert snapshot.status == "complete" and snapshot.manifest["counts"]["panels_with_queries"] == 14 and snapshot.manifest["counts"]["alert_rules"] == 2
    expected = {"12.2.1": {"folders": "folder.grafana.app/v1beta1", "dashboards": "dashboard.grafana.app/v1beta1", "alert_rules": "provisioning",
                           "contact_points": "provisioning", "policies": "provisioning", "time_intervals": "provisioning", "templates": "provisioning"},
                "13.4.0": {"folders": "folder.grafana.app/v1", "dashboards": "dashboard.grafana.app/v1", "alert_rules": "rules.alerting.grafana.app/v1beta1",
                           "contact_points": "receivers", "policies": "routingtrees", "time_intervals": "timeintervals", "templates": "templategroups"}}[version]
    assert {key: snapshot.manifest["api_variants"][key] for key in expected} == expected


@pytest.mark.unit
def test_legacy_folder_and_dashboard_fallbacks(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.serve_v1beta1_folders = False
    fake.serve_k8s_dashboards = False
    snapshot = create(storage, clock)
    assert snapshot.manifest["api_variants"]["folders"] == "legacy:/api/folders"
    assert snapshot.manifest["api_variants"]["dashboards"] == "legacy:/api/search"
    folders = {item["uid"]: item for item in read(storage, snapshot.id, "folders.json")["folders"]}
    assert folders["folder-horey-child"]["parent_uid"] == "folder-horey", "nested folders through parentUid"
    assert snapshot.manifest["counts"]["dashboards"] == 3
    gets = [path for method, path, _ in fake.calls if method == "GET"]
    assert gets.count("/apis/folder.grafana.app/v1/namespaces/default/folders") == 1, "the variant is negotiated once"


@pytest.mark.unit
def test_grafana_api_negotiation_is_cached(fake: FakeGrafana) -> None:
    api = make_api()
    assert [folder.metadata["name"] for folder in api.init_folders()] == ["folder-horey", "folder-horey-child", "folder-horey-other"]
    assert api.api_variants == {"folders": "folder.grafana.app/v1beta1"}
    api.init_folders()
    folder_gets = [path for method, path, _ in fake.calls if method == "GET" and "folder.grafana.app" in path]
    assert folder_gets == ["/apis/folder.grafana.app/v1/namespaces/default/folders", "/apis/folder.grafana.app/v1beta1/namespaces/default/folders",
                           "/apis/folder.grafana.app/v1beta1/namespaces/default/folders"]
    assert [ref["uid"] for ref in api.list_dashboard_refs()] == ["dashboard-horey-cw", "dashboard-horey-sql", "dashboard-horey-status"]
    assert api.list_dashboard_refs()[2] == {"uid": "dashboard-horey-status", "title": "Dashboard Horey Status", "tags": ["status"], "folder_uid": "folder-horey"}


@pytest.mark.unit
def test_only_read_requests(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.version = "13.4.0"
    create(storage, clock)
    assert {method for method, _, _ in fake.calls} == {"GET", "POST"}
    assert {path for method, path, _ in fake.calls if method == "POST"} == {"/api/ds/query", "/api/v1/eval"}


# Determinism and resume.

def comparable_files(storage: SnapshotStorage, snapshot_id: str) -> dict[str, Any]:
    ret = {}
    for path in storage.snapshot_path(snapshot_id).rglob("*"):
        relative = path.relative_to(storage.snapshot_path(snapshot_id)).as_posix()
        if not path.is_file() or relative.startswith((".", "health/")) or "/live/" in relative or relative == "manifest.json":
            continue
        ret[relative] = path.read_bytes() if relative.endswith(".gz") else without_timing(json.loads(path.read_bytes()))
    return ret


@pytest.mark.unit
def test_two_captures_of_the_same_state_are_identical(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    first = create(storage, clock, label="first", anchor="2026-12-20T02:05:00Z")
    clock.wall = NOW.replace(hour=4)
    second = create(storage, clock, label="second", anchor="2026-12-20T02:05:00Z")
    first_files, second_files = comparable_files(storage, first.id), comparable_files(storage, second.id)
    assert sorted(first_files) == sorted(second_files)
    differing = [path for path, content in first_files.items() if content != second_files[path]]
    assert differing == []
    raw = (storage.snapshot_path(first.id) / STATUS / "data" / "4.json").read_bytes()
    assert re.sub(rb'"timing": \{[^}]*\}', b"", raw) == re.sub(rb'"timing": \{[^}]*\}', b"", (storage.snapshot_path(second.id) / STATUS / "data" / "4.json").read_bytes())


@pytest.mark.unit
def test_resumed_snapshot_equals_an_uninterrupted_one(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    reference = create(storage, clock, label="reference", anchor="2026-12-20T02:05:00Z", concurrency=1)
    fake.seconds_per_request = 1.0
    snapshotter_ = snapshotter(storage, clock)
    snapshot = snapshotter_.create("resumed", SnapshotOptions(anchor="2026-12-20T02:05:00Z", concurrency=1, max_runtime_seconds=12, request_timeout_seconds=2))
    calls, durations = 1, []
    while snapshot.status == "incomplete":
        assert snapshot.manifest["progress"] and snapshot.manifest["status"] == "incomplete"
        started = clock.current
        snapshot = snapshotter_.create("resumed", SnapshotOptions(max_runtime_seconds=12), snapshot_id=snapshot.id)
        durations.append(clock.current - started)
        calls += 1
        assert calls < 200
    assert snapshot.status == "complete" and calls > 5
    assert max(durations) <= 12 + 5, "every call returns within max_runtime_seconds + 5 s"
    reference_files, resumed_files = comparable_files(storage, reference.id), comparable_files(storage, snapshot.id)
    assert sorted(reference_files) == sorted(resumed_files)
    assert [path for path, content in reference_files.items() if content != resumed_files[path]] == []


@pytest.mark.unit
def test_call_stops_at_its_budget_with_a_real_clock(storage: SnapshotStorage, fake: FakeGrafana) -> None:
    fake.sleep_per_query = 0.25
    snapshotter_ = snapshotter(storage, SnapshotClock())
    started = time.monotonic()
    snapshot = snapshotter_.create("budget", SnapshotOptions(max_runtime_seconds=2, request_timeout_seconds=1))
    assert time.monotonic() - started < 2 + 5
    assert snapshot.status == "incomplete"
    fake.sleep_per_query = 0
    snapshot = snapshotter_.create("budget", None, snapshot_id=snapshot.id)
    assert snapshot.status == "complete"


@pytest.mark.unit
def test_total_time_budget_records_the_rest_as_not_captured(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.seconds_per_request = 0.5
    snapshotter_ = snapshotter(storage, clock)
    snapshot = snapshotter_.create("total", SnapshotOptions(max_runtime_seconds=4, request_timeout_seconds=1, max_total_seconds=6, concurrency=1))
    calls = 1
    while snapshot.status == "incomplete":
        snapshot = snapshotter_.create("total", None, snapshot_id=snapshot.id)
        calls += 1
        assert calls < 10
    assert snapshot.status == "complete" and calls <= 4
    assert snapshot.manifest["active_seconds"] <= 6 + 4
    errors = [item for item in snapshot.manifest["error_list"] if "time budget" in item["message"]]
    assert errors, "the items not captured in time are recorded, the snapshot does not stay incomplete"
    assert any("max_total_seconds was used up" in warning for warning in snapshot.manifest["warnings"])


@pytest.mark.unit
def test_complete_snapshot_is_returned_without_work(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock)
    before = len(fake.calls)
    again = snapshotter(storage, clock).create("anything", None, snapshot_id=snapshot.id)
    assert len(fake.calls) == before and again.status == "complete" and again.manifest == snapshot.manifest


# Errors.

@pytest.mark.unit
def test_capture_errors_are_recorded_and_the_snapshot_completes(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    status = fake.dashboards["dashboard-horey-status"]["dashboard"]
    status["panels"].append({"id": 20, "type": "timeseries", "title": "Missing", "datasource": {"uid": "ds-horey-missing", "type": "influxdb"},
                             "targets": [{"refId": "A", "query": "SELECT 1"}]})
    fake.permanent_post_failures["SELECT count"] = (403, {"message": "access denied to data source"})
    fake.permanent_post_failures["SELECT mean(\\\"load\\\")"] = (500, {"message": "internal error"})
    fake.permanent_post_failures["rx"] = requests.ReadTimeout("read timed out")
    snapshot = create(storage, clock)
    assert snapshot.status == "complete"
    missing = read(storage, snapshot.id, f"{STATUS}/data/20.json")
    assert missing["status"] == "capture_error" and missing["results"]["A"]["status"] == "capture_error"
    assert missing["results"]["A"]["error_type"] == "datasource_missing" and "ds-horey-missing" in missing["results"]["A"]["error"]
    forbidden = read(storage, snapshot.id, f"{STATUS}/data/3.json")
    assert (forbidden["status"], forbidden["error"]["type"], forbidden["error"]["status_code"]) == ("capture_error", "http_error", 403)
    assert forbidden["timing"]["attempts"] == 1, "a 403 is not retried"
    server_error = read(storage, snapshot.id, f"{STATUS}/data/5.json")
    assert server_error["error"]["status_code"] == 500 and server_error["timing"]["attempts"] == 2, "a 500 is retried"
    timeout = read(storage, snapshot.id, f"{STATUS}/data/8.json")
    assert timeout["error"]["type"] == "timeout" and timeout["timing"]["attempts"] == 2
    variable = read(storage, snapshot.id, f"{CW}/data/3.json")["results"]["A"]
    assert variable["status"] == "capture_error" and variable["error_type"] == "variable_resolution" and variable["error_masked"]
    partial = read(storage, snapshot.id, f"{SQL}/data/1.json")
    assert partial["status"] == "ok" and partial["results"]["A"]["status"] == "error" and partial["results"]["B"]["status"] == "ok"
    assert partial["results"]["A"]["error"] == 'pq: column "missing_column" does not exist (SQLSTATE 42703)'
    assert snapshot.manifest["errors"]["capture_error"] >= 5 and snapshot.manifest["errors"]["query_error"] == 3
    assert {item["type"] for item in snapshot.manifest["error_list"]} >= {"capture_error", "query_error", "variable_error"}


@pytest.mark.unit
def test_unexpected_failures_are_recorded_not_retried_forever(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    status = fake.dashboards["dashboard-horey-status"]["dashboard"]
    status["panels"].append({"id": 21, "type": "timeseries", "title": "Odd shift", "datasource": {"uid": "ds-horey-influx", "type": "influxdb"},
                             "timeShift": "1x", "timeFrom": "2x", "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT odd"}]})
    original = provider_module.summarize_results

    def summarize_results(response: dict[str, Any], ref_ids: list[str], settings: dict[str, Any]) -> Any:
        if "FROM incidents" in json.dumps(response):
            raise RuntimeError("unexpected frame shape")
        return original(response, ref_ids, settings)

    monkeypatch.setattr(provider_module, "summarize_results", summarize_results)
    snapshot = create(storage, clock)
    assert snapshot.status == "complete"
    odd = read(storage, snapshot.id, f"{STATUS}/data/21.json")
    assert odd["status"] == "ok" and odd["window"]["from"] == ANCHOR_MS - 6 * 3600000, "both overrides are invalid: the dashboard window"
    assert any("invalid time shift" in warning for warning in odd["window"]["warnings"])
    assert any("invalid relative time" in warning for warning in odd["window"]["warnings"])
    incidents = read(storage, snapshot.id, f"{STATUS}/data/4.json")
    assert incidents["status"] == "capture_error" and incidents["error"]["type"] == "internal_error"
    assert "unexpected frame shape" in incidents["error"]["message"]


@pytest.mark.unit
def test_retries_then_success_and_attempts(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.post_failures["SELECT mean(\\\"rx\\\")"] = [(503, {"message": "unavailable"})]
    snapshot = create(storage, clock)
    data = read(storage, snapshot.id, f"{STATUS}/data/8.json")
    assert data["status"] == "ok" and data["timing"]["attempts"] == 2
    assert clock.slept and 0.5 <= clock.slept[0] <= 1.0, "exponential backoff with jitter"


@pytest.mark.unit
def test_a_timeout_on_both_attempts_is_not_retried_later(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.permanent_post_failures["rx"] = requests.ReadTimeout("read timed out")
    snapshot = create(storage, clock)
    requests_before = len([call for call in fake.calls if "rx" in json.dumps(call[2])])
    assert read(storage, snapshot.id, f"{STATUS}/data/8.json")["error"]["type"] == "timeout"
    snapshotter(storage, clock).create("x", None, snapshot_id=snapshot.id)
    assert len([call for call in fake.calls if "rx" in json.dumps(call[2])]) == requests_before


@pytest.mark.unit
def test_dashboard_error_and_missing(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.http_errors["/api/dashboards/uid/dashboard-horey-sql"] = (403, {"message": "Access denied to this dashboard"})
    snapshot = create(storage, clock, dashboard_uids=["dashboard-horey-status", "dashboard-horey-sql", "dashboard-horey-gone"])
    states = {entry["uid"]: entry["state"] for entry in snapshot.manifest["plan"]["dashboards"]}
    assert states == {"dashboard-horey-gone": "missing", "dashboard-horey-sql": "error", "dashboard-horey-status": "complete"}
    assert read(storage, snapshot.id, f"{SQL}/meta.json")["capture_error"]["status_code"] == 403
    assert snapshot.manifest["errors"]["dashboard_error"] == 1 and snapshot.manifest["errors"]["dashboard_missing"] == 1


# Secrets and privacy.

@pytest.mark.unit
def test_no_secrets_and_no_emails(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.version = "13.4.0"
    first = create(storage, clock, store_log_rows=True)
    second = create(storage, clock, label="after", baseline_id=first.id)
    SnapshotComparator(storage).compare(first.id, second.id)
    text = all_text(storage.root)
    for secret in SECRETS:
        assert secret not in text, f"{secret} leaked"
    assert not re.search(r"[\w.%+-]+@horey\.com", text), "an email address leaked"
    logs = read(storage, first.id, f"{CW}/data/2.rows.json.gz")
    assert logs["frames"][0]["columns"][1][0].startswith("login [email:"), "store_log_rows keeps log rows, emails masked"
    assert read(storage, first.id, f"{STATUS}/meta.json")["meta"]["createdBy"].startswith("user:")


# Retention, unknown ids, locks.

@pytest.mark.unit
def test_retention_keeps_three_snapshots_per_server(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    first = create(storage, clock, label="first", include_data=False)
    second = create(storage, clock, label="second", include_data=False, baseline_id=first.id)
    comparison = SnapshotComparator(storage).compare(first.id, second.id)
    third = create(storage, clock, label="third", include_data=False, baseline_id=first.id)
    assert len(storage.list()) == 3
    fourth = create(storage, clock, label="fourth", include_data=False, baseline_id=first.id)
    assert [item["snapshot_id"] for item in fourth.deleted_by_retention] == [second.id], "the oldest that is not a baseline"
    assert fourth.deleted_by_retention[0]["comparisons_deleted"] == [comparison.id]
    assert not storage.comparison_path(comparison.id).exists()
    assert sorted(item["snapshot_id"] for item in storage.list()) == sorted([first.id, third.id, fourth.id])
    fifth = create(storage, clock, label="fifth", include_data=False)
    assert [item["snapshot_id"] for item in fifth.deleted_by_retention] == [third.id], "first is the baseline of fourth: kept"
    sixth = create(storage, clock, label="sixth", include_data=False, baseline_id=fifth.id)
    assert [item["snapshot_id"] for item in sixth.deleted_by_retention] == [fourth.id], "first is still fourth's baseline"
    seventh = create(storage, clock, label="seventh", include_data=False, baseline_id=fifth.id)
    assert [item["snapshot_id"] for item in seventh.deleted_by_retention] == [first.id], "no longer a baseline: the oldest"
    other = SnapshotStorage(storage.root)
    assert len([item for item in other.list() if item["server_key"] == "https://grafana.horey.com:443|default"]) == 3
    assert fourth.manifest["retention_deleted"] == fourth.deleted_by_retention


@pytest.mark.unit
def test_unknown_snapshot_ids_say_where_snapshots_live(tmp_path: Path, clock: FakeClock, fake: FakeGrafana, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HOREY_GRAFANA_SNAPSHOTS_DIR", raising=False)
    monkeypatch.setattr("horey.grafana_api.snapshot_storage.GRAFANA_STORAGE_SETTINGS",
                        dataclasses.replace(GRAFANA_STORAGE_SETTINGS, default_directory=str(tmp_path / "restarted")))
    storage = SnapshotStorage()
    with pytest.raises(SnapshotNotFoundError) as error_info:
        snapshotter(storage, clock).create("after", SnapshotOptions(), baseline_id="20261220T030700Z-before-upgrade-3fa2c1")
    message = str(error_info.value)
    assert "Unknown baseline snapshot '20261220T030700Z-before-upgrade-3fa2c1'" in message
    assert "temporary directory" in message and "lost when the MCP server (its container) restarts" in message and "exists since" in message
    with pytest.raises(SnapshotNotFoundError, match="Unknown snapshot"):
        snapshot_from_storage(storage, "20261220T030700Z-before-upgrade-3fa2c1")
    with pytest.raises(ValueError, match="Invalid snapshot id"):
        storage.load_manifest("../../etc")


@pytest.mark.unit
def test_one_writer_at_a_time(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.seconds_per_request = 0.2
    snapshot = snapshotter(storage, clock).create("locked", SnapshotOptions(max_runtime_seconds=2, request_timeout_seconds=0.5))
    assert snapshot.status == "incomplete"
    with storage.lock(snapshot.id):
        with pytest.raises(SnapshotLockedError, match=f"Snapshot {snapshot.id} is being written by another call"):
            snapshotter(storage, clock).create("locked", None, snapshot_id=snapshot.id)
        with pytest.raises(SnapshotLockedError):
            storage.delete(snapshot.id)
    with pytest.raises(SnapshotError) as error_info:
        create(storage, clock, label="new")
    assert snapshot.id in str(error_info.value) and "snapshot_delete" in str(error_info.value) and "snapshot_id=" in str(error_info.value)


# Pre-flight.

@pytest.mark.unit
def test_preflight_failures_create_no_snapshot(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.unreachable = True
    with pytest.raises(PreflightError, match="Could not connect to Grafana at grafana.horey.com"):
        create(storage, clock)
    fake.unreachable = False
    fake.credentials_valid = False
    with pytest.raises(PreflightError, match=r"rejected the credentials of configuration grafana_api_configuration.json \(401\)"):
        create(storage, clock)
    fake.credentials_valid = True
    fake.permissions = {"dashboards:read": ["dashboards:*"], "alert.rules:read": ["folders:*"]}
    with pytest.raises(PreflightError, match=r"not allowed to query the data sources \(datasources:query\) \(403\)"):
        create(storage, clock)
    fake.permissions = {"dashboards:read": ["dashboards:*"], "datasources:query": ["datasources:*"]}
    with pytest.raises(PreflightError, match="include_alerting=False"):
        create(storage, clock)
    assert create(storage, clock, include_alerting=False).status == "complete"
    storage.delete(storage.list()[0]["snapshot_id"])
    fake.permissions = {"dashboards:read": ["dashboards:*"], "datasources:query": ["datasources:*"], "alert.rules:read": ["folders:*"]}
    fake.version = "12.1.0"
    with pytest.raises(PreflightError, match="Grafana 12.1.0 at grafana.horey.com is not supported: snapshots support Grafana 12.2.1 and later"):
        create(storage, clock)
    assert storage.list() == []
    assert create(storage, clock, allow_unsupported_version=True).status == "complete"


@pytest.mark.unit
def test_preflight_timeout_message(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*_: Any, **__: Any) -> Any:
        raise requests.ConnectTimeout("connect timeout")

    monkeypatch.setattr("horey.grafana_api.grafana_api.requests.get", timeout)
    with pytest.raises(PreflightError) as error_info:
        create(storage, clock, request_timeout_seconds=7)
    assert "did not answer within 7 s" in str(error_info.value) and "not a task IP" in str(error_info.value)
    assert "security groups" in str(error_info.value)


@pytest.mark.unit
def test_preflight_without_access_control_api_uses_probes(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.permissions = None
    snapshot = create(storage, clock, include_data=False)
    assert snapshot.manifest["preflight"]["permissions"]["source"] == "probes"
    assert any("probes" in warning for warning in snapshot.manifest["warnings"])


# Replay of a baseline.

@pytest.mark.unit
def test_replay_takes_the_baseline_inputs(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    baseline = create(storage, clock)
    clock.wall = NOW.replace(day=21)
    fake.dashboards["dashboard-horey-status"]["dashboard"]["time"] = {"from": "now-1h", "to": "now"}
    fake.hosts = ["host-horey-1", "host-horey-3"]
    new = status_dashboard()
    new["dashboard"].update({"uid": "dashboard-horey-new", "title": "Dashboard Horey New"})
    fake.dashboards["dashboard-horey-new"] = new
    del fake.dashboards["dashboard-horey-sql"]
    replay = create(storage, clock, label="after-upgrade", baseline_id=baseline.id)
    assert replay.manifest["anchor_ms"] == baseline.manifest["anchor_ms"] and replay.manifest["anchor_source"] == "baseline"
    states = {entry["uid"]: (entry["state"], entry["new"]) for entry in replay.manifest["plan"]["dashboards"]}
    assert states == {"dashboard-horey-cw": ("complete", False), "dashboard-horey-new": ("complete", True), "dashboard-horey-sql": ("missing", False),
                      "dashboard-horey-status": ("complete", False)}
    before, after = read(storage, baseline.id, f"{STATUS}/data/2.json"), read(storage, replay.id, f"{STATUS}/data/2.json")
    assert after["window"] == before["window"] and after["window_source"] == "baseline", "the baseline's window, not the new now-1h"
    assert after["query_parameters"] == before["query_parameters"]
    assert after["variables"] == {"used": {"host": ["host-horey-1", "host-horey-2"]}, "pinned": True}, "the baseline's variable values"
    host = read(storage, replay.id, f"{STATUS}/variables/host.json")
    assert host["pinned"]["value"] == ["host-horey-1", "host-horey-2"] and host["resolved"]["value"] == ["host-horey-1", "host-horey-3"]
    new_data = read(storage, replay.id, "dashboards/dashboard-horey-new/data/2.json")
    assert new_data["window"]["to"] == baseline.manifest["anchor_ms"] and new_data["window"]["from"] == baseline.manifest["anchor_ms"] - 6 * 3600000
    assert new_data["window_source"] == "computed"
    evaluations = [call for call in fake.calls if call[1] == "/api/v1/eval"]
    assert all(call[2]["now"] == "2026-12-20T02:05:00Z" for call in evaluations), "replays evaluate at the baseline anchor"


@pytest.mark.unit
def test_dashboard_changed_during_snapshot(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    gets: dict[str, int] = {}

    def edit(uid: str) -> None:
        gets[uid] = gets.get(uid, 0) + 1
        if uid == "dashboard-horey-sql" and gets[uid] == 2:
            fake.dashboards[uid]["meta"]["version"] = 2
            fake.dashboards[uid]["dashboard"]["version"] = 2

    fake.on_dashboard_get = edit
    snapshot = create(storage, clock)
    meta = read(storage, snapshot.id, f"{SQL}/meta.json")
    assert meta["capture"]["changed_during_snapshot"] is True and meta["capture"]["versions_seen"] == [1, 2] and meta["version"] == 2
    entry = next(item for item in snapshot.manifest["plan"]["dashboards"] if item["uid"] == "dashboard-horey-sql")
    assert entry["changed_during_snapshot"] is True


# Limits and options.

@pytest.mark.unit
def test_max_panels_fails_with_a_clear_error(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    with pytest.raises(SnapshotError, match="The scope has 17 panels, more than max_panels=5: narrow it with dashboard_uids, folder_uids or tags"):
        create(storage, clock, max_panels=5)
    manifest = storage.list_manifests()[0]
    assert manifest["status"] == "failed" and "max_panels" in manifest["failure"]["message"]
    assert not any(call[1] == "/api/ds/query" for call in fake.calls if call[0] == "POST" and "SELECT time, value" in json.dumps(call[2])), \
        "no data is captured once the limit is exceeded"


@pytest.mark.unit
def test_scope_filters_and_window_options(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    folder = create(storage, clock, label="folder", folder_uids=["folder-horey"], include_data=False, include_alerting=False)
    assert [entry["uid"] for entry in folder.manifest["plan"]["dashboards"]] == ["dashboard-horey-cw", "dashboard-horey-status"], "subfolders included"
    tags = create(storage, clock, label="tags", tags=["sql"], include_alerting=False, max_window_days=1, window_from="now-2d", window_to="now")
    assert [entry["uid"] for entry in tags.manifest["plan"]["dashboards"]] == ["dashboard-horey-sql"]
    data = read(storage, tags.id, f"{SQL}/data/1.json")
    assert data["window"]["to"] - data["window"]["from"] == 86400000 and data["window"]["cut_from"] == ANCHOR_MS - 2 * 86400000
    both = create(storage, clock, label="both", folder_uids=["folder-horey"], tags=["status"], include_data=False, include_alerting=False)
    assert [entry["uid"] for entry in both.manifest["plan"]["dashboards"]] == ["dashboard-horey-status"], "filters combine with AND"


@pytest.mark.unit
def test_rows_limits_and_options(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock, max_rows_per_frame=5, include_live_check=False, include_alerting=False)
    rows = read(storage, snapshot.id, f"{STATUS}/data/2.rows.json.gz")["frames"][0]
    assert rows["rows_stored"] == 5 and rows["row_count"] == 20 and rows["truncated"]
    data = read(storage, snapshot.id, f"{STATUS}/data/2.json")
    assert rows["columns"][1][-1] == data["results"]["A"]["frames"][0]["fields"][1]["stats"]["last"], "the newest rows are kept"
    assert data["rows"]["truncated"] is True and not storage.list_files(snapshot.id, f"{STATUS}/live")
    assert "alerting/states.json" not in snapshot.manifest["files"]
    no_rows = create(storage, clock, label="no-rows", store_rows=False, include_live_check=False, include_alerting=False)
    assert not any(name.endswith(".gz") for name in storage.list_files(no_rows.id, f"{STATUS}/data"))


@pytest.mark.unit
def test_live_check(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    snapshot = create(storage, clock)
    live = read(storage, snapshot.id, f"{STATUS}/live/2.json")
    now_ms = round(NOW.timestamp() * 1000)
    assert live["window"] == {"from": now_ms - 15 * 60000, "to": now_ms - 2 * 60000}
    assert live["results"]["A"] == {"status": "ok", "has_data": True, "row_count": live["results"]["A"]["row_count"], "frame_count": 1}
    assert live["query_parameters"]["interval_ms"] == 10000, "the data source's timeInterval is the lower limit"


@pytest.mark.unit
def test_progress_callback_low_impact_and_export(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, tmp_path: Path) -> None:
    seen: list[tuple[int, int]] = []
    snapshot = snapshotter(storage, clock, progress_callback=lambda done, total: seen.append((done, total))).create(
        "low", SnapshotOptions.low_impact(include_alerting=False))
    assert snapshot.manifest["options"]["concurrency"] == 1 and snapshot.manifest["options"]["request_delay_seconds"] == 0.5
    assert seen and seen[-1][0] == len(seen) and all(done <= total for done, total in seen[1:])
    archive = storage.export(snapshot.id, tmp_path / "snapshot.tar.gz")
    other = SnapshotStorage(tmp_path / "other")
    assert other.import_snapshot(archive) == snapshot.id and other.verify(snapshot.id) == []
    with pytest.raises(ValueError, match="exists already"):
        other.import_snapshot(archive)


@pytest.mark.unit
def test_options_validation() -> None:
    for options in (SnapshotOptions(concurrency=0), SnapshotOptions(max_runtime_seconds=-1), SnapshotOptions(window_from="now-1h"),
                    SnapshotOptions(live_lag_minutes=20), SnapshotOptions(tags=[""])):
        with pytest.raises(ValueError):
            options.validate()
    assert SnapshotOptions.from_dict({"concurrency": 3, "unknown_horey": 1}).concurrency == 3


@pytest.mark.unit
def test_environment_variable_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOREY_GRAFANA_SNAPSHOTS_DIR", str(tmp_path / "env"))
    storage = SnapshotStorage()
    assert storage.root == tmp_path / "env" and not storage.is_temporary
    monkeypatch.delenv("HOREY_GRAFANA_SNAPSHOTS_DIR")
    assert SnapshotStorage().is_temporary and str(SnapshotStorage().root).endswith(os.path.join("horey_mcp", "grafana_api", "snapshots"))
