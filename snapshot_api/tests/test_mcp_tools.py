"""
Testing the snapshot_api MCP tools through MCPServer with fake products: the tool listing, the targets and product status,
the generic tools on a product's snapshots (status, list, get, health, compare, get_finding, delete), the lookup by id
across products, id clashes, a broken product that leaves the others usable, target checks, output limits. Offline.
"""

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import fake_product
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.snapshot_api.mcp_tools import register_mcp_tools
from horey.snapshot_api.products import ProductRegistry
from horey.snapshot_contract.output import MAX_OUTPUT_CHARACTERS

# pylint: disable= missing-function-docstring

GENERIC = {"list_configurations": True, "status": True, "list": True, "get": True, "health": True, "compare": False, "get_finding": True, "delete": False}


@pytest.fixture(name="server")
def fixture_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    for name in ("fake", "fake_other", "old_contract"):
        monkeypatch.setenv(f"HOREY_{name.upper()}_SNAPSHOTS_DIR", str(tmp_path / f"snapshots-{name}"))
    fake_product.SERVERS.clear()
    configurations = tmp_path / "configurations"
    configurations.mkdir()
    for suffix, values in (("fake", {"product": "fake", "name": "target_horey", "providers": {"items": {"server": "server-horey"}}}),
                           ("other", {"product": "fake_other", "name": "target_horey_other", "providers": {"items": {"server": "server-horey-other"}}}),
                           ("invalid", {"product": "fake", "name": "target horey invalid", "providers": {}})):
        (configurations / f"snapshot_api_configuration_{suffix}.json").write_text(json.dumps(values))
    mcp_server = MCPServer("horey")
    registry = MCPToolsRegistry(mcp_server, "snapshot_api", configurations)
    register_mcp_tools(registry, ProductRegistry(fake_product.CLASSES))
    mcp_server.registry_horey = registry  # type: ignore[attr-defined]
    return mcp_server


def call(server: MCPServer, tool: str, **arguments: Any) -> Any:
    result = asyncio.run(server.call_tool(f"snapshot_api_{tool}", arguments))
    content = result.structured_content  # type: ignore[union-attr]
    content = content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content
    assert len(json.dumps(content)) <= MAX_OUTPUT_CHARACTERS
    return content


def call_error(server: MCPServer, tool: str, **arguments: Any) -> str:
    with pytest.raises(ToolError) as error_info:
        asyncio.run(server.call_tool(f"snapshot_api_{tool}", arguments))
    return str(error_info.value)


@pytest.mark.unit
def test_tool_listing(server: MCPServer) -> None:
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    for name, read_only in GENERIC.items():
        assert tools[f"snapshot_api_{name}"].annotations.read_only_hint is read_only, name
        assert len(tools[f"snapshot_api_{name}"].description or "") > 100, name
    assert {"snapshot_api_fake_create", "snapshot_api_fake_other_create"} <= set(tools) and "snapshot_api_broken_create" not in tools
    registry = server.registry_horey  # type: ignore[attr-defined]
    assert len(registry.tool_names) == len(set(registry.tool_names)), "list_configurations registered once"
    assert "snapshot_api_list_configurations" in tools["snapshot_api_compare"].description


@pytest.mark.unit
def test_targets_and_product_status(server: MCPServer) -> None:
    listing = call(server, "list_configurations")
    by_name = {item["configuration_name"]: item for item in listing["configurations"]}
    assert by_name["snapshot_api_configuration_fake.json"]["product"] == "fake" and "error" in by_name["snapshot_api_configuration_invalid.json"]
    assert listing["products"]["fake"] == "available" and listing["products"]["fake_other"] == "available"
    assert "failed to import (ImportError: No module named 'horey.broken_api')" in listing["products"]["broken"]
    assert "written against snapshot contract 0.9.0" in listing["products"]["old_contract"]


@pytest.mark.unit
def test_generic_tools_on_a_product(server: MCPServer) -> None:
    before = call(server, "fake_create", label="before-upgrade", configuration_name="snapshot_api_configuration_fake.json")
    assert before["status"] == "complete" and before["next_steps"][0] == f"snapshot_api_health(snapshot_id={before['snapshot_id']!r})"
    assert before["next_steps"][1].startswith("after the upgrade: snapshot_api_fake_create(label='after-upgrade'")
    health = call(server, "health", snapshot_id=before["snapshot_id"], min_severity="info")
    assert [item["category"] for item in health["findings"]] == ["item_bad"] and health["fake_version"] == "1.0.0"
    fake_product.SERVERS["server-horey"]["item-horey-2"] = 99
    after = call(server, "fake_create", label="after-upgrade", baseline_snapshot_id=before["snapshot_id"],
                 configuration_name="snapshot_api_configuration_fake.json")
    assert after["next_steps"] == [f"snapshot_api_compare(before_snapshot_id={before['snapshot_id']!r}, after_snapshot_id={after['snapshot_id']!r})"]
    comparison = call(server, "compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"])
    assert comparison["verdict"] == "WARN" and comparison["product"] == "fake" and comparison["findings"][0]["category"] == "item_changed"
    finding = call(server, "get_finding", comparison_id=comparison["comparison_id"], finding_id=comparison["findings"][0]["id"])
    assert [item["fragment"] for item in finding["evidence"]] == [20, 99]
    assert finding["next_steps"] == [f"snapshot_api_get(snapshot_id={after['snapshot_id']!r}, path='items/item-horey-2.json')"]
    item = call(server, "get", snapshot_id=after["snapshot_id"], path="items/item-horey-2.json")
    assert json.loads(item["content"]) == {"name": "item-horey-2", "value": 99}
    report = call(server, "get", snapshot_id=comparison["comparison_id"], path="report.md", max_characters=1000)
    assert report["content"].startswith("# fake snapshot comparison: WARN")
    status = call(server, "status", snapshot_id=after["snapshot_id"])
    assert status["status"] == "complete" and status["being_written"] is False and status["product"] == "fake"
    listing = call(server, "list")
    assert [item["snapshot_id"] for item in listing["snapshots"]] == [after["snapshot_id"], before["snapshot_id"]]
    assert all(item["product"] == "fake" for item in listing["snapshots"]) and listing["retention_limit"] == 3
    assert call(server, "list", configuration_name="snapshot_api_configuration_other.json")["count"] == 0
    suppressed = call(server, "compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"], min_severity="info",
                      classifications=["unknown"], location={"item": "item-horey-2.json"})
    assert suppressed["total"] == 1
    assert call(server, "delete", snapshot_id=after["snapshot_id"]) == {"snapshot_id": after["snapshot_id"], "deleted": True,
                                                                         "comparisons_deleted": [comparison["comparison_id"]]}
    assert call(server, "delete", snapshot_id=after["snapshot_id"])["deleted"] is False


@pytest.mark.unit
def test_lookup_across_products_clashes_and_product_mismatch(server: MCPServer, tmp_path: Path) -> None:
    fake = call(server, "fake_create", label="fake", configuration_name="snapshot_api_configuration_fake.json")
    other = call(server, "fake_other_create", label="other", configuration_name="snapshot_api_configuration_other.json")
    assert call(server, "status", snapshot_id=other["snapshot_id"])["product"] == "fake_other"
    assert "compare snapshots of the same product" in call_error(server, "compare", before_snapshot_id=fake["snapshot_id"], after_snapshot_id=other["snapshot_id"])
    source = tmp_path / "snapshots-fake" / fake["snapshot_id"]
    target = tmp_path / "snapshots-fake_other" / fake["snapshot_id"]
    shutil.copytree(source, target)
    manifest = json.loads((target / "manifest.json").read_text())
    for path in (source / "manifest.json", target / "manifest.json"):
        path.write_text(json.dumps({**{key: value for key, value in manifest.items() if key != "product"}, "fake_other": {"version": "1.0.0"}}))
    assert "pass product, one of them" in call_error(server, "status", snapshot_id=fake["snapshot_id"])
    assert call(server, "status", snapshot_id=fake["snapshot_id"], product="fake_other")["product"] == "fake_other"


@pytest.mark.unit
def test_errors(server: MCPServer) -> None:
    unknown = call_error(server, "status", snapshot_id="20261220T030700Z-before-upgrade-3fa2c1")
    assert "Unknown snapshot" in unknown and "List the existing ones with snapshot_api_list" in unknown
    assert "Invalid snapshot id" in call_error(server, "get", snapshot_id="../etc")
    assert "is for fake_other, not fake" in call_error(server, "fake_create", label="x", configuration_name="snapshot_api_configuration_other.json")
    assert "name must be a short name" in call_error(server, "fake_create", label="x", configuration_name="snapshot_api_configuration_invalid.json")
    assert "The broken product is not available" in call_error(server, "list", product="broken")
