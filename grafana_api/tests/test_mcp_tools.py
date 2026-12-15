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


def response(payload: Any, status_code: int = 200) -> MagicMock:
    ret = MagicMock()
    ret.status_code = status_code
    ret.json.return_value = payload
    ret.text = json.dumps(payload)
    return ret


@pytest.fixture(name="http")
def fixture_http(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    http = {"get": {}, "posts": []}

    def get(url, **_):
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
            "grafana_api_list_alert_states", "grafana_api_get_dashboard_url"} <= names


@pytest.mark.unit
def test_list_alert_rules_uses_api_path(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/ruler/grafana/api/v1/rules"] = {"folder-horey": [{"name": "group-horey", "rules": [
        {"grafana_alert": {"title": "Disk latency", "uid": "rule-horey", "is_paused": False}}]}]}
    assert call(mcp_server, "list_alert_rules") == {
        "folder-horey": [{"group": "group-horey", "title": "Disk latency", "uid": "rule-horey", "paused": False}]}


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
