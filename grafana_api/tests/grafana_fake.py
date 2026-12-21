"""
A fake Grafana for the snapshot tests: an in-memory server state that answers the requests GrafanaAPI sends, in the
shapes of Grafana 12.2 (the App Platform folder, dashboard, alert rule and notification APIs are not served: the legacy
and provisioning APIs answer) or Grafana 13 (the App Platform APIs answer). requests.get / post are patched; PUT,
DELETE, PATCH and any POST other than /api/ds/query and /api/v1/eval fail the test: a snapshot never writes to Grafana.

Query results are a deterministic function of the query, its data source and the window, so two captures of the same
state are identical; value_offsets, query_errors and the other attributes change the state between snapshots.
"""

import copy
import datetime
import hashlib
import json
import time
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import unquote, urlsplit

import pytest

from horey.grafana_api.snapshot import SnapshotClock

# pylint: disable= missing-function-docstring

URL = "https://grafana.horey.com"
NOW = datetime.datetime(2026, 12, 20, 3, 7, 0, tzinfo=datetime.timezone.utc)
# compute_anchor(None, 60, 5, NOW): 02:05.
ANCHOR_MS = round(datetime.datetime(2026, 12, 20, 2, 5, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
SECRETS = ("password-horey", "token-horey", "secret-horey", "user-horey@horey.com", "key-horey-secret")
K8S_NOT_FOUND = (404, {"kind": "Status", "message": "the server could not find the requested resource", "code": 404})


class FakeClock(SnapshotClock):
    """
    A fixed now, a monotonic clock that advances only when told (or per request through the fake).
    """

    def __init__(self) -> None:
        self.current = 1000.0
        self.slept: list[float] = []
        self.wall = NOW

    def monotonic(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.current += seconds

    def now(self) -> datetime.datetime:
        return self.wall


def frame(name: str, fields: list[tuple[str, str, list[Any]]], labels: dict[str, str] | None = None, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    A data frame.
    """

    schema: dict[str, Any] = {"name": name, "fields": [{"name": field_name, "type": field_type, **({"labels": labels} if labels and field_type == "number" else {})}
                                                       for field_name, field_type, _ in fields]}
    if meta:
        schema["meta"] = meta
    return {"schema": schema, "data": {"values": [values for _, _, values in fields]}}


def seed(*parts: Any) -> int:
    """
    A stable number from the parts.
    """

    return int(hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:8], 16)


DATASOURCES = [
    {"id": 1, "uid": "ds-horey-influx", "name": "influx-horey", "type": "influxdb", "access": "proxy", "isDefault": True, "readOnly": False,
     "url": "https://user-horey:password-horey@influx.horey.com:8086", "database": "telegraf", "basicAuth": False, "user": "user-horey",
     "jsonData": {"httpMode": "GET", "timeInterval": "10s", "token": "token-horey"}},
    {"id": 2, "uid": "ds-horey-pg", "name": "postgres-horey", "type": "grafana-postgresql-datasource", "access": "proxy", "isDefault": False,
     "url": "db.horey.com:5432", "database": "status", "jsonData": {"sslmode": "disable", "postgresVersion": 1500}},
    {"id": 3, "uid": "ds-horey-cw", "name": "cloudwatch-horey", "type": "cloudwatch", "access": "proxy", "isDefault": False,
     "jsonData": {"authType": "default", "defaultRegion": "us-east-1", "privateKeyPath": "/etc/key-horey-secret"}},
    {"id": 4, "uid": "ds-horey-es", "name": "elastic-horey", "type": "elasticsearch", "access": "proxy", "url": "https://es.horey.com?api_key=key-horey-secret",
     "jsonData": {}},
]

PLUGINS = [
    {"id": "timeseries", "type": "panel", "name": "Time series", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "stat", "type": "panel", "name": "Stat", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "table", "type": "panel", "name": "Table", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "text", "type": "panel", "name": "Text", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "logs", "type": "panel", "name": "Logs", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "influxdb", "type": "datasource", "name": "InfluxDB", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "grafana-postgresql-datasource", "type": "datasource", "name": "PostgreSQL", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "cloudwatch", "type": "datasource", "name": "CloudWatch", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "elasticsearch", "type": "datasource", "name": "Elasticsearch", "signature": "internal", "enabled": True, "info": {"version": ""}},
    {"id": "plugin-horey-panel", "type": "panel", "name": "Panel Horey", "signature": "valid", "signatureType": "community", "enabled": True,
     "info": {"version": "1.2.0"}, "dependencies": {"grafanaDependency": ">=10.0.0 <13.0.0"}},
    {"id": "plugin-horey-angular", "type": "panel", "name": "Angular Horey", "signature": "unsigned", "enabled": True, "info": {"version": "0.9.0"},
     "angular": {"detected": True}},
]

FOLDERS = [{"uid": "folder-horey", "title": "Folder Horey", "parentUid": None},
           {"uid": "folder-horey-child", "title": "Folder Horey Child", "parentUid": "folder-horey"},
           {"uid": "folder-horey-other", "title": "Folder Horey Other", "parentUid": None}]

INFLUX = {"uid": "ds-horey-influx", "type": "influxdb"}
POSTGRES = {"uid": "ds-horey-pg", "type": "grafana-postgresql-datasource"}
CLOUDWATCH = {"uid": "ds-horey-cw", "type": "cloudwatch"}


def status_dashboard() -> dict[str, Any]:
    """
    InfluxDB and PostgreSQL: rows (one collapsed), variables of every type, hidden targets, time overrides, a repeated
    panel, mixed and dashboard data sources, expressions, a library panel, a text panel, a plugin panel.
    """

    return {"dashboard": {
        "uid": "dashboard-horey-status", "title": "Dashboard Horey Status", "version": 7, "schemaVersion": 39, "timezone": "utc",
        "time": {"from": "now-6h", "to": "now"}, "tags": ["status"],
        "templating": {"list": [
            {"name": "host", "type": "query", "multi": True, "includeAll": True, "refresh": 1, "datasource": INFLUX,
             "current": {"text": ["All"], "value": ["$__all"]}, "query": "SHOW TAG VALUES FROM \"cpu\" WITH KEY = \"host\""},
            {"name": "env", "type": "custom", "current": {"text": "prod", "value": "prod"}, "query": "prod,staging",
             "options": [{"text": "prod", "value": "prod"}, {"text": "staging", "value": "staging"}]},
            {"name": "region", "type": "custom", "current": {"text": "gone-horey", "value": "gone-horey"}, "query": "region-horey-1,region-horey-2"},
            {"name": "limit", "type": "constant", "query": "10"},
            {"name": "filter", "type": "textbox", "current": {"value": "filter-horey"}, "query": ""},
            {"name": "interval", "type": "interval", "current": {"value": "5m"}, "query": "1m,5m,10m"},
            {"name": "ds", "type": "datasource", "query": "influxdb", "current": {"value": "ds-horey-influx"}}]},
        "panels": [
            {"id": 1, "type": "row", "title": "Overview", "collapsed": False, "gridPos": {"h": 1, "w": 24, "x": 0, "y": 0}, "panels": []},
            {"id": 2, "type": "timeseries", "title": "CPU", "datasource": INFLUX, "pluginVersion": "12.2.1", "gridPos": {"h": 8, "w": 12, "x": 0, "y": 1},
             "fieldConfig": {"defaults": {"unit": "percent"}, "overrides": []},
             "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT mean(\"usage\") FROM \"cpu\" WHERE \"host\" =~ /^$host$/ AND $timeFilter GROUP BY time($__interval)"},
                         {"refId": "B", "rawQuery": True, "hide": True, "query": "SELECT hidden"}]},
            {"id": 3, "type": "stat", "title": "Last hour", "datasource": {"uid": "${ds}", "type": "influxdb"}, "timeFrom": "1h", "timeShift": "1d",
             "gridPos": {"h": 8, "w": 12, "x": 12, "y": 1},
             "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT count(\"usage\") FROM \"cpu\" WHERE $timeFilter AND env = '$env'"}]},
            {"id": 4, "type": "table", "title": "Incidents", "datasource": POSTGRES, "interval": "1m", "maxDataPoints": 500,
             "gridPos": {"h": 8, "w": 24, "x": 0, "y": 9},
             "targets": [{"refId": "A", "rawSql": "SELECT time, value, host FROM incidents WHERE $__timeFilter(time) AND host IN ($host) LIMIT $limit", "format": "table"}]},
            {"id": 5, "type": "timeseries", "title": "Mixed", "datasource": {"uid": "-- Mixed --", "type": "datasource"},
             "targets": [{"refId": "A", "datasource": INFLUX, "rawQuery": True, "query": "SELECT mean(\"load\") FROM \"system\" WHERE $timeFilter"},
                         {"refId": "B", "datasource": POSTGRES, "rawSql": "SELECT time, value FROM load WHERE $__timeFilter(time)", "format": "time_series"},
                         {"refId": "C", "datasource": {"uid": "__expr__", "type": "__expr__"}, "type": "math", "expression": "$A * 2"}]},
            {"id": 6, "type": "timeseries", "title": "Reused", "datasource": {"uid": "-- Dashboard --", "type": "datasource"},
             "targets": [{"refId": "A", "panelId": 2, "datasource": {"uid": "-- Dashboard --", "type": "datasource"}}]},
            {"id": 7, "type": "text", "title": "Notes", "options": {"content": "Owner user-horey@horey.com"}},
            {"id": 8, "type": "timeseries", "title": "Library", "libraryPanel": {"uid": "library-horey", "name": "Library Horey"}, "gridPos": {"h": 8, "w": 12, "x": 0, "y": 17}},
            {"id": 9, "type": "timeseries", "title": "Per host", "datasource": INFLUX, "repeat": "host",
             "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT mean(\"usage\") FROM \"cpu\" WHERE \"host\" =~ /^$host$/ AND $timeFilter"}]},
            {"id": 10, "type": "row", "title": "Details", "collapsed": True, "panels": [
                {"id": 11, "type": "plugin-horey-panel", "title": "Plugin", "datasource": INFLUX,
                 "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT last(\"usage\") FROM \"mem\" WHERE $timeFilter AND $filter"}]}]}]},
        "meta": {"url": "/d/dashboard-horey-status/dashboard-horey-status", "folderUid": "folder-horey", "folderTitle": "Folder Horey", "version": 7,
                 "created": "2026-01-01T00:00:00Z", "updated": "2026-06-01T00:00:00Z", "createdBy": "user-horey@horey.com", "updatedBy": "admin-horey",
                 "provisioned": False}}


def cloudwatch_dashboard() -> dict[str, Any]:
    """
    CloudWatch metrics and Logs Insights; a region variable, a service variable with an invalid saved value, a log group
    variable at All, an Elasticsearch variable that can not be resolved.
    """

    return {"dashboard": {
        "uid": "dashboard-horey-cw", "title": "Dashboard Horey CloudWatch", "version": 3, "schemaVersion": 30, "timezone": "browser",
        "time": {"from": "now-1d/d", "to": "now-1d/d"},
        "templating": {"list": [
            {"name": "region", "type": "query", "datasource": CLOUDWATCH, "current": {"value": "us-east-1"}, "query": "regions()", "refresh": 1},
            {"name": "service", "type": "query", "multi": True, "includeAll": True, "refresh": 1, "datasource": CLOUDWATCH,
             "current": {"text": "service-horey-stale", "value": "service-horey-stale"},
             "query": {"queryType": "dimensionValues", "region": "$region", "namespace": "AWS/ECS", "metricName": "CPUUtilization", "dimensionKey": "ServiceName"}},
            {"name": "log_group", "type": "query", "multi": True, "includeAll": True, "refresh": 1, "datasource": CLOUDWATCH,
             "current": {"text": "All", "value": "$__all"}, "query": {"queryType": "logGroups", "region": "us-east-1", "logGroupPrefix": "/ecs/horey"}},
            {"name": "index", "type": "query", "includeAll": True, "multi": True, "current": {"value": "$__all"},
             "datasource": {"uid": "ds-horey-es", "type": "elasticsearch"}, "query": "{\"find\": \"terms\"}"}]},
        "panels": [
            {"id": 1, "type": "timeseries", "title": "ECS CPU", "datasource": CLOUDWATCH,
             "targets": [{"refId": "A", "queryMode": "Metrics", "namespace": "AWS/ECS", "metricName": "CPUUtilization", "region": "$region",
                          "dimensions": {"ServiceName": "$service"}, "statistic": "Average", "period": "300", "metricQueryType": 0, "metricEditorMode": 0}]},
            {"id": 2, "type": "logs", "title": "ECS logs", "datasource": CLOUDWATCH,
             "targets": [{"refId": "A", "queryMode": "Logs", "region": "us-east-1", "expression": "fields @timestamp, @message | limit 20",
                          "logGroups": [{"arn": "$log_group", "name": "$log_group"}]}]},
            {"id": 3, "type": "table", "title": "Indexes", "datasource": INFLUX,
             "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT * FROM \"$index\" WHERE $timeFilter"}]}]},
        "meta": {"url": "/d/dashboard-horey-cw/dashboard-horey-cw", "folderUid": "folder-horey-child", "folderTitle": "Folder Horey Child", "version": 3,
                 "updatedBy": "admin-horey"}}


def sql_dashboard(panels: int = 3) -> dict[str, Any]:
    """
    PostgreSQL panels that share one failing query.
    """

    return {"dashboard": {
        "uid": "dashboard-horey-sql", "title": "Dashboard Horey SQL", "version": 1, "schemaVersion": 39, "tags": ["sql"],
        "time": {"from": "now-3h", "to": "now"},
        "panels": [{"id": index, "type": "table", "title": f"Query {index}", "datasource": POSTGRES,
                    "targets": [{"refId": "A", "rawSql": f"SELECT time, missing_column FROM table_horey_{index} WHERE $__timeFilter(time)", "format": "table"},
                                {"refId": "B", "rawSql": f"SELECT time, value FROM table_horey_{index} WHERE $__timeFilter(time)", "format": "table"}]}
                   for index in range(1, panels + 1)]},
        "meta": {"url": "/d/dashboard-horey-sql/dashboard-horey-sql", "folderUid": "folder-horey-other", "folderTitle": "Folder Horey Other", "version": 1}}


LIBRARY_ELEMENT = {"uid": "library-horey", "name": "Library Horey", "kind": 1, "type": "timeseries", "version": 2, "folderUid": "folder-horey",
                   "model": {"type": "timeseries", "title": "Library Horey", "datasource": INFLUX,
                             "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT mean(\"rx\") FROM \"net\" WHERE $timeFilter"}]},
                   "meta": {"folderName": "Folder Horey", "folderUid": "folder-horey", "connectedDashboards": 1, "created": "2026-01-01T00:00:00Z",
                            "createdBy": {"id": 1, "name": "user-horey@horey.com", "avatarUrl": "/avatar/horey"}}}

ALERT_RULES = [
    {"uid": "rule-horey-cpu", "title": "CPU high", "folderUID": "folder-horey", "ruleGroup": "group-horey", "condition": "C", "for": "5m",
     "noDataState": "NoData", "execErrState": "Error", "isPaused": False, "labels": {"team": "horey"}, "annotations": {"summary": "CPU high"},
     "notification_settings": {"receiver": "contact-point-horey"}, "updated": "2026-06-01T00:00:00Z",
     "data": [{"refId": "A", "datasourceUid": "ds-horey-influx", "relativeTimeRange": {"from": 600, "to": 0},
               "model": {"refId": "A", "query": "SELECT mean(\"usage\") FROM \"cpu\" WHERE $timeFilter", "rawQuery": True, "intervalMs": 1000, "maxDataPoints": 43200}},
              {"refId": "B", "datasourceUid": "__expr__", "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "last",
                                                                    "datasource": {"type": "__expr__", "uid": "__expr__"}}},
              {"refId": "C", "datasourceUid": "__expr__", "model": {"refId": "C", "type": "threshold", "expression": "B",
                                                                    "conditions": [{"evaluator": {"type": "gt", "params": [80]}}]}}]},
    {"uid": "rule-horey-sql", "title": "SQL rows", "folderUID": "folder-horey-other", "ruleGroup": "group-horey-sql", "condition": "A", "for": "0s",
     "noDataState": "OK", "execErrState": "Alerting", "isPaused": False, "labels": {}, "annotations": {},
     "data": [{"refId": "A", "datasourceUid": "ds-horey-pg", "relativeTimeRange": {"from": 300, "to": 0},
               "model": {"refId": "A", "rawSql": "SELECT now() AS time, count(*) AS value FROM incidents", "format": "time_series"}}]},
]

CONTACT_POINTS = [
    {"uid": "integration-horey-1", "name": "contact-point-horey", "type": "slack", "provenance": "",
     "settings": {"recipient": "#alerts-horey", "url": "[REDACTED]", "username": "grafana-horey"}, "disableResolveMessage": False},
    {"uid": "integration-horey-2", "name": "contact-point-horey-email", "type": "email", "settings": {"addresses": "user-horey@horey.com"}}]

POLICIES = {"receiver": "contact-point-horey", "group_by": ["alertname"],
            "routes": [{"receiver": "contact-point-horey-email", "object_matchers": [["team", "=", "horey"]]},
                       {"receiver": "contact-point-horey-gone", "object_matchers": [["team", "=", "other"]]}]}


class FakeGrafana:  # pylint: disable= too-many-instance-attributes, too-many-public-methods
    """
    The fake server. Attributes are the state; change them between snapshots.
    """

    def __init__(self, version: str = "12.2.1", clock: FakeClock | None = None) -> None:
        self.version = version
        self.commit = "commit-horey-1"
        self.edition = "Open Source"
        self.database = "ok"
        self.feature_toggles = {"nestedFolders": True, "kubernetesDashboards": True}
        self.plugins = copy.deepcopy(PLUGINS)
        self.datasources = copy.deepcopy(DATASOURCES)
        self.datasource_health = {"ds-horey-influx": ("OK", "Data source is working"), "ds-horey-pg": ("OK", "Database Connection OK"),
                                  "ds-horey-cw": ("ERROR", "AccessDenied: RequestID: 4f8a1b2c-3d4e-5f6a-7b8c-9d0e1f2a3b4c"),
                                  "ds-horey-es": ("OK", "Index OK")}
        self.folders = copy.deepcopy(FOLDERS)
        self.dashboards = {item["dashboard"]["uid"]: item for item in (status_dashboard(), cloudwatch_dashboard(), sql_dashboard())}
        self.library_elements = {"library-horey": copy.deepcopy(LIBRARY_ELEMENT)}
        self.alert_rules = copy.deepcopy(ALERT_RULES)
        self.group_intervals = {("folder-horey", "group-horey"): 60, ("folder-horey-other", "group-horey-sql"): 300}
        self.rule_states = {"rule-horey-cpu": ("inactive", "ok", ""), "rule-horey-sql": ("inactive", "error", "pq: column does not exist")}
        self.contact_points = copy.deepcopy(CONTACT_POINTS)
        self.policies = copy.deepcopy(POLICIES)
        self.mute_timings = [{"name": "mute-horey", "time_intervals": [{"weekdays": ["saturday"]}], "provenance": "api"}]
        self.templates = [{"name": "template-horey", "template": "{{ define \"horey\" }}horey{{ end }}"}]
        self.hosts = ["host-horey-1", "host-horey-2"]
        self.services = ["service-horey-1", "service-horey-2"]
        self.value_offsets: dict[str, float] = {}
        self.query_errors: dict[str, str] = {"missing_column": "pq: column \"missing_column\" does not exist (SQLSTATE 42703)"}
        self.no_data: set[str] = set()
        self.http_errors: dict[str, tuple[int, Any]] = {}
        self.permissions: dict[str, list[str]] | None = {"dashboards:read": ["dashboards:*"], "datasources:query": ["datasources:*"],
                                                          "datasources:read": ["datasources:*"], "alert.rules:read": ["folders:*"]}
        self.serve_v1beta1_folders = True
        self.user = {"id": 1, "login": "user-horey@horey.com"}
        self.credentials_valid = True
        self.unreachable = False
        self.calls: list[tuple[str, str, Any]] = []
        self.clock = clock
        self.seconds_per_request = 0.0
        self.sleep_per_query = 0.0
        self.eval_override: dict[str, Any] = {}
        self.serve_k8s_dashboards = True
        # Query text needle -> a list of failures used one per request ((status, payload) or an exception), then success.
        self.post_failures: dict[str, list[Any]] = {}
        # Query text needle -> a failure of every request.
        self.permanent_post_failures: dict[str, Any] = {}
        # Called with the dashboard uid on each GET of a dashboard, may change the state.
        self.on_dashboard_get: Any = None
        # Windows ending after this (epoch ms) return no frames: the live check sees no data.
        self.live_no_data_after_ms: int | None = None
        self.label_override: dict[str, str] | None = None
        self.value_field_name = "Value"
        self.value_step = 1.5
        self.max_points = 20

    @property
    def major(self) -> int:
        return int(self.version.split(".", maxsplit=1)[0])

    # Patching.

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "FakeGrafana":
        """
        Patch requests in horey.grafana_api.grafana_api.
        """

        monkeypatch.setattr("horey.grafana_api.grafana_api.requests.get", self.get)
        monkeypatch.setattr("horey.grafana_api.grafana_api.requests.post", self.post)
        for method in ("put", "delete", "patch"):
            monkeypatch.setattr(f"horey.grafana_api.grafana_api.requests.{method}",
                                lambda *_, method=method, **__: pytest.fail(f"a snapshot must not send {method.upper()}"))
        return self

    def _tick(self) -> None:
        if self.clock is not None:
            self.clock.current += self.seconds_per_request

    def get(self, url: str, params: Any = None, **_: Any) -> MagicMock:
        path = unquote(urlsplit(url).path)
        self.calls.append(("GET", path, copy.deepcopy(params)))
        self._tick()
        if self.unreachable:
            import requests  # pylint: disable= import-outside-toplevel
            raise requests.ConnectionError("connection refused")
        return self.reply(*self.route_get(path, params or {}))

    def post(self, url: str, data: Any = None, **_: Any) -> MagicMock:
        path = unquote(urlsplit(url).path)
        body = json.loads(data)
        self.calls.append(("POST", path, body))
        self._tick()
        if path not in ("/api/ds/query", "/api/v1/eval"):
            pytest.fail(f"a snapshot must not POST to {path}")
        if self.sleep_per_query:
            time.sleep(self.sleep_per_query)
        text = json.dumps(body)
        failure = next((failures.pop(0) for needle, failures in self.post_failures.items() if needle in text and failures), None)
        failure = failure or next((item for needle, item in self.permanent_post_failures.items() if needle in text), None)
        if isinstance(failure, BaseException):
            raise failure
        if isinstance(failure, tuple):
            return self.reply(*failure)
        if path == "/api/ds/query":
            return self.reply(*self.ds_query(body))
        return self.reply(*self.evaluate(body))

    @staticmethod
    def reply(status: int, payload: Any) -> MagicMock:
        response = MagicMock()
        response.status_code = status
        response.json.return_value = copy.deepcopy(payload)
        response.text = json.dumps(payload)
        response.raw = f"<raw {status}>"
        return response

    def requests_of(self, method: str, prefix: str = "") -> list[tuple[str, str, Any]]:
        return [call for call in self.calls if call[0] == method and call[1].startswith(prefix)]

    # GET routes.

    def route_get(self, path: str, params: dict[str, Any]) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements, too-many-branches
        for suffix, error in self.http_errors.items():
            if path.endswith(suffix):
                return error
        if not self.credentials_valid and path != "/api/health":
            return 401, {"message": "Unauthorized"}
        if path == "/api/health":
            return 200, {"database": self.database, "version": self.version, "commit": self.commit}
        if path == "/api/user":
            return 200, self.user
        if path == "/api/access-control/user/permissions":
            return (200, self.permissions) if self.permissions is not None else (404, {"message": "Not found"})
        if path == "/api/frontend/settings":
            return 200, self.frontend_settings()
        if path == "/api/plugins":
            return 200, self.plugins
        if path == "/api/datasources":
            return 200, [dict(datasource) for datasource in self.datasources]
        if path.startswith("/api/datasources/uid/"):
            return self.datasource_route(path[len("/api/datasources/uid/"):], params)
        if path.startswith("/apis/folder.grafana.app/"):
            return self.k8s_folders(path)
        if path == "/api/folders":
            return 200, [{"uid": folder["uid"], "title": folder["title"], **({"parentUid": folder["parentUid"]} if folder["parentUid"] else {})}
                         for folder in self.folders if folder["parentUid"] == params.get("parentUid")][(int(params.get("page", 1)) - 1) * int(params.get("limit", 1000)):][:int(params.get("limit", 1000))]
        if path.startswith("/apis/dashboard.grafana.app/"):
            return self.k8s_dashboards(path)
        if path == "/api/search":
            hits = [{"uid": uid, "title": item["dashboard"]["title"], "type": "dash-db", "tags": item["dashboard"].get("tags") or [],
                     "folderUid": item["meta"].get("folderUid")} for uid, item in sorted(self.dashboards.items())]
            return 200, hits if int(params.get("page", 1)) == 1 else []
        if path.startswith("/api/dashboards/uid/"):
            if self.on_dashboard_get is not None:
                self.on_dashboard_get(path.rsplit("/", 1)[-1])
            item = self.dashboards.get(path.rsplit("/", 1)[-1])
            return (200, item) if item else (404, {"message": "Dashboard not found"})
        if path.startswith("/api/library-elements/"):
            element = self.library_elements.get(path.rsplit("/", 1)[-1])
            return (200, {"result": element}) if element else (404, {"message": "library element could not be found"})
        return self.alerting_route(path)

    def frontend_settings(self) -> dict[str, Any]:
        return {"buildInfo": {"version": self.version, "commit": self.commit, "edition": self.edition, "env": "production", "buildstamp": 1},
                "featureToggles": dict(self.feature_toggles), "defaultDatasource": "influx-horey", "minRefreshInterval": "5s",
                "unifiedAlertingEnabled": True, "angularSupportEnabled": self.major < 12,
                "datasources": {datasource["name"]: {"uid": datasource["uid"], "type": datasource["type"], "name": datasource["name"],
                                                     "isDefault": datasource.get("isDefault", False), "jsonData": datasource.get("jsonData", {})}
                                for datasource in self.datasources}}

    def datasource_route(self, rest: str, params: dict[str, Any]) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements
        uid, _, sub = rest.partition("/")
        datasource = next((item for item in self.datasources if item["uid"] == uid), None)
        if datasource is None:
            return 404, {"message": "Data source not found"}
        if not sub:
            return 200, {**datasource, "version": 1, "secureJsonFields": {"password": True, "basicAuthPassword": False}}
        if sub == "health":
            status, message = self.datasource_health.get(uid, ("OK", "ok"))
            return (200 if status == "OK" else 400), {"status": status, "message": message}
        if sub.startswith("resources/"):
            endpoint = sub[len("resources/"):]
            if endpoint == "regions":
                return 200, [{"value": "us-east-1"}, {"value": "us-west-2"}]
            if endpoint == "dimension-values":
                return 200, [{"value": service} for service in self.services]
            if endpoint == "log-groups":
                return 200, [{"value": {"arn": f"arn:aws:logs:us-east-1:123456789012:log-group:/ecs/horey-{index}", "name": f"/ecs/horey-{index}"}}
                             for index in (1, 2)]
        del params
        return 404, {"message": "Not found"}

    def k8s_folders(self, path: str) -> tuple[int, Any]:
        version = path.split("/")[3]
        if (version == "v1" and self.major < 13) or (version == "v1beta1" and not self.serve_v1beta1_folders):
            return K8S_NOT_FOUND
        return 200, {"items": [{"metadata": {"name": folder["uid"], "annotations": {"grafana.app/folder": folder["parentUid"]} if folder["parentUid"] else {}},
                                "spec": {"title": folder["title"]}} for folder in self.folders], "metadata": {}}

    def k8s_dashboards(self, path: str) -> tuple[int, Any]:
        version = path.split("/")[3]
        if (version == "v1" and self.major < 13) or not self.serve_k8s_dashboards:
            return K8S_NOT_FOUND
        return 200, {"items": [{"metadata": {"name": uid, "annotations": {"grafana.app/folder": item["meta"].get("folderUid")}},
                                "spec": item["dashboard"]} for uid, item in sorted(self.dashboards.items())], "metadata": {}}

    def alerting_route(self, path: str) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements
        k8s = self.major >= 13
        if path.startswith("/apis/rules.alerting.grafana.app/v1beta1/namespaces/default/alertrules"):
            if not k8s:
                return K8S_NOT_FOUND
            name = path.rsplit("/alertrules", 1)[-1].strip("/")
            items = [self.k8s_rule(rule) for rule in self.alert_rules]
            if name:
                item = next((rule for rule in items if rule["metadata"]["name"] == name), None)
                return (200, item) if item else (404, {"message": "not found"})
            return 200, {"items": items, "metadata": {}}
        if path == "/api/v1/provisioning/alert-rules":
            return 200, self.alert_rules
        if path.startswith("/api/v1/provisioning/alert-rules/"):
            rule = next((item for item in self.alert_rules if item["uid"] == path.rsplit("/", 1)[-1]), None)
            return (200, rule) if rule else (404, {"message": "not found"})
        if path.startswith("/api/v1/provisioning/folder/"):
            parts = path.split("/")
            return 200, {"title": parts[7], "folderUid": parts[5], "interval": self.group_intervals.get((parts[5], parts[7]), 60), "rules": []}
        if path == "/api/prometheus/grafana/api/v1/rules":
            return 200, {"data": {"groups": [{"name": "group-horey", "file": "Folder Horey", "rules": [
                {"name": uid, "state": state, "health": health, "lastError": error, "labels": {"__alert_rule_uid__": uid}, "alerts": []}
                for uid, (state, health, error) in sorted(self.rule_states.items())]}]}}
        notifications = "/apis/notifications.alerting.grafana.app/v1beta1/namespaces/default/"
        if path.startswith(notifications):
            if not k8s:
                return K8S_NOT_FOUND
            return 200, self.k8s_notifications(path[len(notifications):])
        provisioning = {"/api/v1/provisioning/contact-points": self.contact_points, "/api/v1/provisioning/policies": self.policies,
                        "/api/v1/provisioning/mute-timings": self.mute_timings, "/api/v1/provisioning/templates": self.templates}
        if path in provisioning:
            return 200, provisioning[path]
        return 404, {"message": f"Not found: {path}"}

    def k8s_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        expressions = {}
        for query in rule["data"]:
            expression: dict[str, Any] = {"model": {key: value for key, value in query["model"].items() if key not in ("intervalMs", "maxDataPoints")}}
            if query["datasourceUid"] == "__expr__":
                expression["model"]["datasource"] = {"type": "__expr__", "uid": "__expr__"}
            else:
                expression["datasourceUID"] = query["datasourceUid"]
                expression["relativeTimeRange"] = {"from": f"{query['relativeTimeRange']['from']}s", "to": f"{query['relativeTimeRange']['to']}s"}
            if query["refId"] == rule["condition"]:
                expression["source"] = True
            expressions[query["refId"]] = expression
        settings = rule.get("notification_settings")
        return {"apiVersion": "rules.alerting.grafana.app/v1beta1", "kind": "AlertRule",
                "metadata": {"name": rule["uid"], "annotations": {"grafana.app/folder": rule["folderUID"], "grafana.app/updatedTimestamp": rule.get("updated")},
                             "labels": {"grafana.app/folder": rule["folderUID"], "grafana.com/group": rule["ruleGroup"], "grafana.com/group-index": "0"}},
                "spec": {"title": rule["title"], "trigger": {"interval": f"{self.group_intervals.get((rule['folderUID'], rule['ruleGroup']), 60)}s"},
                         "for": rule["for"], "noDataState": rule["noDataState"], "execErrState": rule["execErrState"], "paused": rule["isPaused"],
                         "labels": rule["labels"], "annotations": rule["annotations"], "expressions": expressions,
                         **({"notificationSettings": {"type": "SimplifiedRouting", "receiver": settings["receiver"]}} if settings else {})}}

    def k8s_notifications(self, resource: str) -> dict[str, Any]:
        if resource == "receivers":
            grouped: dict[str, list[dict[str, Any]]] = {}
            for entry in self.contact_points:
                grouped.setdefault(entry["name"], []).append({"uid": entry["uid"], "type": entry["type"], "disableResolveMessage": bool(entry.get("disableResolveMessage")),
                                                              "settings": {key: value for key, value in entry["settings"].items() if value != "[REDACTED]"},
                                                              "secureFields": {key: True for key, value in entry["settings"].items() if value == "[REDACTED]"}})
            return {"items": [{"metadata": {"name": f"uid-{name}"}, "spec": {"title": name, "integrations": integrations}} for name, integrations in grouped.items()],
                    "metadata": {}}
        if resource == "routingtrees":
            return {"items": [{"metadata": {"name": "user-defined"}, "spec": {"defaults": {"receiver": self.policies["receiver"], "group_by": self.policies["group_by"]},
                                                                              "routes": [{"receiver": route["receiver"],
                                                                                          "matchers": [{"label": matcher[0], "type": matcher[1], "value": matcher[2]} for matcher in route["object_matchers"]]}
                                                                                         for route in self.policies["routes"]]}}], "metadata": {}}
        if resource == "timeintervals":
            return {"items": [{"metadata": {"name": f"uid-{item['name']}"}, "spec": {"name": item["name"], "time_intervals": item["time_intervals"]}}
                              for item in self.mute_timings], "metadata": {}}
        if resource == "templategroups":
            return {"items": [{"metadata": {"name": item["name"]}, "spec": {"title": item["name"], "content": item["template"]}} for item in self.templates],
                    "metadata": {}}
        return {"items": [], "metadata": {}}

    # Queries.

    @staticmethod
    def milliseconds(value: Any) -> int:
        """Epoch milliseconds of a /api/ds/query time: digits, or Grafana's relative syntax as Grafana accepts it."""
        from horey.grafana_api.time_utils import to_unix_milliseconds  # pylint: disable= import-outside-toplevel
        return int(value) if str(value).isdigit() else to_unix_milliseconds(str(value).split("/", maxsplit=1)[0])

    def ds_query(self, body: dict[str, Any]) -> tuple[int, Any]:
        results, failed = {}, False
        for query in body["queries"]:
            result = self.query_result(query, self.milliseconds(body["from"]), self.milliseconds(body["to"]), body["queries"])
            failed = failed or "error" in result
            results[query["refId"]] = result
        return (400 if failed else 200), {"results": results}

    def query_text(self, query: dict[str, Any]) -> str:
        return str(query.get("query") or query.get("rawSql") or query.get("expression") or query.get("metricName") or "")

    def query_result(self, query: dict[str, Any], start: int, end: int, queries: list[dict[str, Any]]) -> dict[str, Any]:  # pylint: disable= too-many-return-statements, too-many-locals
        datasource = query.get("datasource") or {}
        text = self.query_text(query)
        for needle, message in self.query_errors.items():
            if needle in text or needle == datasource.get("uid"):
                return {"error": message, "status": 400, "frames": []}
        if any(needle in text for needle in self.no_data):
            return {"frames": [], "status": 200}
        if self.live_no_data_after_ms is not None and end > self.live_no_data_after_ms:
            return {"frames": [], "status": 200}
        if datasource.get("type") == "__expr__":
            return {"frames": [frame("", [("Time", "time", [start]), (query["refId"], "number", [2.0])])], "status": 200}
        if text.startswith("SHOW TAG VALUES"):
            return {"frames": [frame("cpu", [("key", "string", ["host"] * len(self.hosts)), ("value", "string", list(self.hosts))])], "status": 200}
        if datasource.get("type") == "cloudwatch" and query.get("queryMode") == "Logs":
            return {"frames": [frame("logs", [("@timestamp", "time", [end - 1000, end - 2000]), ("@message", "string", ["login user-horey@horey.com", "ok"])],
                                     meta={"preferredVisualisationType": "logs"})], "status": 200}
        offset = self.value_offsets.get(datasource.get("uid", ""), 0.0)
        step = max(int(query.get("intervalMs") or 60000), (end - start) // 20 or 1)
        times = list(range(start - start % step, end, step))[:self.max_points]
        base = seed(datasource.get("uid"), text, query.get("dimensions")) % 1000
        values = [round(base + index * self.value_step, 6) + offset for index in range(len(times))]
        labels = (self.label_override or {"host": "host-horey-1"}) if datasource.get("type") == "influxdb" else None
        if datasource.get("type") == "cloudwatch":
            labels = {"ServiceName": ",".join(query.get("dimensions", {}).get("ServiceName") or [])}
        fields = [("Time", "time", times), (self.value_field_name, "number", values)]
        if datasource.get("type") == "grafana-postgresql-datasource" and query.get("format") == "table":
            fields.append(("host", "string", ["host-horey-1"] * len(times)))
        del queries
        return {"frames": [frame(text[:30], fields, labels=labels, meta={"executedQueryString": text})], "status": 200}

    def evaluate(self, body: dict[str, Any]) -> tuple[int, Any]:
        if self.eval_override:
            return self.eval_override["status"], self.eval_override["payload"]
        now_ms = round(datetime.datetime.fromisoformat(body["now"].replace("Z", "+00:00")).timestamp() * 1000)
        results = {}
        for query in body["data"]:
            if query.get("datasourceUid") == "__expr__":
                results[query["refId"]] = {"frames": [frame("", [(query["refId"], "number", [0])], labels={"host": "host-horey-1"})], "status": 200}
            else:
                model = {key: value for key, value in query["model"].items() if key not in ("intervalMs", "maxDataPoints")}
                results[query["refId"]] = self.query_result({**model, "datasource": {"uid": query["datasourceUid"],
                                                                                              "type": next((item["type"] for item in self.datasources if item["uid"] == query["datasourceUid"]), None)}},
                                                            now_ms - 1000 * int((query.get("relativeTimeRange") or {}).get("from") or 0), now_ms, [])
        return 200, {"results": results}


def make_api(token: str | None = "token-horey") -> Any:
    """
    A GrafanaAPI of the fake.
    """

    from horey.grafana_api.grafana_api import GrafanaAPI  # pylint: disable= import-outside-toplevel
    configuration = MagicMock(server_address=URL, token=token, user="user-horey", password="password-horey")
    return GrafanaAPI(configuration)


@pytest.fixture(name="clock")
def fixture_clock() -> FakeClock:
    """A fixed now and a monotonic clock the fake advances."""
    return FakeClock()


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> FakeGrafana:
    """A Grafana 12.2.1 with the fixture dashboards."""
    monkeypatch.setattr("horey.snapshot_contract.timeutil.utc_now", lambda: NOW)
    return FakeGrafana("12.2.1", clock).install(monkeypatch)


@pytest.fixture(name="storage")
def fixture_storage(tmp_path: Any) -> Any:
    """A snapshot storage in a temporary directory."""
    from horey.grafana_api.snapshot_storage import SnapshotStorage  # pylint: disable= import-outside-toplevel
    return SnapshotStorage(tmp_path / "snapshots")


def snapshotter(storage: Any, clock: FakeClock, **kwargs: Any) -> Any:
    """A snapshotter of the fake."""
    from horey.grafana_api.snapshot import GrafanaSnapshotter  # pylint: disable= import-outside-toplevel
    return GrafanaSnapshotter(make_api(), storage, configuration_name="grafana_api_configuration.json", clock=clock, **kwargs)


def read(storage: Any, snapshot_id: str, path: str) -> Any:
    """A file of a snapshot."""
    return storage.read_json(snapshot_id, path)


def without_timing(value: Any) -> Any:
    """A document without its "timing" (durations and attempts are not deterministic)."""
    if isinstance(value, dict):
        return {key: without_timing(item) for key, item in value.items() if key != "timing"}
    if isinstance(value, list):
        return [without_timing(item) for item in value]
    return value
