"""
Testing the horey.grafana_api MCP tools for debugging production problems, and the fixes of the existing tools.
Offline: requests get/post are mocked through the `http` fixture (put, delete and patch fail the test: every tool is
read only), the tools are called through MCPServer.
"""

import asyncio
import copy
import datetime
import json
from pathlib import Path
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.grafana_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring, too-many-lines

URL = "https://grafana.horey.com"
NOW = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
MIDNIGHT_MS = 1767225600000
DAY_MS = 86400000
DS_QUERY = "/api/ds/query"
DATASOURCES_PATH = "/api/datasources"
CW_RESOURCES = "/api/datasources/uid/cw-horey/resources"
RECEIVERS_PATH = "/apis/notifications.alerting.grafana.app/v1beta1/namespaces/default/receivers"
ALERT_RULES_PATH = "/apis/rules.alerting.grafana.app/v1beta1/namespaces/default/alertrules"
LOG_GROUP_ARNS = ["arn:aws:logs:us-east-1:123456789012:log-group:/ecs/horey-1",
                  "arn:aws:logs:us-east-1:123456789012:log-group:/ecs/horey-2"]
SECRETS = ["user-horey@horey.com", "token-horey", "password-horey", "access-key-horey", "hooks.horey.com", "webhook.horey.com"]

INFLUX_DATASOURCE = {"id": 1, "uid": "ds-horey", "name": "influx-horey", "type": "influxdb", "jsonData": {}}
CLOUDWATCH_DATASOURCE = {"id": 2, "uid": "cw-horey", "name": "cloudwatch-horey", "type": "cloudwatch", "jsonData": {}}
ELASTIC_DATASOURCE = {"id": 3, "uid": "es-horey", "name": "elastic-horey", "type": "elasticsearch", "jsonData": {}}
DATASOURCES = [INFLUX_DATASOURCE, CLOUDWATCH_DATASOURCE, ELASTIC_DATASOURCE]


def frame(name: str, *columns: tuple[str, str, list[Any]], labels: dict[str, str] | None = None) -> dict[str, Any]:
    return {"schema": {"name": name, "fields": [{"name": column, "type": column_type,
                                                 **({"labels": labels} if labels and column_type == "number" else {})}
                                                for column, column_type, _ in columns]},
            "data": {"values": [values for _, _, values in columns]}}


TIME_SERIES = frame("series-horey", ("Time", "time", [MIDNIGHT_MS, MIDNIGHT_MS + 60000]), ("Value", "number", [10.0, 20.0]))

ECS_DASHBOARD = {
    "dashboard": {
        "uid": "dashboard-horey-ecs", "title": "Dashboard Horey ECS", "time": {"from": "now-6h", "to": "now"},
        "templating": {"list": [
            {"name": "service", "type": "query", "multi": True, "includeAll": True, "refresh": 1,
             "datasource": {"uid": "cw-horey", "type": "cloudwatch"},
             "current": {"text": "service-horey-stale", "value": "service-horey-stale"},
             "query": {"queryType": "dimensionValues", "region": "us-east-1", "namespace": "AWS/ECS", "metricName": "CPUUtilization",
                       "dimensionKey": "ServiceName", "dimensionFilters": {"ClusterName": "cluster-horey"}}},
            {"name": "log_group", "type": "query", "multi": True, "includeAll": True, "refresh": 1, "options": [],
             "datasource": {"uid": "cw-horey", "type": "cloudwatch"}, "current": {"text": "All", "value": "$__all"},
             "query": {"queryType": "logGroups", "region": "us-east-1", "logGroupPrefix": "/ecs/horey"}},
            {"name": "cluster", "type": "custom", "current": {"value": "cluster-horey"}, "query": "cluster-horey,cluster-horey-2"},
            {"name": "legacy_service", "type": "query", "datasource": {"uid": "cw-horey", "type": "cloudwatch"},
             "current": {"value": "service-horey-1"},
             "query": "dimension_values(us-east-1, AWS/ECS, CPUUtilization, ServiceName, {\"ClusterName\": \"$cluster\"})"},
            {"name": "region", "type": "query", "datasource": {"uid": "cw-horey", "type": "cloudwatch"},
             "current": {"value": "us-east-1"}, "query": "regions()"},
            {"name": "index", "type": "query", "datasource": {"uid": "es-horey", "type": "elasticsearch"},
             "current": {"value": "index-horey"}, "query": "{\"find\": \"terms\"}"}]},
        "panels": [
            {"id": 1, "type": "timeseries", "title": "CPU", "datasource": {"uid": "cw-horey", "type": "cloudwatch"},
             "targets": [{"refId": "A", "queryMode": "Metrics", "namespace": "AWS/ECS", "metricName": "CPUUtilization",
                          "dimensions": {"ServiceName": "$service", "ClusterName": "cluster-horey"}, "statistic": "Average",
                          "region": "us-east-1", "period": "300", "metricQueryType": 0, "metricEditorMode": 0}]},
            {"id": 3, "type": "logs", "title": "Logs", "datasource": {"uid": "cw-horey", "type": "cloudwatch"},
             "targets": [{"refId": "A", "queryMode": "Logs", "expression": "fields @timestamp, @message | limit 20",
                          "logGroups": [{"arn": "$log_group", "name": "$log_group"}], "region": "us-east-1"}]}]},
    "meta": {"url": "/d/dashboard-horey-ecs/dashboard-horey-ecs", "folderTitle": "Folder Horey", "folderUid": "folder-horey"},
}

BUILDER_TARGET_B = {
    "refId": "B", "rawQuery": False, "measurement": "disk", "policy": "default", "orderByTime": "ASC", "resultFormat": "time_series",
    "select": [[{"type": "field", "params": ["await"]}, {"type": "mean", "params": []}]],
    "tags": [{"key": "host", "operator": "=~", "value": "/^$host$/"}],
    "groupBy": [{"type": "time", "params": ["$__interval"]}, {"type": "fill", "params": ["null"]}]}

INFLUX_DASHBOARD = {
    "dashboard": {
        "uid": "dashboard-horey-influx", "title": "Dashboard Horey Influx", "time": {"from": "now-1h", "to": "now"},
        "templating": {"list": [
            {"name": "host", "type": "query", "multi": True, "includeAll": True, "datasource": {"uid": "ds-horey", "type": "influxdb"},
             "current": {"text": ["host-horey-1"], "value": ["host-horey-1"]}, "sort": 1, "regex": "/host-(?<value>horey-\\d+)/",
             "query": "SHOW TAG VALUES FROM \"cpu\" WITH KEY = \"host\" WHERE region = '$region'"},
            {"name": "region", "type": "custom", "current": {"value": "region-horey"}, "query": "region-horey,region-horey-2"}]},
        "panels": [{"id": 2, "type": "timeseries", "title": "Disk", "datasource": {"uid": "ds-horey", "type": "influxdb"}, "targets": [
            {"refId": "A", "rawQuery": True, "alias": "cpu-horey", "policy": "default", "select": [[{"type": "field", "params": ["value"]}]],
             "query": "SELECT mean(\"usage\") FROM \"cpu\" WHERE \"host\" =~ /^$host$/ AND $timeFilter"},
            BUILDER_TARGET_B,
            {"refId": "C", "rawQuery": True, "query": "SELECT broken FROM \"nowhere-horey\""},
            {"refId": "D", "hide": True, "rawQuery": True, "query": "SELECT hidden"}]}]},
    "meta": {},
}


def response(payload: Any, status_code: int = 200) -> MagicMock:
    ret = MagicMock()
    ret.status_code = status_code
    ret.json.return_value = copy.deepcopy(payload)
    ret.text = json.dumps(payload)
    ret.raw = f"<raw response {status_code}>"
    return ret


def reply(spec: Any) -> MagicMock:
    """A payload, or (status code, payload)."""
    return response(spec[1], spec[0]) if isinstance(spec, tuple) else response(spec)


@pytest.fixture(name="http")
def fixture_http(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """
    http["get"] / http["post"]: {url suffix: payload, (status, payload) or a callable of the params / body}, first match
    wins. Calls are recorded in http["gets"] (url, params) and http["posts"] (url, body). Unmatched: 404.
    """

    http: dict[str, Any] = {"get": {}, "post": {}, "gets": [], "posts": []}

    def handle(routes: dict[str, Any], url: str, argument: Any) -> MagicMock:
        for suffix, spec in routes.items():
            if url.endswith(suffix):
                return reply(spec(argument) if callable(spec) else spec)
        return response({"message": "not found"}, 404)

    def get(url: str, params: Any = None, **_: Any) -> MagicMock:
        http["gets"].append((url, copy.deepcopy(params)))
        return handle(http["get"], url, params)

    def post(url: str, data: Any = None, **_: Any) -> MagicMock:
        body = json.loads(data)
        http["posts"].append((url, body))
        return handle(http["post"], url, body)

    monkeypatch.setattr("horey.grafana_api.grafana_api.requests.get", get)
    monkeypatch.setattr("horey.grafana_api.grafana_api.requests.post", post)
    for method in ["put", "delete", "patch"]:
        monkeypatch.setattr(f"horey.grafana_api.grafana_api.requests.{method}",
                            lambda *_, method=method, **__: pytest.fail(f"read only tools must not send {method.upper()}"))
    monkeypatch.setattr("horey.snapshot_contract.timeutil.utc_now", lambda: NOW)
    return http


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, http: dict[str, Any]) -> MCPServer:
    del http
    (tmp_path / "grafana_api_configuration.json").write_text(json.dumps({"server_address": URL, "token": "token-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "grafana_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"grafana_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


def call_error(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> str:
    with pytest.raises(ToolError) as error_info:
        asyncio.run(mcp_server.call_tool(f"grafana_api_{tool_name}", arguments))
    return str(error_info.value)


def assert_no_secrets(result: Any) -> None:
    text = json.dumps(result)
    for secret in SECRETS:
        assert secret not in text, f"{secret} leaked"


# Fixes of the existing tools.

@pytest.mark.unit
def test_get_panel_data_cloudwatch_multi_value_dimension_is_a_list(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # 1a: the dimension was sent as the regex "(a|b)" and CloudWatch returned no rows.
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = ECS_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [TIME_SERIES]}}}
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=1,
                  variables={"service": ["service-horey-1", "service-horey-2"]})
    query = http["posts"][0][1]["queries"][0]
    assert query["dimensions"] == {"ServiceName": ["service-horey-1", "service-horey-2"], "ClusterName": "cluster-horey"}
    assert query["datasource"] == {"uid": "cw-horey", "type": "cloudwatch"}
    assert result["resolved_variables"] == {"service": ["service-horey-1", "service-horey-2"]}
    assert result["results"]["A"]["label"] == "AWS/ECS CPUUtilization"
    assert result["no_data_ref_ids"] == [] and "queries" not in result


@pytest.mark.unit
def test_get_panel_data_cloudwatch_log_groups_all_is_resolved(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # 1b: $__all of a query variable was sent as "()" and CloudWatch Logs answered 400.
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = ECS_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["get"][f"{CW_RESOURCES}/log-groups"] = [{"value": {"arn": arn, "name": arn.rsplit(":", 1)[-1]}, "accountId": "123456789012"}
                                                 for arn in LOG_GROUP_ARNS]
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [frame("logs", ("@message", "string", ["line-horey"]))]}}}
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=3)
    assert (f"{URL}{CW_RESOURCES}/log-groups", {"region": "us-east-1", "logGroupNamePrefix": "/ecs/horey",
                                                "listAllLogGroups": "true"}) in http["gets"]
    query = http["posts"][0][1]["queries"][0]
    # B2: Grafana sends logGroups[].name to StartQuery as logGroupNames: the name, not the ARN.
    assert query["logGroups"] == [{"arn": arn, "name": arn.rsplit(":", 1)[-1]} for arn in LOG_GROUP_ARNS]
    assert result["resolved_variables"] == {"log_group": LOG_GROUP_ARNS}
    assert result["results"]["A"]["frames"][0]["rows"] == [["line-horey"]]


@pytest.mark.unit
def test_get_panel_data_unresolvable_all_sends_no_query(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    dashboard = {"dashboard": {"uid": "dashboard-horey-es", "templating": {"list": [
        {"name": "index", "type": "query", "includeAll": True, "multi": True, "current": {"value": "$__all"},
         "datasource": {"uid": "es-horey", "type": "elasticsearch"}, "query": "{\"find\": \"terms\"}"}]},
        "panels": [{"id": 1, "datasource": {"uid": "ds-horey", "type": "influxdb"},
                    "targets": [{"refId": "A", "rawQuery": True, "query": "SELECT * FROM \"$index\""}]}]}}
    http["get"]["/api/dashboards/uid/dashboard-horey-es"] = dashboard
    http["get"][DATASOURCES_PATH] = DATASOURCES
    error = call_error(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-es", panel_id=1)
    assert ("Variable index is $__all and its values could not be resolved (Variable index: query variables of data source type "
            "'elasticsearch' are not supported") in error
    assert "pass variables={'index': [...]}, see get_variable_options" in error
    assert not http["posts"], "no query is built from an unresolved value"


@pytest.mark.unit
def test_get_panel_data_partial_failure_and_no_data(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # 1d: one failing target made the whole tool fail, 33 of 36 refIds were empty.
    http["get"]["/api/dashboards/uid/dashboard-horey-influx"] = INFLUX_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["post"][DS_QUERY] = (400, {"results": {"A": {"frames": [TIME_SERIES]}, "B": {"frames": []},
                                                "C": {"error": "InfluxDB returned error: error-horey", "status": 400}}})
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-influx", panel_id=2)
    body = http["posts"][-1][1]
    assert [query["refId"] for query in body["queries"]] == ["A", "B", "C"], "hidden targets are not sent"
    assert body["queries"][0]["query"] == "SELECT mean(\"usage\") FROM \"cpu\" WHERE \"host\" =~ /^host-horey-1$/ AND $timeFilter"
    assert body["from"] == "now-1h"
    assert set(result["results"]) == {"A", "C"}
    assert result["results"]["A"]["label"] == "cpu-horey"
    assert result["results"]["C"] == {"label": "SELECT broken FROM \"nowhere-horey\"", "frames": [],
                                      "error": "InfluxDB returned error: error-horey"}
    assert result["no_data_ref_ids"] == ["B"]
    assert result["queries"] == {
        "B": {"refId": "B", "measurement": "disk", "select": ["mean(await)"], "tags": "host =~ /^host-horey-1$/",
              "groupBy": ["time($__interval)", "fill(null)"]},
        "C": {"refId": "C", "query": "SELECT broken FROM \"nowhere-horey\""}}
    # region is used by host's option query, which checks the saved host value against the options (B3).
    assert result["resolved_variables"] == {"host": ["host-horey-1"], "region": "region-horey"}
    full = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-influx", panel_id=2, include_queries=True)
    assert [query["refId"] for query in full["queries"]] == ["A", "B", "C"]
    assert "maxDataPoints" not in full["queries"][0] and full["queries"][1]["policy"] == "default"


@pytest.mark.unit
def test_query_datasource_partial_failure_and_errors(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/datasources/uid/ds-horey"] = INFLUX_DATASOURCE
    http["post"][DS_QUERY] = (400, {"results": {"A": {"error": "error-horey", "status": 400}}})
    result = call(mcp_server, "query_datasource", datasource_uid="ds-horey", query="SELECT 1", time_from="2026-01-01T00:00:00Z")
    assert result["results"] == {"A": {"frames": [], "error": "error-horey"}}
    assert http["posts"][0][1]["from"] == str(MIDNIGHT_MS)
    http["post"][DS_QUERY] = (500, {"message": "Query data error"})
    assert "Query data error" in call_error(mcp_server, "query_datasource", datasource_uid="ds-horey", query="SELECT 1")
    assert "use query_datasources" in call_error(mcp_server, "query_datasource", datasource_uid="__expr__", query="$A > 0")
    assert "Invalid time 'yesterday'" in call_error(mcp_server, "query_datasource", datasource_uid="ds-horey", query="SELECT 1",
                                                    time_from="yesterday")


def builder_target(index: int) -> dict[str, Any]:
    return {**copy.deepcopy(BUILDER_TARGET_B), "refId": f"T{index}", "measurement": f"influxdb_measurement_horey_{index}",
            "alias": f"$tag_host influxdb_measurement_horey_{index}",
            "groupBy": [{"type": "time", "params": ["$__interval"]}, {"type": "tag", "params": ["host"]}, {"type": "fill", "params": ["null"]}]}


@pytest.mark.unit
def test_get_dashboard_stays_under_the_size_limit(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # 1c: 7 panels x 36 builder targets gave 97,380 characters.
    panels = [{"id": panel, "type": "timeseries", "title": f"Panel {panel}", "datasource": {"uid": "ds-horey", "type": "influxdb"},
               "targets": [builder_target(index) for index in range(36)]} for panel in range(1, 8)]
    http["get"]["/api/dashboards/uid/dashboard-horey-big"] = {"dashboard": {"uid": "dashboard-horey-big", "title": "Big", "panels": panels},
                                                             "meta": {}}
    result = call(mcp_server, "get_dashboard", uid="dashboard-horey-big")
    assert len(json.dumps(result)) < 25000
    assert result["panels"][0] == {"id": 1, "title": "Panel 1", "type": "timeseries",
                                   "datasource": {"uid": "ds-horey", "type": "influxdb"}, "target_count": 36}
    assert "panel_id" in result["note"]
    single = call(mcp_server, "get_dashboard", uid="dashboard-horey-big", panel_id=3)
    assert len(json.dumps(single)) < 25000
    assert [panel["id"] for panel in single["panels"]] == [3]
    assert len(single["panels"][0]["targets"]) == 36
    assert single["panels"][0]["targets"][0] == {
        "refId": "T0", "measurement": "influxdb_measurement_horey_0", "select": ["mean(await)"], "tags": "host =~ /^$host$/",
        "groupBy": ["time($__interval)", "tag(host)", "fill(null)"], "alias": "$tag_host influxdb_measurement_horey_0"}


@pytest.mark.unit
def test_get_dashboard_compact_targets(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    targets = [
        {"refId": "A", "rawQuery": True, "query": "SELECT 1", "select": [[{"type": "field", "params": ["value"]}]], "policy": "default",
         "resultFormat": "time_series", "orderByTime": "ASC", "alias": "alias-horey"},
        {"refId": "B", "datasource": {"uid": "cw-horey", "type": "cloudwatch"}, "queryMode": "Metrics", "namespace": "AWS/ECS",
         "metricName": "CPUUtilization", "dimensions": {"ServiceName": ["service-horey"]}, "statistic": "Average",
         "region": "us-east-1", "id": "", "label": "", "hide": False},
        {"refId": "C", "datasource": {"uid": "testdata-horey", "type": "grafana-testdata-datasource"}, "scenarioId": "random_walk",
         "seriesCount": 2, "csvContent": "x" * 300, "nested": {"a": 1}, "hide": True},
        {"refId": "D", "datasource": {"uid": "ds-horey", "type": "influxdb"}, "rawQuery": True, "query": "SELECT 2"}]
    http["get"]["/api/dashboards/uid/dashboard-horey-mixed"] = {"dashboard": {"uid": "dashboard-horey-mixed", "panels": [
        {"id": 1, "type": "timeseries", "title": "Mixed", "datasource": {"uid": "ds-horey", "type": "influxdb"}, "targets": targets}]},
        "meta": {}}
    result = call(mcp_server, "get_dashboard", uid="dashboard-horey-mixed", panel_id=1)
    assert result["panels"][0]["targets"] == [
        {"refId": "A", "query": "SELECT 1", "alias": "alias-horey"},
        {"refId": "B", "datasource": {"uid": "cw-horey", "type": "cloudwatch"}, "queryMode": "Metrics", "namespace": "AWS/ECS",
         "metricName": "CPUUtilization", "dimensions": {"ServiceName": ["service-horey"]}, "statistic": "Average", "region": "us-east-1"},
        {"refId": "C", "hide": True, "datasource": {"uid": "testdata-horey", "type": "grafana-testdata-datasource"},
         "scenarioId": "random_walk", "seriesCount": 2},
        {"refId": "D", "query": "SELECT 2"}]
    assert "panel ids: [1]" in call_error(mcp_server, "get_dashboard", uid="dashboard-horey-mixed", panel_id=9)
    raw = call(mcp_server, "get_dashboard", uid="dashboard-horey-mixed", raw=True, panel_id=1)
    assert raw["panel"]["targets"] == targets


# New tools.

@pytest.mark.unit
def test_get_variable_options_cloudwatch_dimension_values(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # 1e: the saved default was not a valid value.
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = ECS_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["get"][f"{CW_RESOURCES}/dimension-values"] = [{"value": "service-horey-1"}, {"value": "service-horey-2"}]
    result = call(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="service")
    assert result["options"] == [{"text": "service-horey-1", "value": "service-horey-1"}, {"text": "service-horey-2", "value": "service-horey-2"}]
    assert (result["current"], result["current_is_valid"], result["truncated"], result["option_count"]) == \
        ({"text": "service-horey-stale", "value": "service-horey-stale"}, False, False, 2)
    assert http["gets"][-1] == (f"{URL}{CW_RESOURCES}/dimension-values", {
        "region": "us-east-1", "namespace": "AWS/ECS", "metricName": "CPUUtilization", "dimensionKey": "ServiceName",
        "dimensionFilters": json.dumps({"ClusterName": ["cluster-horey"]})})


@pytest.mark.unit
def test_get_variable_options_cloudwatch_legacy_queries(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = ECS_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["get"][f"{CW_RESOURCES}/dimension-values"] = [{"value": "service-horey-1"}]
    http["get"][f"{CW_RESOURCES}/regions"] = [{"value": {"name": "us-east-1"}}, {"value": {"name": "eu-west-1"}}]
    http["get"][f"{CW_RESOURCES}/log-groups"] = [{"value": {"arn": LOG_GROUP_ARNS[0], "name": "/ecs/horey-1"}}]
    result = call(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="legacy_service",
                  variables={"cluster": "cluster-horey-2"})
    assert result["options"] == [{"text": "service-horey-1", "value": "service-horey-1"}] and result["current_is_valid"] is True
    assert http["gets"][-1][1] == {"region": "us-east-1", "namespace": "AWS/ECS", "metricName": "CPUUtilization",
                                   "dimensionKey": "ServiceName", "dimensionFilters": json.dumps({"ClusterName": ["cluster-horey-2"]})}
    regions = call(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="region")
    assert [option["value"] for option in regions["options"]] == ["us-east-1", "eu-west-1"]
    assert http["gets"][-1] == (f"{URL}{CW_RESOURCES}/regions", None)
    log_groups = call(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="log_group")
    assert log_groups["options"] == [{"text": "/ecs/horey-1", "value": LOG_GROUP_ARNS[0]}] and log_groups["current_is_valid"] is True


@pytest.mark.unit
def test_get_variable_options_influxdb_query_regex_sort_and_limit(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/dashboards/uid/dashboard-horey-influx"] = INFLUX_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [frame(
        "cpu", ("key", "string", ["host", "host", "host"]), ("value", "string", ["host-horey-2", "host-horey-1", "other"]))]}}}
    result = call(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-influx", name="host",
                  variables={"region": "region-horey-2"}, limit=1)
    body = http["posts"][0][1]
    assert body["queries"][0]["query"] == "SHOW TAG VALUES FROM \"cpu\" WITH KEY = \"host\" WHERE region = 'region-horey-2'"
    assert (body["from"], body["to"]) == ("now-1h", "now")
    assert result["options"] == [{"text": "horey-1", "value": "horey-1"}]
    assert (result["truncated"], result["option_count"], result["multi"], result["include_all"]) == (True, 2, True, True)
    assert result["current_is_valid"] is False, "the saved value host-horey-1 is not an option after the regex"


@pytest.mark.unit
def test_get_variable_options_other_types_and_errors(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = ECS_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    custom = call(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="cluster")
    assert [option["value"] for option in custom["options"]] == ["cluster-horey", "cluster-horey-2"] and custom["current_is_valid"]
    error = call_error(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="index")
    assert "query variables of data source type 'elasticsearch' are not supported, pass the values explicitly" in error
    assert "Variable missing not found in dashboard dashboard-horey-ecs, its variables: ['cluster', 'index'" in \
        call_error(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="missing")


def loki_line(previous: str, current: str, **extra: Any) -> dict[str, Any]:
    return {"schemaVersion": 1, "previous": previous, "current": current, "values": {"B": 1.0}, "condition": "B",
            "ruleTitle": "Rule Horey", "ruleUID": "rule-horey-1", "fingerprint": "fingerprint-horey",
            "labels": {"alertname": "Rule Horey", "team": "horey", "owner": "user-horey@horey.com", "__alert_rule_uid__": "rule-horey-1"},
            **extra}


LOKI_FRAME = {"schema": {"name": "states", "fields": [{"name": "time", "type": "time"}, {"name": "line", "type": "other"},
                                                      {"name": "labels", "type": "other"}]},
              "data": {"values": [[MIDNIGHT_MS + 1000, MIDNIGHT_MS + 3000, MIDNIGHT_MS + 2000],
                                  [loki_line("Normal", "Alerting"), loki_line("Normal", "Alerting"), loki_line("Alerting", "Normal")],
                                  [{}, {}, {}]]}}


@pytest.mark.unit
def test_get_alert_state_history_loki(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/v1/rules/history"] = LOKI_FRAME
    result = call(mcp_server, "get_alert_state_history", rule_uid="rule-horey-1", time_from=str(MIDNIGHT_MS),
                  time_to=str(MIDNIGHT_MS + DAY_MS), labels={"team": "horey"}, current_state="Alerting", limit=50)
    assert http["gets"] == [(f"{URL}/api/v1/rules/history", {"from": MIDNIGHT_MS // 1000, "to": (MIDNIGHT_MS + DAY_MS) // 1000,
                                                             "ruleUID": "rule-horey-1", "current": "Alerting", "limit": 50,
                                                             "labels_team": "horey"})]
    assert [transition["time"] for transition in result["transitions"]] == \
        ["2026-01-01T00:00:03Z", "2026-01-01T00:00:02Z", "2026-01-01T00:00:01Z"]
    assert result["transitions"][0] == {"time": "2026-01-01T00:00:03Z", "rule_uid": "rule-horey-1", "rule_title": "Rule Horey",
                                        "labels": {"alertname": "Rule Horey", "team": "horey", "owner": "[email redacted]"},
                                        "previous": "Normal", "current": "Alerting", "values": {"B": 1.0}}
    assert result["summary"] == {"count": 3, "transitions": {"Normal -> Alerting": 2, "Alerting -> Normal": 1}, "firing_count": 2,
                                 "first_firing": "2026-01-01T00:00:01Z", "last_firing": "2026-01-01T00:00:03Z"}
    assert result["truncated"] is False
    assert_no_secrets(result)
    limited = call(mcp_server, "get_alert_state_history", rule_uid="rule-horey-1", limit=2)
    assert len(limited["transitions"]) == 2 and limited["truncated"] is True


@pytest.mark.unit
def test_get_alert_state_history_annotations_backend(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    labels = {"from": "state-history", "ruleUID": "rule-horey-1"}
    http["get"]["/api/v1/rules/history"] = {"schema": {"name": "states", "fields": [
        {"name": name, "type": "time" if name == "time" else "string", "labels": labels} for name in ["time", "text", "prev", "next", "data"]]},
        "data": {"values": [
            [MIDNIGHT_MS + 1000, MIDNIGHT_MS + 2000],
            ["Rule Horey {alertname=Rule Horey, team=horey} - B=1.000000, C=1.000000", "Rule Horey {alertname=Rule Horey, team=horey} - Error"],
            ["Normal", "Alerting"], ["Alerting", "Error"],
            ["{\"values\":{\"B\":1,\"C\":1}}", "{\"error\":\"failed to execute query A: error-horey for user-horey@horey.com\"}"]]}}
    result = call(mcp_server, "get_alert_state_history", rule_uid="rule-horey-1")
    assert result["transitions"] == [
        {"time": "2026-01-01T00:00:02Z", "rule_uid": "rule-horey-1", "rule_title": "Rule Horey",
         "labels": {"alertname": "Rule Horey", "team": "horey"}, "previous": "Alerting", "current": "Error", "values": None,
         "error": "failed to execute query A: error-horey for [email redacted]"},
        {"time": "2026-01-01T00:00:01Z", "rule_uid": "rule-horey-1", "rule_title": "Rule Horey",
         "labels": {"alertname": "Rule Horey", "team": "horey"}, "previous": "Normal", "current": "Alerting", "values": {"B": 1, "C": 1}}]
    params = http["gets"][0][1]
    assert (params["from"], params["to"]) == ((MIDNIGHT_MS - DAY_MS + 12 * 3600000) // 1000, (MIDNIGHT_MS + 12 * 3600000) // 1000)


@pytest.mark.unit
def test_get_alert_state_history_errors(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/v1/rules/history"] = (500, {"message": "ruleUID is required to query annotations"})
    assert "pass rule_uid (get the uids with list_alert_rules or list_alert_states)" in call_error(mcp_server, "get_alert_state_history")
    http["get"]["/api/v1/rules/history"] = (500, {"message": "loki is unreachable"})
    assert "The alert state history backend failed or is unavailable: loki is unreachable" in \
        call_error(mcp_server, "get_alert_state_history", rule_uid="rule-horey-1")
    http["get"]["/api/v1/rules/history"] = {"schema": {"name": "states"}, "data": {}}
    assert "may be disabled" in call(mcp_server, "get_alert_state_history", rule_uid="rule-horey-1")["note"]
    assert "must be before time_to" in call_error(mcp_server, "get_alert_state_history", time_from="now", time_to="now-1h")
    assert len(http["gets"]) == 3, "a 500 is not retried, an invalid range sends nothing"


def alertmanager_alert(name: str, state: str, starts_at: str, **status: Any) -> dict[str, Any]:
    return {"labels": {"alertname": name, "__alert_rule_uid__": f"uid-{name.lower().replace(' ', '-')}", "grafana_folder": "Folder Horey",
                       "team": "horey", "owner": "user-horey@horey.com"},
            "annotations": {"summary": "CPU high on host-horey-1, see https://wiki.horey.com/runbook-horey",
                            "description": "Ask user-horey@horey.com"},
            "status": {"state": state, "silencedBy": [], "inhibitedBy": [], **status}, "receivers": [{"name": "contact-point-horey"}],
            "startsAt": starts_at, "updatedAt": "2026-01-01T11:00:00Z", "endsAt": "2026-01-01T13:00:00Z",
            "fingerprint": "fingerprint-horey", "generatorURL": "https://grafana.horey.com/alerting/grafana/rule-horey/view"}


@pytest.mark.unit
def test_list_alertmanager_alerts(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/alertmanager/grafana/api/v2/alerts"] = [
        alertmanager_alert("Rule Horey 2", "suppressed", "2026-01-01T09:00:00Z", silencedBy=["silence-horey-1"]),
        alertmanager_alert("Rule Horey", "active", "2026-01-01T10:00:00.123456789Z")]
    result = call(mcp_server, "list_alertmanager_alerts", matchers=['alertname=~"Rule Horey.*"'], receiver="contact-point-horey.*")
    assert http["gets"][0] == (f"{URL}/api/alertmanager/grafana/api/v2/alerts",
                               {"filter": ['alertname=~"Rule Horey.*"'], "receiver": "contact-point-horey.*"})
    assert (result["count"], result["states"], result["truncated"]) == (2, {"active": 1, "suppressed": 1}, False)
    assert result["alerts"][0] == {
        "alertname": "Rule Horey", "rule_uid": "uid-rule-horey", "folder": "Folder Horey",
        "labels": {"team": "horey", "owner": "[email redacted]"}, "state": "active", "silenced_by": [], "inhibited_by": [],
        "receivers": ["contact-point-horey"], "starts_at": "2026-01-01T10:00:00.123Z", "updated_at": "2026-01-01T11:00:00Z",
        "ends_at": "2026-01-01T13:00:00Z", "summary": "CPU high on host-horey-1, see [url redacted]", "description": "Ask [email redacted]"}
    assert_no_secrets(result)
    assert "https://" not in json.dumps(result)
    suppressed = call(mcp_server, "list_alertmanager_alerts", state="suppressed")
    assert [(alert["alertname"], alert["silenced_by"]) for alert in suppressed["alerts"]] == [("Rule Horey 2", ["silence-horey-1"])]
    limited = call(mcp_server, "list_alertmanager_alerts", limit=1)
    assert len(limited["alerts"]) == 1 and limited["truncated"] is True
    assert "state must be one of" in call_error(mcp_server, "list_alertmanager_alerts", state="firing")
    http["get"]["/api/alertmanager/grafana/api/v2/alerts"] = (400, {"message": "bad matcher format"})
    assert "Invalid alert filter: bad matcher format" in call_error(mcp_server, "list_alertmanager_alerts", matchers=["bad"])


@pytest.mark.unit
def test_list_alertmanager_alerts_stays_under_the_size_limit(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    alert = alertmanager_alert("Rule Horey", "active", "2026-01-01T10:00:00Z")
    alert["annotations"]["description"] = "d" * 290
    http["get"]["/api/alertmanager/grafana/api/v2/alerts"] = [alert] * 500
    result = call(mcp_server, "list_alertmanager_alerts", limit=1000)
    assert len(json.dumps(result)) < 25000
    assert result["truncated"] is True and result["count"] == 500


@pytest.mark.unit
def test_list_silences(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/alertmanager/grafana/api/v2/silences"] = [
        {"id": "silence-horey-1", "status": {"state": "active"},
         "matchers": [{"name": "__alert_rule_uid__", "value": "rule-horey-1", "isRegex": False, "isEqual": True}],
         "startsAt": "2026-01-01T10:00:00Z", "endsAt": "2026-01-01T14:00:00Z", "createdBy": "user-horey@horey.com",
         "comment": "Maintenance, see https://wiki.horey.com/maintenance-horey",
         "metadata": {"rule_uid": "rule-horey-1", "rule_title": "Rule Horey", "folder_uid": "folder-horey"}},
        {"id": "silence-horey-2", "status": {"state": "expired"}, "matchers": [{"name": "team", "value": "horey", "isRegex": True}],
         "startsAt": "2025-12-01T10:00:00Z", "endsAt": "2025-12-01T11:00:00Z", "createdBy": "user-horey", "comment": "old"}]
    result = call(mcp_server, "list_silences", matchers=['team="horey"'])
    assert http["gets"][0] == (f"{URL}/api/alertmanager/grafana/api/v2/silences", {"ruleMetadata": "true", "filter": ['team="horey"']})
    assert result == {"silences": [
        {"id": "silence-horey-1", "state": "active",
         "matchers": [{"name": "__alert_rule_uid__", "value": "rule-horey-1", "is_regex": False, "is_equal": True}],
         "starts_at": "2026-01-01T10:00:00Z", "ends_at": "2026-01-01T14:00:00Z", "created_by": "[email redacted]",
         "comment": "Maintenance, see [url redacted]", "rule_titles": ["Rule Horey"]}], "truncated": False}
    every = call(mcp_server, "list_silences", state="")
    assert [(silence["id"], silence["created_by"], silence["matchers"][0]["is_equal"]) for silence in every["silences"]] == \
        [("silence-horey-1", "[email redacted]", True), ("silence-horey-2", "user-horey", True)]
    assert "state must be one of" in call_error(mcp_server, "list_silences", state="all")


RECEIVERS = {"kind": "ReceiverList", "metadata": {}, "items": [{
    "metadata": {"name": "contact-point-horey-uid", "resourceVersion": "version-horey-1",
                 "annotations": {"grafana.com/inUse/routes": "1", "grafana.com/inUse/rules": "3"}},
    "spec": {"title": "contact-point-horey", "integrations": [
        {"uid": "integration-horey-1", "type": "slack", "secureFields": {"url": True, "token": True},
         "settings": {"recipient": "#alerts-horey", "username": "grafana-horey", "url": "https://hooks.horey.com/services/token-horey",
                      "title": "{{ .CommonLabels.alertname }} https://grafana.horey.com/d/dashboard-horey"}},
        {"uid": "integration-horey-2", "type": "webhook", "secureFields": {"password": True},
         "settings": {"url": "https://webhook.horey.com/path?token=token-horey", "httpMethod": "POST", "username": "user-horey",
                      "maxAlerts": 10}},
        {"uid": "integration-horey-3", "type": "email",
         "settings": {"addresses": "user-horey@horey.com;user-horey-2@horey.com", "singleEmail": True}},
        {"uid": "integration-horey-4", "type": "sns", "secureFields": {"sigv4.secret_key": True},
         "settings": {"topic_arn": "arn:aws:sns:us-east-1:123456789012:topic-horey",
                      "sigv4": {"region": "us-east-1", "access_key": "access-key-horey"}, "subject": "{{ .Status }}"}},
        {"uid": "integration-horey-5", "type": "custom-horey",
         "settings": {"endpoint": "endpoint-horey", "httpMethod": "PUT", "title": "user-horey@horey.com"}}]}}]}


@pytest.mark.unit
def test_list_contact_points_returns_only_allowlisted_settings(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"][RECEIVERS_PATH] = RECEIVERS
    result = call(mcp_server, "list_contact_points")
    integrations = result["contact_points"][0]["integrations"]
    assert [(integration["type"], integration["secure_fields"], integration["settings"]) for integration in integrations] == [
        ("slack", ["token", "url"], {"recipient": "#alerts-horey", "username": "grafana-horey",
                                     "title": "{{ .CommonLabels.alertname }} [url redacted]"}),
        ("webhook", ["password"], {"httpMethod": "POST", "maxAlerts": 10}),
        ("email", [], {"singleEmail": True}),
        ("sns", ["sigv4.secret_key"], {"topic_arn": "arn:aws:sns:us-east-1:123456789012:topic-horey", "sigv4": {"region": "us-east-1"},
                                       "subject": "{{ .Status }}"}),
        ("custom-horey", [], {"httpMethod": "PUT", "title": "[email redacted]"})]
    assert result["contact_points"][0]["in_use"] == {"routes": 1, "rules": 3}
    assert_no_secrets(result)


@pytest.mark.unit
def test_contact_points_provisioning_fallback(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # Grafana 12 serves only notifications.alerting.grafana.app/v0alpha1: the v1beta1 receivers answer 404.
    http["get"][RECEIVERS_PATH] = (404, {"message": "the server could not find the requested resource"})
    http["get"]["/api/v1/provisioning/contact-points"] = [
        {"uid": "integration-horey-1", "name": "contact-point-horey", "type": "slack", "provenance": "api",
         "settings": {"recipient": "#alerts-horey", "url": "[REDACTED]"}, "disableResolveMessage": False},
        {"uid": "integration-horey-2", "name": "contact-point-horey", "type": "email", "settings": {"addresses": "user-horey@horey.com"}},
        {"uid": "integration-horey-3", "name": "contact-point-horey-2", "type": "sns",
         "settings": {"topic_arn": "arn:aws:sns:us-east-1:123456789012:topic-horey", "sigv4": {"region": "us-east-1"}}}]
    result = call(mcp_server, "list_contact_points")
    assert result["contact_points"][0] == {
        "uid": None, "title": "contact-point-horey", "provenance": "api", "in_use": {"routes": 0, "rules": 0},
        "integrations": [{"uid": "integration-horey-1", "type": "slack", "version": None, "disable_resolve_message": False,
                          "secure_fields": ["url"], "settings": {"recipient": "#alerts-horey"}},
                         {"uid": "integration-horey-2", "type": "email", "version": None, "disable_resolve_message": False,
                          "secure_fields": [], "settings": {}}]}
    assert [url for url, _ in http["gets"]] == [f"{URL}{RECEIVERS_PATH}", f"{URL}/api/v1/provisioning/contact-points"]
    assert_no_secrets(result)
    by_integration_uid = call(mcp_server, "get_contact_point", uid="integration-horey-3")
    assert by_integration_uid["title"] == "contact-point-horey-2"


ROUTING_TREES = {"kind": "RoutingTreeList", "metadata": {}, "items": [
    {"metadata": {"name": "user-defined"}, "spec": {
        "defaults": {"receiver": "contact-point-horey-default", "group_by": ["alertname"], "group_wait": "30s"},
        "routes": [{"receiver": "contact-point-horey-team", "matchers": [{"type": "=", "label": "team", "value": "horey"}],
                    "continue": False, "mute_time_intervals": ["mute-horey-weekend"]}]}},
    {"metadata": {"name": "tree-horey-2"}, "spec": {"defaults": {"receiver": "contact-point-horey-2"}, "routes": []}}]}
TIME_INTERVALS = {"kind": "TimeIntervalList", "metadata": {}, "items": [
    {"metadata": {"name": "uid-horey-1"}, "spec": {"name": "mute-horey-weekend", "time_intervals": [
        {"weekdays": ["saturday", "sunday"], "times": [{"start_time": "00:00", "end_time": "23:59"}], "location": "UTC"}]}},
    {"metadata": {"name": "uid-horey-2"}, "spec": {"name": "unused-horey", "time_intervals": []}}]}


@pytest.mark.unit
def test_get_notification_policies(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/routingtrees"] = ROUTING_TREES
    http["get"]["/timeintervals"] = TIME_INTERVALS
    result = call(mcp_server, "get_notification_policies", labels={"team": "horey", "severity": "critical"})
    assert result == {
        "source": "routingtrees", "routing": "notification_policies", "tree_name": "user-defined", "other_trees": ["tree-horey-2"],
        "tree": {"receiver": "contact-point-horey-default", "group_by": ["alertname"], "group_wait": "30s",
                 "routes": [{"receiver": "contact-point-horey-team", "matchers": ["team=horey"], "mute_time_intervals": ["mute-horey-weekend"]}]},
        "time_intervals": [{"name": "mute-horey-weekend", "time_intervals": [
            {"times": ["00:00-23:59"], "weekdays": ["saturday", "sunday"], "location": "UTC"}]}],
        "matched_routes": [{"path": ["(default policy)", "team=horey"], "receiver": "contact-point-horey-team", "group_by": ["alertname"],
                            "group_wait": "30s", "group_interval": "5m", "repeat_interval": "4h", "continue": False,
                            "mute_time_intervals": ["mute-horey-weekend"], "active_time_intervals": []}]}


@pytest.mark.unit
def test_get_notification_policies_provisioning_fallback(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/routingtrees"] = (404, {"message": "the server could not find the requested resource"})
    http["get"]["/timeintervals"] = (404, {"message": "the server could not find the requested resource"})
    http["get"]["/api/v1/provisioning/policies"] = {
        "receiver": "contact-point-horey-default", "group_by": ["alertname"],
        "routes": [{"receiver": "contact-point-horey-team", "object_matchers": [["team", "=", "horey"]],
                    "active_time_intervals": ["active-horey-business"]}]}
    http["get"]["/api/v1/provisioning/mute-timings"] = [{"name": "active-horey-business", "time_intervals": [
        {"times": [{"start_time": "09:00", "end_time": "17:00"}], "weekdays": ["monday:friday"]}], "provenance": "api"}]
    result = call(mcp_server, "get_notification_policies", labels={"team": "other"})
    assert result["source"] == "provisioning" and "other_trees" not in result
    assert result["tree"]["routes"] == [{"receiver": "contact-point-horey-team", "matchers": ["team=horey"],
                                         "active_time_intervals": ["active-horey-business"]}]
    assert result["time_intervals"] == [{"name": "active-horey-business", "time_intervals": [
        {"times": ["09:00-17:00"], "weekdays": ["monday:friday"]}]}]
    assert [route["receiver"] for route in result["matched_routes"]] == ["contact-point-horey-default"]


EVAL_RULE = {
    "apiVersion": "rules.alerting.grafana.app/v1beta1", "kind": "AlertRule",
    "metadata": {"name": "rule-horey-1", "annotations": {"grafana.app/folder": "folder-horey"}},
    "spec": {"title": "Rule Horey", "trigger": {"interval": "1m"}, "noDataState": "Ok", "execErrState": "Error",
             "expressions": {
                 "A": {"datasourceUID": "ds-horey", "relativeTimeRange": {"from": "10m", "to": "0s"},
                       "model": {"refId": "A", "query": "SELECT mean(value) FROM cpu WHERE $timeFilter GROUP BY host"}},
                 "B": {"source": True, "model": {"type": "threshold", "expression": "A",
                                                 "conditions": [{"evaluator": {"type": "gt", "params": [80]}}],
                                                 "datasource": {"type": "__expr__", "uid": "__expr__"}}}}}}
CONDITION_FRAMES = [frame("", ("B", "number", [1]), labels={"host": "host-horey-1"}),
                    frame("", ("B", "number", [0]), labels={"host": "host-horey-2"})]


@pytest.mark.unit
def test_evaluate_alert_rule(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"][f"{ALERT_RULES_PATH}/rule-horey-1"] = EVAL_RULE
    http["post"]["/api/v1/eval"] = {"results": {"A": {"frames": [TIME_SERIES]}, "B": {"frames": CONDITION_FRAMES}}}
    result = call(mcp_server, "evaluate_alert_rule", uid="rule-horey-1", now="2026-01-01T00:00:00Z")
    url, body = http["posts"][0]
    assert url == f"{URL}/api/v1/eval"
    assert body == {"condition": "B", "now": "2026-01-01T00:00:00Z", "data": [
        {"refId": "A", "queryType": "", "datasourceUid": "ds-horey", "relativeTimeRange": {"from": 600, "to": 0},
         "model": {"refId": "A", "query": "SELECT mean(value) FROM cpu WHERE $timeFilter GROUP BY host"}},
        {"refId": "B", "queryType": "", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
         "model": {"type": "threshold", "expression": "A", "conditions": [{"evaluator": {"type": "gt", "params": [80]}}],
                   "datasource": {"type": "__expr__", "uid": "__expr__"}, "refId": "B"}}]}
    assert result["condition_result"] == [{"labels": {"host": "host-horey-1"}, "value": 1, "state": "firing"},
                                          {"labels": {"host": "host-horey-2"}, "value": 0, "state": "normal"}]
    assert result["summary"] == {"firing": 1, "normal": 1, "no value": 0}
    assert (result["condition"], result["no_data_state"], result["exec_err_state"], result["notes"], result["endpoint"],
            result["evaluated_at"]) == ("B", "Ok", "Error", [], "/api/v1/eval", "2026-01-01T00:00:00Z")
    assert result["results"]["A"]["frames"][0]["row_count"] == 2


@pytest.mark.unit
def test_evaluate_alert_rule_provisioning_fallback_and_notes(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # Grafana 12 does not serve rules.alerting.grafana.app/v1beta1: the rule comes from the provisioning API.
    http["get"]["/api/v1/provisioning/alert-rules/rule-horey-1"] = {
        "uid": "rule-horey-1", "title": "Rule Horey", "condition": "C", "noDataState": "NoData", "execErrState": "Alerting",
        "isPaused": True, "data": [{"refId": "C", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
                                    "model": {"type": "math", "expression": "1 == 0"}}]}
    http["post"]["/api/v1/eval"] = {"results": {"C": {"frames": []}}}
    result = call(mcp_server, "evaluate_alert_rule", uid="rule-horey-1")
    assert http["posts"][0][1]["data"][0]["model"] == {"type": "math", "expression": "1 == 0"}
    assert http["posts"][0][1]["now"] == "2026-01-01T12:00:00Z"
    assert result["notes"] == ["The condition C returned no series: the rule's no data state 'NoData' applies",
                               "The rule is paused: Grafana does not evaluate it"]
    assert "Alert rule not found: rule-horey-missing" in call_error(mcp_server, "evaluate_alert_rule", uid="rule-horey-missing")


@pytest.mark.unit
def test_list_annotations(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/annotations"] = [
        {"id": 1, "time": MIDNIGHT_MS + 3600000, "timeEnd": MIDNIGHT_MS + 3600000, "alertId": 0, "dashboardUID": "dashboard-horey",
         "panelId": 2, "text": "Deploy horey 1.2.3 by user-horey@horey.com https://ci.horey.com/build/1", "tags": ["deploy", "service-horey"],
         "login": "user-horey", "email": "user-horey@horey.com", "avatarUrl": "/avatar/horey"},
        {"id": 2, "time": MIDNIGHT_MS + 7200000, "timeEnd": MIDNIGHT_MS + 7260000, "alertId": 7, "alertName": "Rule Horey",
         "newState": "Alerting", "prevState": "Normal", "text": "Rule Horey {alertname=Rule Horey} - B=1.000000", "tags": [],
         "login": "user-horey@horey.com"}]
    http["get"]["/api/v1/provisioning/alert-rules"] = [{"id": 7, "uid": "rule-horey", "title": "Rule Horey"}]
    result = call(mcp_server, "list_annotations", time_from=str(MIDNIGHT_MS), time_to=str(MIDNIGHT_MS + DAY_MS),
                  dashboard_uid="dashboard-horey", panel_id=2, tags=["deploy"], type="annotation", limit=10)
    assert http["gets"][0] == (f"{URL}/api/annotations", {"from": MIDNIGHT_MS, "to": MIDNIGHT_MS + DAY_MS, "limit": 10,
                                                          "dashboardUID": "dashboard-horey", "panelId": 2, "tags": ["deploy"],
                                                          "type": "annotation"})
    assert result["annotations"][0] == {"time": "2026-01-01T01:00:00Z", "text": "Deploy horey 1.2.3 by [email redacted] [url redacted]",
                                        "tags": ["deploy", "service-horey"], "dashboard_uid": "dashboard-horey", "panel_id": 2,
                                        "login": "user-horey", "type": "annotation"}
    assert result["annotations"][1]["alert"] == {"name": "Rule Horey", "new_state": "Alerting", "prev_state": "Normal",
                                                 "alert_id": 7, "rule_uid": "rule-horey"}
    assert (result["annotations"][1]["time_end"], result["annotations"][1]["login"]) == ("2026-01-01T02:01:00Z", "[email redacted]")
    assert result["truncated"] is False
    assert_no_secrets(result)
    assert "avatar" not in json.dumps(result)
    call(mcp_server, "list_annotations")
    annotation_gets = [get for get in http["gets"] if get[0].endswith("/api/annotations")]
    assert annotation_gets[1][1] == {"from": MIDNIGHT_MS - 12 * 3600000, "to": MIDNIGHT_MS + 12 * 3600000, "limit": 100}
    assert "Invalid annotation type 'deploy'" in call_error(mcp_server, "list_annotations", type="deploy")


@pytest.mark.unit
def test_check_datasource_health(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/datasources/uid/ds-horey"] = INFLUX_DATASOURCE
    http["get"]["/api/datasources/uid/ds-horey/health"] = {"status": "OK", "message": "datasource is working. 3 measurements found"}
    assert call(mcp_server, "check_datasource_health", uid="ds-horey") == {
        "uid": "ds-horey", "name": "influx-horey", "type": "influxdb", "status": "OK",
        "message": "datasource is working. 3 measurements found"}
    http["get"]["/api/datasources/uid/ds-horey/health"] = (400, {
        "status": "ERROR", "message": "error reading InfluxDB: Get \"https://user-horey:password-horey@influx.horey.com/query?password=password-horey\""})
    error = call(mcp_server, "check_datasource_health", uid="ds-horey")
    assert error["status"] == "ERROR"
    assert error["message"] == "error reading InfluxDB: Get \"https://[redacted]@influx.horey.com/query?password=[redacted]\""
    http["get"]["/api/datasources/uid/ds-horey/health"] = (404, {"message": "Not found"})
    assert call(mcp_server, "check_datasource_health", uid="ds-horey")["status"] == "NOT_SUPPORTED"
    assert "Data source not found: ds-horey-missing, get the uids with list_datasources" in \
        call_error(mcp_server, "check_datasource_health", uid="ds-horey-missing")


@pytest.mark.unit
def test_get_server_info(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/health"] = {"commit": "commit-horey", "database": "ok", "version": "12.3.0", "enterpriseCommit": "NA"}
    assert call(mcp_server, "get_server_info") == {"version": "12.3.0", "commit": "commit-horey", "database": "ok"}


@pytest.mark.unit
def test_query_datasources_with_expressions(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/datasources/uid/ds-horey"] = INFLUX_DATASOURCE
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [TIME_SERIES]}, "B": {"frames": []},
                                          "C": {"frames": [frame("", ("C", "number", [1]))]}}}
    result = call(mcp_server, "query_datasources", queries=[
        {"ref_id": "A", "datasource_uid": "ds-horey", "query": "SELECT mean(value) FROM cpu WHERE $timeFilter"},
        {"ref_id": "B", "datasource_uid": "__expr__", "extra": {"type": "reduce", "expression": "A", "reducer": "last"}},
        {"ref_id": "C", "datasource_uid": "__expr__", "query": "$B > 80", "extra": {"type": "math"}}], time_from="now-6h")
    body = http["posts"][0][1]
    assert body["queries"][0]["datasource"] == {"uid": "ds-horey", "type": "influxdb"} and body["queries"][0]["rawQuery"] is True
    assert body["queries"][1:] == [
        {"type": "reduce", "expression": "A", "reducer": "last", "refId": "B", "datasource": {"type": "__expr__", "uid": "__expr__"}},
        {"type": "math", "expression": "$B > 80", "refId": "C", "datasource": {"type": "__expr__", "uid": "__expr__"}}]
    assert body["from"] == "now-6h"
    assert set(result["results"]) == {"A", "C"} and result["no_data_ref_ids"] == ["B"]
    assert result["datasources"] == {"ds-horey": {"name": "influx-horey", "type": "influxdb"}}
    assert http["gets"] == [(f"{URL}/api/datasources/uid/ds-horey", None)], "each data source is fetched once"
    assert "unique ref_id" in call_error(mcp_server, "query_datasources", queries=[{"ref_id": "A", "datasource_uid": "ds-horey"}] * 2)
    assert "\"type\" must be one of" in call_error(mcp_server, "query_datasources", queries=[{"ref_id": "B", "datasource_uid": "__expr__"}])


def search_reply(results: list[dict[str, Any]], titles: list[dict[str, Any]]) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    return lambda params: titles if params.get("query") else results[:params["limit"]]


@pytest.mark.unit
def test_search_dashboards(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    hit = {"uid": "dashboard-horey", "title": "Dashboard Horey influxdb_httpd", "folderTitle": "Folder Horey", "tags": ["horey"]}
    http["get"]["/api/search"] = search_reply([hit, {"uid": "dashboard-horey-2", "title": "Dashboard Horey 2"}], [hit])
    http["get"]["/api/dashboards/uid/dashboard-horey"] = {"dashboard": {"panels": [
        {"id": 1, "title": "HTTP", "targets": [{"refId": "A", "measurement": "influxdb_httpd"}]}, {"id": 2, "title": "Other"}]}}
    http["get"]["/api/dashboards/uid/dashboard-horey-2"] = {"dashboard": {"panels": [
        {"id": 4, "title": "Row", "panels": [{"id": 5, "title": "Nested", "targets": [{"query": "SELECT * FROM influxdb_httpd"}]}]}]}}
    result = call(mcp_server, "search_dashboards", text="InfluxDB_HTTPD")
    assert result == {"dashboards": [
        {"uid": "dashboard-horey", "title": "Dashboard Horey influxdb_httpd", "folder": "Folder Horey", "tags": ["horey"],
         "matched_by": ["title", "panel"], "panels": [{"id": 1, "title": "HTTP"}]},
        {"uid": "dashboard-horey-2", "title": "Dashboard Horey 2", "folder": None, "tags": [], "matched_by": ["panel"],
         "panels": [{"id": 5, "title": "Nested"}]}], "truncated": False, "scanned_dashboards": 2, "scan_truncated": False}
    assert [params for url, params in http["gets"] if url.endswith("/api/search")] == [
        {"type": "dash-db", "limit": 50, "query": "InfluxDB_HTTPD"}, {"type": "dash-db", "limit": 101}]
    tagged = call(mcp_server, "search_dashboards", tag="horey")
    assert [dashboard["matched_by"] for dashboard in tagged["dashboards"]] == [["tag"], ["tag"]] and "scanned_dashboards" not in tagged
    assert "Pass text, tag or both" in call_error(mcp_server, "search_dashboards")


@pytest.mark.unit
def test_search_dashboards_scan_is_limited(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/search"] = search_reply([{"uid": f"dashboard-horey-{index}", "title": f"Dashboard {index}"} for index in range(150)], [])
    http["get"][""] = {"dashboard": {"panels": [{"id": 1, "title": "Panel Horey"}]}}
    result = call(mcp_server, "search_dashboards", text="nothing-horey")
    assert (result["dashboards"], result["scanned_dashboards"], result["scan_truncated"]) == ([], 100, True)
    assert "stopped after 100 dashboards" in result["note"]
    assert len([url for url, _ in http["gets"] if "/api/dashboards/uid/" in url]) == 100
