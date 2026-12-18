"""
Testing horey.grafana_api MCP tools. Offline: the Grafana HTTP API is mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

URL = "https://grafana.horey.com"

DATASOURCE = {"id": 1, "uid": "ds-horey", "name": "influx-horey", "type": "influxdb", "jsonData": {}}

DASHBOARD = {
    "dashboard": {
        "uid": "dashboard-horey", "title": "Dashboard Horey", "version": 3,
        "templating": {"list": [
            {"name": "host", "type": "query", "current": {"value": "host-horey-1"}},
            {"name": "region", "type": "custom", "current": {"value": "$__all"},
             "options": [{"value": "$__all"}, {"value": "region-a"}, {"value": "region-b"}]}]},
        "panels": [
            {"id": 1, "type": "row", "title": "Row", "collapsed": True, "panels": [
                {"id": 2, "type": "timeseries", "title": "Disk latency", "datasource": {"uid": "${DS}"},
                 "fieldConfig": {"defaults": {"unit": "ms", "thresholds": {"steps": [{"value": 20}]}}},
                 "targets": [{"refId": "A", "rawQuery": True,
                              "query": 'SELECT mean("await") FROM "disk" WHERE "host" = \'$host\' '
                                       'AND "region" =~ /^${region:regex}$/ AND $timeFilter',
                              "tags": [{"key": "host", "value": "[[host]]"}]},
                             {"refId": "B", "hide": True, "query": "hidden"}]}]}]},
    "meta": {"url": "/d/dashboard-horey/dashboard-horey", "folderTitle": "Folder Horey", "folderUid": "folder-horey"},
}

FRAME_RESPONSE = {"results": {"A": {"frames": [{
    "schema": {"name": "disk", "fields": [{"name": "Time", "type": "time"},
                                          {"name": "await", "type": "number", "labels": {"host": "host-horey-1"}}]},
    "data": {"values": [[1000, 2000, 3000], [5.0, 30.0, 10.0]]}}]}}}

ALERT_RULES_PATH = "/apis/rules.alerting.grafana.app/v1beta1/namespaces/default/alertrules"

ALERT_RULE = {
    "apiVersion": "rules.alerting.grafana.app/v1beta1", "kind": "AlertRule",
    "metadata": {"name": "rule-horey-1", "uid": "uid-horey-1", "resourceVersion": "42",
                 "annotations": {"grafana.app/folder": "folder-horey", "grafana.com/provenance": "api"},
                 "labels": {"grafana.app/folder": "folder-horey", "grafana.com/group": "group-horey",
                            "grafana.com/group-index": "0"}},
    "spec": {"title": "Disk latency", "trigger": {"interval": "5m"}, "for": "0s", "noDataState": "Ok",
             "execErrState": "Error", "labels": {"severity": "critical"},
             "annotations": {"summary": "Disk latency on host-horey-1"},
             "notificationSettings": {"type": "SimplifiedRouting", "receiver": "contact-point-horey"},
             "expressions": {
                 "A": {"datasourceUID": "ds-horey", "relativeTimeRange": {"from": "10m", "to": "0s"},
                       "model": {"refId": "A", "query": 'SELECT mean("await") FROM "disk" WHERE $timeFilter'}},
                 "B": {"datasourceUID": "__expr__", "source": True,
                       "model": {"refId": "B", "type": "threshold", "expression": "A",
                                 "conditions": [{"evaluator": {"type": "gt", "params": [20]}}]}}}},
    "status": {"health": "ok"}}

ALERT_RULE_UNGROUPED = {
    "apiVersion": "rules.alerting.grafana.app/v1beta1", "kind": "AlertRule",
    "metadata": {"name": "rule-horey-2", "annotations": {"grafana.app/folder": "folder-horey-2"},
                 "labels": {"grafana.app/folder": "folder-horey-2"}},
    "spec": {"title": "CPU", "paused": True, "trigger": {"interval": "1m"}, "noDataState": "NoData",
             "execErrState": "Error", "expressions": {"A": {"datasourceUID": "__expr__", "source": True,
                                                            "model": {"refId": "A", "type": "math", "expression": "1 == 0"}}}}}


def response(payload: Any, status_code: int = 200) -> MagicMock:
    ret = MagicMock()
    ret.status_code = status_code
    ret.json.return_value = payload
    ret.text = json.dumps(payload)
    return ret


@pytest.fixture(name="http")
def fixture_http(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    http = {"get": {}, "gets": [], "posts": []}

    def get(url, params=None, **_):
        http["gets"].append((url, params))
        for suffix, payload in http["get"].items():
            if url.endswith(suffix):
                return response(payload)
        return response({"message": "not found"}, 404)

    def post(url, data=None, **_):
        http["posts"].append((url, json.loads(data)))
        return response(FRAME_RESPONSE)

    monkeypatch.setattr("horey.grafana_api.grafana_api.requests.get", get)
    monkeypatch.setattr("horey.grafana_api.grafana_api.requests.post", post)
    return http


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, http: dict[str, Any]) -> MCPServer:
    del http
    (tmp_path / "grafana_api_configuration.json").write_text(json.dumps({"server_address": URL,
                                                                         "token": "token-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "grafana_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"grafana_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


@pytest.mark.unit
def test_tools_registered(mcp_server: MCPServer) -> None:
    names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    assert {"grafana_api_get_dashboard", "grafana_api_query_datasource", "grafana_api_get_panel_data",
            "grafana_api_list_alert_states", "grafana_api_get_dashboard_url", "grafana_api_list_alert_rules",
            "grafana_api_get_alert_rule"} <= names


@pytest.mark.unit
def test_list_alert_rules(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"][ALERT_RULES_PATH] = {"apiVersion": "rules.alerting.grafana.app/v1beta1", "kind": "AlertRuleList",
                                     "metadata": {}, "items": [ALERT_RULE, ALERT_RULE_UNGROUPED]}
    assert call(mcp_server, "list_alert_rules") == {
        "folder-horey": [{"group": "group-horey", "title": "Disk latency", "uid": "rule-horey-1", "paused": False}],
        "folder-horey-2": [{"group": None, "title": "CPU", "uid": "rule-horey-2", "paused": True}]}
    assert http["gets"] == [(f"{URL}{ALERT_RULES_PATH}", {"limit": 500})]


@pytest.mark.unit
def test_list_alert_rules_filters(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    # The mocked server ignores the selector: the result is filtered client side too.
    http["get"][ALERT_RULES_PATH] = {"kind": "AlertRuleList", "metadata": {}, "items": [ALERT_RULE, ALERT_RULE_UNGROUPED]}
    assert call(mcp_server, "list_alert_rules", folder_uid="folder-horey", group="group-horey") == {
        "folder-horey": [{"group": "group-horey", "title": "Disk latency", "uid": "rule-horey-1", "paused": False}]}
    assert call(mcp_server, "list_alert_rules", folder_uid="folder-horey-2") == {
        "folder-horey-2": [{"group": None, "title": "CPU", "uid": "rule-horey-2", "paused": True}]}
    assert call(mcp_server, "list_alert_rules", group="group-horey-other") == {}
    assert [params for _, params in http["gets"]] == [
        {"limit": 500, "labelSelector": "grafana.app/folder=folder-horey,grafana.com/group=group-horey"},
        {"limit": 500, "labelSelector": "grafana.app/folder=folder-horey-2"},
        {"limit": 500, "labelSelector": "grafana.com/group=group-horey-other"}]


@pytest.mark.unit
def test_get_alert_rule(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"][f"{ALERT_RULES_PATH}/rule-horey-1"] = ALERT_RULE
    assert call(mcp_server, "get_alert_rule", uid="rule-horey-1") == {
        "uid": "rule-horey-1", "title": "Disk latency", "folder_uid": "folder-horey", "group": "group-horey",
        "group_index": 0, "paused": False, "interval": "5m", "for": "0s", "no_data_state": "Ok",
        "exec_err_state": "Error", "labels": {"severity": "critical"},
        "annotations": {"summary": "Disk latency on host-horey-1"},
        "notification_settings": {"type": "SimplifiedRouting", "receiver": "contact-point-horey"},
        "expressions": {
            "A": {"datasource_uid": "ds-horey", "source": False, "relative_time_range": {"from": "10m", "to": "0s"},
                  "model": {"refId": "A", "query": 'SELECT mean("await") FROM "disk" WHERE $timeFilter'}},
            "B": {"datasource_uid": "__expr__", "source": True, "relative_time_range": None,
                  "model": {"refId": "B", "type": "threshold", "expression": "A",
                            "conditions": [{"evaluator": {"type": "gt", "params": [20]}}]}}}}


@pytest.mark.unit
def test_get_alert_rule_not_found(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    with pytest.raises(ToolError, match="Alert rule not found: rule-horey-missing"):
        asyncio.run(mcp_server.call_tool("grafana_api_get_alert_rule", {"uid": "rule-horey-missing"}))
    assert http["gets"][0][0] == f"{URL}{ALERT_RULES_PATH}/rule-horey-missing"


@pytest.mark.unit
def test_get_dashboard(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/dashboards/uid/dashboard-horey"] = DASHBOARD
    dashboard = call(mcp_server, "get_dashboard", uid="dashboard-horey")
    assert dashboard["url"] == f"{URL}/d/dashboard-horey/dashboard-horey"
    assert dashboard["folder"] == "Folder Horey"
    assert [panel["id"] for panel in dashboard["panels"]] == [1, 2]
    assert dashboard["panels"][1]["unit"] == "ms"
    assert dashboard["variables"][0] == {"name": "host", "type": "query", "query": None, "datasource": None,
                                         "current": "host-horey-1", "multi": None, "include_all": None}


@pytest.mark.unit
def test_query_datasource(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/datasources/uid/ds-horey"] = DATASOURCE
    result = call(mcp_server, "query_datasource", datasource_uid="ds-horey",
                  query='SELECT mean("await") FROM "disk" WHERE $timeFilter', time_from="now-6h", max_rows=2)
    url, body = http["posts"][0]
    assert url == f"{URL}/api/ds/query"
    assert body["from"] == "now-6h"
    assert body["queries"][0]["rawQuery"] is True
    assert body["queries"][0]["datasource"] == {"uid": "ds-horey", "type": "influxdb"}
    frame = result["results"]["A"]["frames"][0]
    assert frame["row_count"] == 3
    assert frame["rows"] == [[2000, 30.0], [3000, 10.0]]
    assert frame["stats"]["await"] == {"min": 5.0, "max": 30.0, "avg": 15.0, "last": 10.0}
    assert frame["labels"] == [{"host": "host-horey-1"}]


@pytest.mark.unit
def test_get_panel_data_interpolates_variables(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    dashboard = json.loads(json.dumps(DASHBOARD))
    dashboard["dashboard"]["templating"]["list"].append({"name": "DS", "type": "datasource",
                                                         "current": {"value": "ds-horey"}})
    http["get"]["/api/dashboards/uid/dashboard-horey"] = dashboard
    http["get"]["/api/datasources"] = [DATASOURCE]
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey", panel_id=2,
                  variables={"host": "host-horey-2"})
    _, body = http["posts"][0]
    assert len(body["queries"]) == 1
    query = body["queries"][0]
    assert query["query"] == ('SELECT mean("await") FROM "disk" WHERE "host" = \'host-horey-2\' '
                              'AND "region" =~ /^(region-a|region-b)$/ AND $timeFilter')
    assert query["tags"] == [{"key": "host", "value": "host-horey-2"}]
    assert query["datasource"] == {"uid": "ds-horey", "type": "influxdb"}
    assert result["panel"] == {"id": 2, "title": "Disk latency", "type": "timeseries"}


@pytest.mark.unit
def test_list_alert_states(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/prometheus/grafana/api/v1/rules"] = {"data": {"groups": [{"name": "group-horey",
                                                                                "file": "folder-horey", "rules": [
        {"name": "Disk latency", "state": "firing", "health": "ok", "labels": {"__alert_rule_uid__": "rule-horey"},
         "alerts": [{"labels": {"host": "host-horey-1"}, "state": "Alerting", "activeAt": "2026-01-01T00:00:00Z",
                     "value": "30"}]},
        {"name": "CPU", "state": "inactive", "health": "ok", "alerts": []}]}]}}
    states = call(mcp_server, "list_alert_states", state="firing")
    assert len(states) == 1
    assert states[0]["uid"] == "rule-horey"
    assert states[0]["alerts"][0]["labels"] == {"host": "host-horey-1"}


@pytest.mark.unit
def test_get_dashboard_url_hides_credentials() -> None:
    configuration = MagicMock(server_address="https://grafana.horey.com/", token=None, user="user-horey",
                              password="password-horey")
    api = GrafanaAPI(configuration)
    assert "password-horey" in api.base_address
    assert api.get_dashboard_url() == "https://grafana.horey.com"
    assert api.get_dashboard_url("uid-horey", dashboard_meta={}) == "https://grafana.horey.com/d/uid-horey"
