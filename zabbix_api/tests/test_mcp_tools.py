"""
Testing horey.zabbix_api MCP tools. Offline: the Zabbix JSON-RPC API is mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer

from horey.zabbix_api.mcp_tools import register_mcp_tools
from horey.zabbix_api.zabbix_api import ZabbixAPI
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring


class FakeRPC:
    """
    Records the calls, answers per method.
    """

    def __init__(self):
        self.answers = {}
        self.calls = []

    def post(self, _, method, params=None):
        self.calls.append((method, params))
        answer = self.answers[method]
        return answer(params) if callable(answer) else answer


@pytest.fixture(name="rpc")
def fixture_rpc(monkeypatch: pytest.MonkeyPatch) -> FakeRPC:
    rpc = FakeRPC()
    rpc.answers["user.login"] = "token-horey"
    monkeypatch.setattr(ZabbixAPI, "post", lambda self, method, params=None: rpc.post(self, method, params))
    return rpc


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, rpc: FakeRPC) -> MCPServer:
    del rpc
    (tmp_path / "zabbix_api_configuration.json").write_text(json.dumps(
        {"server": "https://zabbix.horey.com", "password": "password-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "zabbix_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"zabbix_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


@pytest.mark.unit
def test_tools_registered(mcp_server: MCPServer) -> None:
    names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    assert {"zabbix_api_list_items", "zabbix_api_get_history", "zabbix_api_list_triggers"} <= names


@pytest.mark.unit
def test_list_items(mcp_server: MCPServer, rpc: FakeRPC) -> None:
    rpc.answers["host.get"] = [{"hostid": "10"}]
    rpc.answers["item.get"] = [{"itemid": "1", "name": "nvme0n1: Disk read await", "key_": "vfs.dev.read.await[nvme0n1]",
                                "value_type": "0", "units": "!ms", "lastvalue": "12.5", "lastclock": "1767225600",
                                "state": "0", "status": "0", "error": "", "hosts": [{"host": "host-horey"}]}]
    items = call(mcp_server, "list_items", host="host-horey", key_contains="nvme0n1")
    assert items == [{"itemid": "1", "name": "nvme0n1: Disk read await", "key": "vfs.dev.read.await[nvme0n1]",
                      "hosts": ["host-horey"], "value_type": "float", "units": "!ms", "lastvalue": "12.5",
                      "prevvalue": None, "lastclock": "1767225600", "delay": None, "state": "0", "enabled": True,
                      "error": None}]
    item_params = dict(rpc.calls)["item.get"]
    assert item_params["hostids"] == ["10"]
    assert item_params["search"] == {"key_": "nvme0n1"}


@pytest.mark.unit
def test_get_history_groups_value_types(mcp_server: MCPServer, rpc: FakeRPC) -> None:
    rpc.answers["item.get"] = [
        {"itemid": "1", "name": "read await", "key_": "read", "value_type": "0", "units": "ms", "hosts": []},
        {"itemid": "2", "name": "state", "key_": "state", "value_type": "1", "units": "", "hosts": []}]

    def history(params):
        if params["history"] == 0:
            # DESC, newest first.
            return [{"itemid": "1", "clock": "300", "value": "30"}, {"itemid": "1", "clock": "200", "value": "5"},
                    {"itemid": "1", "clock": "100", "value": "10"}]
        return [{"itemid": "2", "clock": "100", "value": "ok"}]

    rpc.answers["history.get"] = history
    result = call(mcp_server, "get_history", item_ids=["1", "2"], time_from=0, time_till=1000, max_points=2)
    by_id = {item["itemid"]: item for item in result}
    assert by_id["1"]["count"] == 3
    assert (by_id["1"]["min"], by_id["1"]["max"], by_id["1"]["avg"]) == (5.0, 30.0, 15.0)
    assert by_id["1"]["max_clock"] == 300
    assert by_id["1"]["values"] == [[200, "5"], [300, "30"]]
    assert by_id["1"]["truncated"] is True
    assert "min" not in by_id["2"]
    assert by_id["2"]["values"] == [[100, "ok"]]
    assert sorted(params["history"] for method, params in rpc.calls if method == "history.get") == [0, 1]


@pytest.mark.unit
def test_list_triggers_with_template(mcp_server: MCPServer, rpc: FakeRPC) -> None:
    def triggers(params):
        if params.get("templated"):
            return [{"triggerid": "50", "hosts": [{"host": "template-horey", "name": "Template Horey"}]}]
        return [{"triggerid": "5", "description": "nvme0n1: Disk read request responses are too high",
                 "expression": "min(/host-horey/vfs.dev.read.await[nvme0n1],15m)>20", "priority": "2",
                 "value": "1", "status": "0", "lastchange": "1767225600", "templateid": "50", "error": "",
                 "hosts": [{"host": "host-horey"}], "items": [{"itemid": "1", "key_": "vfs.dev.read.await[nvme0n1]"}]}]

    rpc.answers["trigger.get"] = triggers
    result = call(mcp_server, "list_triggers", only_problems=True)
    assert result[0]["severity"] == "warning"
    assert result[0]["value"] == "problem"
    assert result[0]["templates"] == ["Template Horey"]
    assert result[0]["items"] == [{"itemid": "1", "key": "vfs.dev.read.await[nvme0n1]"}]
    assert rpc.calls[1][1]["filter"] == {"value": 1}
