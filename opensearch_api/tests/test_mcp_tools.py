"""
Testing horey.opensearch_api MCP tools. Offline: the OpenSearch HTTP API is mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer

from horey.opensearch_api import mcp_tools
from horey.opensearch_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

URL = "https://opensearch.horey.com"


def response(payload: Any, status_code: int = 200) -> MagicMock:
    ret = MagicMock()
    ret.status_code = status_code
    ret.json.return_value = payload
    ret.text = json.dumps(payload)
    return ret


def hit(index: int) -> dict[str, Any]:
    return {"_index": "logs-horey-2026.01", "_id": str(index),
            "_source": {"@timestamp": f"2026-01-01T00:00:0{index}Z", "message": f"line {index}"}}


@pytest.fixture(name="http")
def fixture_http(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    http = {"calls": [], "answers": {}}

    def answer(method, url, data=None, json_body=None):
        body = json.loads(data) if data else json_body
        http["calls"].append((method, url, body))
        for (answer_method, path), payload in http["answers"].items():
            if answer_method == method and path in url:
                return response(payload(body) if callable(payload) else payload)
        return response({"error": "not mocked"}, 404)

    monkeypatch.setattr("horey.opensearch_api.opensearch_api.requests.get",
                        lambda url, json=None, **_: answer("GET", url, json_body=json))
    monkeypatch.setattr("horey.opensearch_api.opensearch_api.requests.post",
                        lambda url, data=None, **_: answer("POST", url, data=data))
    monkeypatch.setattr("horey.opensearch_api.opensearch_api.requests.delete",
                        lambda url, data=None, **_: answer("DELETE", url, data=data))
    return http


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, http: dict[str, Any]) -> MCPServer:
    del http
    (tmp_path / "opensearch_api_configuration.json").write_text(json.dumps(
        {"server_address": URL, "user": "user-horey", "password": "password-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "opensearch_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"opensearch_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


@pytest.mark.unit
def test_tools_registered(mcp_server: MCPServer) -> None:
    names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    assert {"opensearch_api_search", "opensearch_api_count", "opensearch_api_get_index_mapping",
            "opensearch_api_download_logs", "opensearch_api_get_monitor", "opensearch_api_list_alerts"} <= names


@pytest.mark.unit
def test_search(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["answers"][("POST", "logs-horey-*/_search")] = {
        "took": 5, "timed_out": False, "hits": {"total": {"value": 1, "relation": "eq"}, "hits": [
            {"_index": "logs-horey-2026.01", "_id": "1", "_source": {"message": "x" * 50}}]},
        "aggregations": {"per_host": {"buckets": [{"key": "host-horey", "doc_count": 1}]}}}
    result = call(mcp_server, "search", index="logs-horey-*", query='host:"host-horey"', time_from="now-2h",
                  aggregations={"per_host": {"terms": {"field": "host.keyword"}}}, max_string_length=10)
    _, url, body = http["calls"][0]
    assert url.startswith(f"{URL}/logs-horey-*/_search?")
    assert body["query"] == {"bool": {"must": [{"query_string": {"query": 'host:"host-horey"'}}],
                                      "filter": [{"range": {"@timestamp": {"gte": "now-2h", "lte": "now"}}}]}}
    assert body["aggs"] == {"per_host": {"terms": {"field": "host.keyword"}}}
    assert result["total"] == 1
    assert result["hits"][0]["_source"]["message"] == "x" * 10 + "... [40 more characters]"
    assert result["aggregations"]["per_host"]["buckets"][0]["key"] == "host-horey"


@pytest.mark.unit
def test_count_with_dsl_and_no_time_bounds(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["answers"][("POST", "/_count")] = {"count": 42}
    assert call(mcp_server, "count", index="logs-horey-*", query={"term": {"level": "ERROR"}},
                time_from=None, time_to=None) == 42
    assert http["calls"][0][2] == {"query": {"term": {"level": "ERROR"}}}


@pytest.mark.unit
def test_get_index_mapping(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["answers"][("GET", "logs-horey-*/_mapping")] = {
        "logs-horey-2026.01": {"mappings": {"properties": {
            "host": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
            "process": {"properties": {"pid": {"type": "long"}}}}}},
        "logs-horey-2026.02": {"mappings": {"properties": {"process": {"properties": {"pid": {"type": "keyword"}}}}}}}
    assert call(mcp_server, "get_index_mapping", index="logs-horey-*") == {
        "host": "text", "host.keyword": "keyword", "process.pid": ["keyword", "long"]}


@pytest.mark.unit
def test_download_logs(mcp_server: MCPServer, http: dict[str, Any], tmp_path: Path,
                       monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_tools, "DOWNLOADS_DIR_PATH", tmp_path / "downloads")
    http["answers"][("POST", "logs-horey-*/_search?scroll=2m")] = {"_scroll_id": "scroll-1",
                                                                  "hits": {"hits": [hit(1), hit(2)]}}
    pages = iter([{"_scroll_id": "scroll-2", "hits": {"hits": [hit(3)]}}, {"_scroll_id": "scroll-2",
                                                                          "hits": {"hits": []}}])
    http["answers"][("POST", "_search/scroll")] = lambda _: next(pages)
    http["answers"][("DELETE", "_search/scroll")] = {"succeeded": True}

    result = call(mcp_server, "download_logs", index="logs-horey-*", query='"session-horey"',
                  file_name="session-horey.ndjson")
    lines = Path(result["file_path"]).read_text().splitlines()
    assert result["documents"] == 3
    assert [json.loads(line)["_id"] for line in lines] == ["1", "2", "3"]
    assert sorted(http["calls"][-1][2]["scroll_id"]) == ["scroll-1", "scroll-2"]

    for bad_name in ["../escape", "/tmp/abs", ".hidden"]:
        with pytest.raises(Exception, match="plain file name"):
            asyncio.run(mcp_server.call_tool("opensearch_api_download_logs", {
                "index": "logs-horey-*", "query": "x", "file_name": bad_name}))
    with pytest.raises(Exception, match="overwrite=True"):
        asyncio.run(mcp_server.call_tool("opensearch_api_download_logs", {
            "index": "logs-horey-*", "query": "x", "file_name": "session-horey.ndjson"}))


@pytest.mark.unit
def test_get_monitor_and_list_alerts(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["answers"][("GET", "_plugins/_alerting/monitors/alerts")] = {"alerts": [
        {"id": "alert-horey", "monitor_id": "monitor-horey", "monitor_name": "Errors", "trigger_name": "Too many",
         "state": "ACTIVE", "severity": "1", "start_time": 1767225600000}]}
    http["answers"][("GET", "_plugins/_alerting/monitors/monitor-horey")] = {"monitor": {
        "name": "Errors", "monitor_type": "query_level_monitor", "enabled": True,
        "inputs": [{"search": {"indices": ["logs-horey-*"]}}], "triggers": [{"name": "Too many"}]}}
    alerts = call(mcp_server, "list_alerts", monitor_id="monitor-horey")
    assert alerts[0]["state"] == "ACTIVE"
    assert "alertState=ACTIVE" in http["calls"][0][1] and "monitorId=monitor-horey" in http["calls"][0][1]
    monitor = call(mcp_server, "get_monitor", monitor_id="monitor-horey")
    assert monitor["inputs"] == [{"search": {"indices": ["logs-horey-*"]}}]
