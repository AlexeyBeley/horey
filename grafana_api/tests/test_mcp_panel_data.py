"""
Testing grafana_api_get_panel_data against the fake Grafana: it reproduces a snapshot's query exactly (maxDataPoints,
intervalMs, the constant variables). Offline.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from grafana_fake import URL, FakeGrafana
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.grafana_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeGrafana:
    return FakeGrafana("12.2.1").install(monkeypatch)


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, fake: FakeGrafana) -> MCPServer:
    del fake
    configurations = tmp_path / "configurations"
    configurations.mkdir()
    (configurations / "grafana_api_configuration.json").write_text(json.dumps({"server_address": URL, "token": "token-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "grafana_api", configurations))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"grafana_api_{tool_name}", arguments))
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


def call_error(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> str:
    with pytest.raises(ToolError) as error_info:
        asyncio.run(mcp_server.call_tool(f"grafana_api_{tool_name}", arguments))
    return str(error_info.value)


@pytest.mark.unit
def test_no_snapshot_tools_in_grafana_api(mcp_server: MCPServer) -> None:
    names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    assert names and not [name for name in names if name.startswith("grafana_api_snapshot_")], "the snapshot tools are horey.snapshot_api's"


@pytest.mark.unit
def test_get_panel_data_reproduces_a_snapshot_query(mcp_server: MCPServer, fake: FakeGrafana) -> None:
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-status", panel_id=4, time_from="1797710700000",
                  time_to="1797732300000", max_data_points=500, interval_ms=60000, include_queries=True)
    query = fake.requests_of("POST", "/api/ds/query")[-1][2]["queries"][0]
    assert (query["maxDataPoints"], query["intervalMs"]) == (500, 60000)
    assert query["rawSql"].endswith("LIMIT 10"), "a constant variable's value is its query"
    assert result["resolved_variables"]["limit"] == "10"
    call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-status", panel_id=4)
    assert "intervalMs" not in fake.requests_of("POST", "/api/ds/query")[-1][2]["queries"][0], "unchanged without interval_ms"
    assert "max_data_points must be between 1 and 100000" in call_error(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-status",
                                                                         panel_id=4, max_data_points=0)
