"""
Testing the snapshot MCP tools through MCPServer against the fake Grafana: annotations and docstrings, the agent
workflow (create, continue with next_call, health, replay, compare, get_finding, get), output sizes and pagination,
error texts, no email addresses in outputs. Offline.
"""

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.grafana_api.mcp_formatting import MAX_OUTPUT_CHARACTERS
from horey.grafana_api.mcp_tools import register_mcp_tools
from horey.grafana_api.snapshot_storage import SnapshotStorage
from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from grafana_fake import URL, FakeGrafana, sql_dashboard

# pylint: disable= missing-function-docstring, unused-argument

TOOLS = {"snapshot_create": (False, True, False), "snapshot_status": (True, False, True), "snapshot_list": (True, False, True),
         "snapshot_get": (True, False, True), "snapshot_health": (True, False, True), "snapshot_compare": (False, False, True),
         "snapshot_get_finding": (True, False, True), "snapshot_delete": (False, True, True)}


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGrafana:
    monkeypatch.setenv("HOREY_GRAFANA_SNAPSHOTS_DIR", str(tmp_path / "snapshots"))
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
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    content = content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content
    text = json.dumps(content)
    assert len(text) <= MAX_OUTPUT_CHARACTERS, f"{tool_name} output of {len(text)} characters"
    assert not re.search(r"[\w.%+-]+@horey\.com", text), f"{tool_name} returned an email address"
    return content


def call_error(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> str:
    with pytest.raises(ToolError) as error_info:
        asyncio.run(mcp_server.call_tool(f"grafana_api_{tool_name}", arguments))
    return str(error_info.value)


def create_complete(mcp_server: MCPServer, **arguments: Any) -> dict[str, Any]:
    result = call(mcp_server, "snapshot_create", **arguments)
    calls = 1
    while result["status"] == "incomplete":
        result = call(mcp_server, "snapshot_create", **result["next_call"]["arguments"])
        calls += 1
        assert calls < 100
    return result


@pytest.mark.unit
def test_tools_annotations_and_docstrings(mcp_server: MCPServer) -> None:
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    for name, (read_only, destructive, idempotent) in TOOLS.items():
        annotations = tools[f"grafana_api_{name}"].annotations
        assert (annotations.read_only_hint, annotations.destructive_hint, annotations.idempotent_hint) == (read_only, destructive, idempotent), name
        assert len(tools[f"grafana_api_{name}"].description or "") > 150, name
    create = tools["grafana_api_snapshot_create"].description
    for text in ("baseline_snapshot_id=<the before snapshot id>", "next_call", "until status is \"complete\"", "restart loses them all",
                 "Only 3 snapshots per Grafana server are kept", "Never changes Grafana", "snapshot_compare"):
        assert text in create, text
    assert "pre_existing" in tools["grafana_api_snapshot_compare"].description
    assert "snapshots are lost when the mcp server restarts" in tools["grafana_api_snapshot_status"].description.lower()


@pytest.mark.unit
def test_agent_workflow(mcp_server: MCPServer, fake: FakeGrafana, tmp_path: Path) -> None:  # pylint: disable= too-many-locals
    before = create_complete(mcp_server, label="before-upgrade")
    assert before["status"] == "complete" and before["health"]["critical"] == 1 and before["deleted_by_retention"] == []
    assert before["next_steps"][0] == f"grafana_api_snapshot_health(snapshot_id={before['snapshot_id']!r})"
    assert before["storage"]["retention_limit"] == 3 and before["path"].startswith(str(tmp_path))
    health = call(mcp_server, "snapshot_health", snapshot_id=before["snapshot_id"], min_severity="major")
    assert health["counts"]["critical"] == 1 and all(finding["severity"] in ("critical", "major") for finding in health["findings"])
    finding = call(mcp_server, "snapshot_get_finding", comparison_id=before["snapshot_id"], finding_id=health["findings"][0]["id"])
    assert finding["evidence"] and "fragment" in finding["evidence"][0]
    fake.version = "13.4.0"
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    after = create_complete(mcp_server, label="after-upgrade", baseline_snapshot_id=before["snapshot_id"])
    assert after["baseline_snapshot_id"] == before["snapshot_id"]
    assert after["next_steps"] == [f"grafana_api_snapshot_compare(before_snapshot_id={before['snapshot_id']!r}, after_snapshot_id={after['snapshot_id']!r})"]
    comparison = call(mcp_server, "snapshot_compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"])
    assert comparison["verdict"] == "FAIL" and comparison["comparison_id"] == f"{before['snapshot_id']}__{after['snapshot_id']}"
    assert comparison["headlines"] and comparison["hidden"]["pre_existing"] >= 4
    assert all(item["classification"] not in ("pre_existing", "improvement") for item in comparison["findings"])
    query_error = next(item for item in comparison["findings"] if item["category"] == "query_error_new")
    assert query_error["occurrences"]["count"] == 5 and query_error["grafana_url"].startswith(f"{URL}/d/")
    assert "time_from='" in query_error["next_steps"][0] and "interval_ms=" in query_error["next_steps"][0]
    full = call(mcp_server, "snapshot_get_finding", comparison_id=comparison["comparison_id"], finding_id=query_error["id"])
    assert {item["side"] for item in full["evidence"]} == {"before", "after"} and full["hint"] and full["occurrences"]["count"] == 5
    assert full["evidence"][1]["fragment"]["status"] == "error"
    everything = call(mcp_server, "snapshot_compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"],
                      classifications=["pre_existing"], min_severity="info")
    assert everything["findings"] and all(item["classification"] == "pre_existing" for item in everything["findings"])
    report = call(mcp_server, "snapshot_get", snapshot_id=comparison["comparison_id"], path="report.md")
    assert report["content"].startswith("# Grafana snapshot comparison: FAIL")
    manifest = call(mcp_server, "snapshot_get", snapshot_id=after["snapshot_id"])
    assert json.loads(manifest["content"])["snapshot_id"] == after["snapshot_id"] if manifest["next_offset"] is None else manifest["truncated"]
    rows = call(mcp_server, "snapshot_get", snapshot_id=after["snapshot_id"], path="dashboards/dashboard-horey-status/data/2.rows.json.gz", max_characters=300)
    assert rows["content"].splitlines()[0].startswith('{"ref_id": "A"') and rows["next_offset"] and rows["content"].endswith("\n")
    rest = call(mcp_server, "snapshot_get", snapshot_id=after["snapshot_id"], path="dashboards/dashboard-horey-status/data/2.rows.json.gz",
                offset=rows["next_offset"])
    assert rest["offset"] == rows["next_offset"]
    listing = call(mcp_server, "snapshot_list")
    assert [item["snapshot_id"] for item in listing["snapshots"]] == [after["snapshot_id"], before["snapshot_id"]] and listing["retention_limit"] == 3
    assert call(mcp_server, "snapshot_list", label_contains="BEFORE")["count"] == 1
    status = call(mcp_server, "snapshot_status", snapshot_id=after["snapshot_id"])
    assert status["status"] == "complete" and status["being_written"] is False
    deleted = call(mcp_server, "snapshot_delete", snapshot_id=after["snapshot_id"])
    assert deleted == {"snapshot_id": after["snapshot_id"], "deleted": True, "comparisons_deleted": [comparison["comparison_id"]]}
    assert call(mcp_server, "snapshot_delete", snapshot_id=after["snapshot_id"])["deleted"] is False, "idempotent"


@pytest.mark.unit
def test_incomplete_snapshot_continues_with_next_call(mcp_server: MCPServer, fake: FakeGrafana, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("horey.grafana_api.snapshot_mcp.MCP_MAX_RUNTIME_RANGE", (1, 600))
    fake.sleep_per_query = 0.2
    first = call(mcp_server, "snapshot_create", label="before-upgrade", max_runtime_seconds=2)
    assert first["status"] == "incomplete" and first["progress"]
    assert first["next_call"] == {"tool": "grafana_api_snapshot_create", "arguments": {"label": "before-upgrade", "snapshot_id": first["snapshot_id"],
                                                                                       "configuration_name": "grafana_api_configuration.json"}}
    status = call(mcp_server, "snapshot_status", snapshot_id=first["snapshot_id"])
    assert status["status"] == "incomplete" and status["next_call"] == first["next_call"]
    error = call_error(mcp_server, "snapshot_create", label="another")
    assert first["snapshot_id"] in error and "snapshot_delete" in error
    fake.sleep_per_query = 0
    result = call(mcp_server, "snapshot_create", **first["next_call"]["arguments"])
    assert result["status"] == "complete" and result["snapshot_id"] == first["snapshot_id"]


@pytest.mark.unit
def test_compare_output_pages(mcp_server: MCPServer, fake: FakeGrafana) -> None:
    fake.dashboards = {"dashboard-horey-sql": sql_dashboard(panels=80)}
    for panel in fake.dashboards["dashboard-horey-sql"]["dashboard"]["panels"]:
        panel["options"] = {"legend": True}
    before = create_complete(mcp_server, label="before", include_alerting=False, include_live_check=False)
    for panel in fake.dashboards["dashboard-horey-sql"]["dashboard"]["panels"]:
        panel["options"][f"option_horey_{panel['id']}"] = True
    after = create_complete(mcp_server, label="after", baseline_snapshot_id=before["snapshot_id"], include_alerting=False, include_live_check=False)
    first = call(mcp_server, "snapshot_compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"], limit=200)
    assert first["total"] >= 80 and first["next_offset"] and first["truncated"]
    second = call(mcp_server, "snapshot_compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"],
                  offset=first["next_offset"], limit=200)
    assert second["offset"] == first["next_offset"] and {item["id"] for item in second["findings"]}.isdisjoint({item["id"] for item in first["findings"]})


@pytest.mark.unit
def test_error_texts(mcp_server: MCPServer, fake: FakeGrafana) -> None:
    unknown = call_error(mcp_server, "snapshot_status", snapshot_id="20261220T030700Z-before-upgrade-3fa2c1")
    assert "Unknown snapshot" in unknown and "lost when the MCP server" in unknown
    baseline = call_error(mcp_server, "snapshot_create", label="after", baseline_snapshot_id="20261220T030700Z-before-upgrade-3fa2c1")
    assert "Unknown baseline snapshot" in baseline
    assert "max_runtime_seconds must be between 10 and 600" in call_error(mcp_server, "snapshot_create", label="x", max_runtime_seconds=5)
    assert "Invalid snapshot id" in call_error(mcp_server, "snapshot_get", snapshot_id="../etc")
    fake.credentials_valid = False
    assert "rejected the credentials" in call_error(mcp_server, "snapshot_create", label="before")
    fake.credentials_valid = True
    snapshot = create_complete(mcp_server, label="before", include_data=False)
    storage = SnapshotStorage()
    manifest = storage.load_manifest(snapshot["snapshot_id"])
    manifest["status"] = "incomplete"
    storage.write_manifest(snapshot["snapshot_id"], manifest)
    with storage.lock(snapshot["snapshot_id"]):
        locked = call_error(mcp_server, "snapshot_create", label="before", snapshot_id=snapshot["snapshot_id"])
    assert f"Snapshot {snapshot['snapshot_id']} is being written by another call" in locked
    manifest.update({"status": "complete", "format_version": "2.0.0"})
    storage.write_manifest(snapshot["snapshot_id"], manifest)
    incompatible = call_error(mcp_server, "snapshot_compare", before_snapshot_id=snapshot["snapshot_id"], after_snapshot_id=snapshot["snapshot_id"])
    assert "format version 2.0.0" in incompatible
    assert "Finding f-horey not found" in call_error(mcp_server, "snapshot_get_finding", comparison_id=snapshot["snapshot_id"], finding_id="f-horey")
    assert "no file" in call_error(mcp_server, "snapshot_get", snapshot_id=snapshot["snapshot_id"], path="dashboards/none.json")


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
