"""
Testing the raw read-only inspection tools of horey.opensearch_api against the fake cluster, tool by tool: every tool is
listed with a docstring and read-only annotations, the answers, the secrets never returned (user hashes, channel URLs
and tokens), not_available results, output limits and pages, monitor dry runs, raw mappings with hashes, search options,
and that no request could change the cluster. Offline.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer

from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.opensearch_api.mcp_tools import register_mcp_tools
from horey.opensearch_api.opensearch_api import OpensearchAPI
from horey.opensearch_api.opensearch_reads import OpensearchReadsMixin
from horey.opensearch_api.testing.opensearch_fake import URL, FakeOpenSearch
from horey.snapshot_contract.output import MAX_OUTPUT_CHARACTERS

# pylint: disable= missing-function-docstring

NEW_TOOLS = ("get_cluster_info", "get_cluster_settings", "list_nodes", "get_nodes_stats", "list_plugins", "list_shards", "explain_allocation",
             "get_index_settings", "get_index_stats", "list_aliases", "list_data_streams", "get_index_templates", "get_index_management_policy",
             "explain_index_management", "list_index_management_jobs", "list_tasks", "list_snapshot_repositories", "list_snapshots", "list_security_roles",
             "list_security_role_mappings", "list_security_users", "list_security_tenants", "list_security_action_groups", "list_saved_objects",
             "get_notification_channels", "execute_monitor_dry_run")


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenSearch:
    return FakeOpenSearch("3.7.0").install(monkeypatch)


@pytest.fixture(name="server")
def fixture_server(tmp_path: Path, fake: FakeOpenSearch) -> MCPServer:
    del fake
    (tmp_path / "opensearch_api_configuration.json").write_text(json.dumps({"server_address": URL, "user": "user-horey", "password": "password-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "opensearch_api", tmp_path))
    return mcp_server


def call(server: MCPServer, tool: str, **arguments: Any) -> Any:
    result = asyncio.run(server.call_tool(f"opensearch_api_{tool}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    if content is None:
        texts = [item.text for item in result.content]  # type: ignore[union-attr]
        content = json.loads(texts[0]) if len(texts) == 1 else [json.loads(text) for text in texts]
    content = content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content
    assert len(json.dumps(content)) <= MAX_OUTPUT_CHARACTERS, tool
    return content


@pytest.mark.unit
def test_every_new_tool_is_listed_read_only_with_a_docstring(server: MCPServer) -> None:
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    for name in NEW_TOOLS:
        tool = tools[f"opensearch_api_{name}"]
        assert tool.annotations.read_only_hint is True and len(tool.description or "") > 40, name
        assert "configuration_name" in json.dumps(tool.input_schema if hasattr(tool, "input_schema") else tool.inputSchema), name
    assert "kind" not in json.dumps(tools["opensearch_api_list_security_roles"].input_schema if hasattr(tools["opensearch_api_list_security_roles"], "input_schema")
                                    else tools["opensearch_api_list_security_roles"].inputSchema)


@pytest.mark.unit
def test_no_read_is_shadowed_by_the_client() -> None:
    reads = {name for name in vars(OpensearchReadsMixin) if not name.startswith("_")} - {"get_json"}
    shadowed = sorted(name for name in reads if name in vars(OpensearchAPI))
    assert not shadowed, f"OpensearchAPI methods hide the masked/typed reads: {shadowed}"


@pytest.mark.unit
def test_cluster_and_nodes(server: MCPServer, fake: FakeOpenSearch) -> None:
    assert call(server, "get_cluster_info")["version"]["number"] == "3.7.0"
    settings = call(server, "get_cluster_settings", include_defaults=True)
    assert set(settings["settings"]) == {"persistent", "transient", "defaults"}
    assert [node["name"] for node in call(server, "list_nodes")] == ["node-horey-1", "node-horey-2", "node-horey-3"]
    assert call(server, "get_nodes_stats", metrics=["jvm"])["count"] == 3
    assert {plugin["component"] for plugin in call(server, "list_plugins")} >= {"opensearch-alerting", "opensearch-security"}
    unassigned = call(server, "list_shards", state="UNASSIGNED")
    assert unassigned["count"] == 2 and all(shard["index"] == "index_horey-odd-1" for shard in unassigned["shards"])
    assert call(server, "explain_allocation")["can_allocate"] == "no"
    fake.indices["index_horey-odd-1"]["health"] = "green"
    assert call(server, "explain_allocation") == {"unassigned_shards": False}
    assert call(server, "list_tasks") == {"tasks": [], "pending_tasks": []}


@pytest.mark.unit
def test_indices_templates_and_ism(server: MCPServer) -> None:
    settings = call(server, "get_index_settings", index="index_horey-2026.*")
    assert settings["count"] == 3 and settings["indices"]["index_horey-2026.12"]["index.version.created"] == "3070099"
    assert call(server, "get_index_stats", index="index_horey-2026.12")["indices"]["index_horey-2026.12"]["primaries"]["docs"]["count"] > 0
    assert call(server, "list_aliases")["indices"]["index_horey-2026.12"] == ["index_horey-current"]
    assert call(server, "list_data_streams") == {"count": 0, "data_streams": []}
    templates = call(server, "get_index_templates", name_contains="horey")["templates"]
    assert templates["composable"]["template-horey"]["priority"] == 100 and "component-horey" in templates["component"]
    raw = call(server, "get_index_mapping", index="index_horey-2026.*", raw=True)
    assert raw["count"] == 3 and len({item["hash"] for item in raw["indices"]}) == 1, "equal mappings, equal hashes"
    assert call(server, "get_index_management_policy", policy_id="policy-horey-retention")["total_policies"] == 1
    explain = call(server, "explain_index_management", index="index_horey-*")
    assert explain["indices"]["index_horey-2026.10"]["policy_id"] == "policy-horey-retention"
    jobs = call(server, "list_index_management_jobs")
    assert jobs["snapshot_management"]["not_available"] is True and jobs["rollups"]["total_rollups"] == 0


@pytest.mark.unit
def test_secrets_are_never_returned(server: MCPServer, fake: FakeOpenSearch) -> None:
    users = call(server, "list_security_users")
    assert users["items"]["user-horey"]["backend_roles"] == ["backend-horey"] and "hash" not in json.dumps(users)
    channels = call(server, "get_notification_channels")
    assert channels["count"] == 1 and channels["channels"][0]["config"]["slack"]["url"]["host"] == "hooks.horey.com"
    assert "token-horey" not in json.dumps(channels) and "services" not in json.dumps(channels)
    assert call(server, "list_snapshot_repositories") == {"cs-automated-horey": {"type": "s3", "settings": {"bucket": "bucket-horey"}}}
    assert call(server, "list_security_roles")["items"]["role-horey-read"]["cluster_permissions"] == ["cluster_monitor"]
    assert call(server, "list_security_role_mappings")["count"] == 1 and call(server, "list_security_tenants")["count"] == 2
    assert call(server, "list_security_action_groups")["count"] == 1
    fake.permanent_failures["_plugins/_security/api/tenants"] = (404, {"error": "no security plugin"})
    assert call(server, "list_security_tenants")["not_available"] is True


@pytest.mark.unit
def test_snapshots_saved_objects_and_dry_runs(server: MCPServer, fake: FakeOpenSearch) -> None:
    assert call(server, "list_snapshots", repository="cs-automated-horey")[0]["state"] == "SUCCESS"
    dashboards = call(server, "list_saved_objects", object_type="dashboard")
    assert dashboards["saved_objects"][0]["title"] == "Dashboard Horey" and dashboards["total"] == 1
    run = call(server, "execute_monitor_dry_run", monitor_id="monitor-horey-1", period_end=1797730000000)
    assert run["period_end"] == 1797730000000 and run["input_results"]["results"][0]["hits"]["total"]["value"] > 0
    assert any("dryrun=true" in json.dumps(call_) or call_[1].endswith("/_execute") for call_ in fake.requests_of("POST", "_plugins/_alerting/monitors/monitor-horey-1"))


@pytest.mark.unit
def test_monitor_pages_and_output_limits(server: MCPServer, fake: FakeOpenSearch) -> None:
    for index in range(4, 400):
        fake.monitors[f"monitor-horey-{index:03d}"] = fake.make_monitor(f"monitor-horey-{index:03d}", f"Monitor Horey {index} " + "x" * 300, "value-horey-a")
    first = call(server, "list_monitors", limit=1000)
    assert first["total"] == 399 and first["truncated"] and first["next_offset"] == len(first["monitors"])
    second = call(server, "list_monitors", limit=50, offset=first["next_offset"])
    assert second["offset"] == first["next_offset"] and second["monitors"][0]["id"] != first["monitors"][0]["id"]
    assert set(first["monitors"][0]) == {"id", "name", "monitor_type", "enabled", "schedule", "triggers"}
    full = call(server, "list_monitors", compact=False, limit=2)
    assert full["monitors"][0]["inputs"] and full["next_offset"] == 2


@pytest.mark.unit
def test_search_options_and_no_write_ever(server: MCPServer, fake: FakeOpenSearch) -> None:
    result = call(server, "search", index="index_horey-2026.12", query={"match_all": {}}, time_from=None, time_to=None, size=1, timeout_seconds=20,
                  request_cache=True)
    assert result["total"] > 0
    method, path, body = fake.calls[-1]
    assert method == "POST" and path == "index_horey-2026.12/_search" and body["timeout"] == "20s"
    for tool in NEW_TOOLS:
        arguments = {"index": "index_horey-*"} if tool in ("get_index_settings", "get_index_stats", "explain_index_management") else {}
        arguments.update({"repository": "cs-automated-horey"} if tool == "list_snapshots" else {})
        arguments.update({"object_type": "dashboard"} if tool == "list_saved_objects" else {})
        arguments.update({"monitor_id": "monitor-horey-1"} if tool == "execute_monitor_dry_run" else {})
        call(server, tool, **arguments)
    assert {method for method, _, _ in fake.calls} <= {"GET", "POST"}
    assert all(path.endswith(("_search", "_count", "/_execute")) for method, path, _ in fake.calls if method == "POST")
