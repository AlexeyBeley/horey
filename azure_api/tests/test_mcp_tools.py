"""
Testing horey.azure_api MCP tools. Offline: the Azure clients and the ARM REST endpoint are mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

pytest.importorskip("azure.mgmt.network")

# pylint: disable= wrong-import-position
from mcp.server.mcpserver import MCPServer

from horey.azure_api import mcp_tools
from horey.azure_api.azure_clients.arm_rest_client import ArmRestClient
from horey.azure_api.azure_clients.azure_client import AzureClient
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

SUBSCRIPTION = "/subscriptions/00000000-0000-0000-0000-000000000000"
VM_ID = f"{SUBSCRIPTION}/resourceGroups/rg-horey/providers/Microsoft.Compute/virtualMachines/vm-horey"
NIC_ID = f"{SUBSCRIPTION}/resourceGroups/rg-horey/providers/Microsoft.Network/networkInterfaces/nic-horey"


@pytest.fixture(name="api")
def fixture_api(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    api = MagicMock()
    api.arm_rest_client = ArmRestClient()
    monkeypatch.setattr(mcp_tools, "AzureAPI", lambda configuration: api)
    return api


@pytest.fixture(name="rest")
def fixture_rest(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    rest = {"calls": [], "answers": []}

    def request(method, url, params=None, json=None, headers=None, timeout=None):  # pylint: disable= redefined-outer-name
        del timeout
        rest["calls"].append({"method": method, "url": url, "params": params, "json": json, "headers": headers})
        ret = MagicMock(status_code=200, url=url)
        ret.json.return_value = rest["answers"].pop(0)
        return ret

    step = MagicMock(subscription_id="00000000-0000-0000-0000-000000000000")
    monkeypatch.setattr(AzureClient, "get_connection_step", staticmethod(lambda: step))
    credential = MagicMock()
    credential.get_token.return_value = MagicMock(token="token-horey", expires_on=4102444800)
    monkeypatch.setattr(AzureClient, "get_credential", staticmethod(lambda connection_step=None: credential))
    monkeypatch.setattr("horey.azure_api.azure_clients.arm_rest_client.requests.request", request)
    return rest


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, api: MagicMock) -> MCPServer:
    del api
    (tmp_path / "azure_api_configuration.json").write_text(json.dumps({}))
    mcp_server = MCPServer("horey")
    register = MCPToolsRegistry(mcp_server, "azure_api", tmp_path)
    register.get_configuration = lambda *args, **kwargs: None
    mcp_tools.register_mcp_tools(register)
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"azure_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


@pytest.mark.unit
def test_tools_registered(mcp_server: MCPServer) -> None:
    names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    expected = {f"azure_api_{name}" for name in [
        "get_virtual_machine", "list_vm_extensions", "list_disks", "get_disk", "get_vm_size_limits",
        "get_boot_diagnostics", "get_resource_health", "list_service_health_events", "list_activity_log",
        "get_metrics", "list_metric_definitions", "run_log_analytics_query", "list_network_interfaces",
        "get_network_interface", "list_network_security_groups", "get_network_security_group", "list_route_tables",
        "get_route_table", "list_virtual_networks", "get_virtual_network", "list_load_balancers",
        "get_load_balancer", "list_application_gateways", "get_application_gateway", "list_nat_gateways",
        "list_private_endpoints", "list_private_dns_zones", "list_dns_records", "list_flow_logs",
        "get_flow_log_status", "list_public_ip_addresses", "get_effective_security_rules", "get_effective_routes",
        "verify_ip_flow", "get_next_hop", "get_load_balancer_backend_health",
        "get_application_gateway_backend_health"]}
    assert expected <= names
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    assert all(tools[name].annotations.read_only_hint for name in expected)  # type: ignore[union-attr]


@pytest.mark.unit
def test_get_virtual_machine(mcp_server: MCPServer, api: MagicMock) -> None:
    api.compute_client.get_virtual_machine_raw.return_value = {
        "name": "vm-horey", "id": VM_ID, "location": "westus2", "hardware_profile": {"vm_size": "Standard_D4s_v5"},
        "storage_profile": {"os_disk": {"name": "os-horey", "caching": "ReadWrite", "managed_disk": {"id": "disk"}},
                            "data_disks": [{"lun": 0, "name": "data-horey", "caching": "None",
                                            "managed_disk": {"id": "data", "storage_account_type": "Premium_LRS"}}]},
        "network_profile": {"network_interfaces": [{"id": NIC_ID}]},
        "instance_view": {"platform_fault_domain": 1, "statuses": [{"code": "PowerState/running"}],
                          "vm_agent": {"vm_agent_version": "2.0"}, "extensions": []}}
    vm = call(mcp_server, "get_virtual_machine", resource_group_name="rg-horey", name="vm-horey")
    assert vm["vm_size"] == "Standard_D4s_v5"
    assert vm["data_disks"] == [{"name": "data-horey", "lun": 0, "caching": "None", "managed_disk_id": "data",
                                 "storage_account_type": "Premium_LRS"}]
    assert vm["network_interface_ids"] == [NIC_ID]
    assert vm["statuses"] == [{"code": "PowerState/running"}]
    assert "extensions" not in vm


@pytest.mark.unit
def test_get_metrics(mcp_server: MCPServer, rest: dict[str, Any]) -> None:
    rest["answers"].append({"value": [{"name": {"value": "VM Uncached IOPS Consumed Percentage"}, "unit": "Percent",
                                       "timeseries": [{"metadatavalues": [], "data": [
                                           {"timeStamp": "t1", "average": 50.0, "maximum": 90.0},
                                           {"timeStamp": "t2", "average": 100.0, "maximum": 100.0},
                                           {"timeStamp": "t3"}]}]}]})
    metrics = call(mcp_server, "get_metrics", resource_id=VM_ID,
                   metric_names=["VM Uncached IOPS Consumed Percentage", "Disk Read Operations/Sec"],
                   start_time="2026-01-01T00:00:00Z", end_time="2026-01-01T01:00:00Z", max_points=1)
    request = rest["calls"][0]
    assert request["url"] == f"https://management.azure.com{VM_ID}/providers/Microsoft.Insights/metrics"
    assert request["params"]["metricnames"] == "VM Uncached IOPS Consumed Percentage,Disk Read Operations/Sec"
    assert request["params"]["timespan"] == "2026-01-01T00:00:00Z/2026-01-01T01:00:00Z"
    assert request["headers"] == {"Authorization": "Bearer token-horey"}
    series = metrics[0]["timeseries"][0]
    assert series["average"] == {"min": 50.0, "max": 100.0, "avg": 75.0, "last": 100.0}
    assert series["points"] == [{"timeStamp": "t2", "average": 100.0, "maximum": 100.0}]


@pytest.mark.unit
def test_list_activity_log_paging_and_filter(mcp_server: MCPServer, rest: dict[str, Any]) -> None:
    rest["answers"] += [{"value": [{"eventTimestamp": "t2", "operationName": {"localizedValue": "Restart VM"},
                                    "status": {"localizedValue": "Succeeded"}, "caller": "user-horey@horey.com"}],
                         "nextLink": "https://management.azure.com/next-horey"},
                        {"value": [{"eventTimestamp": "t1", "operationName": {"localizedValue": "Update VM"}}]}]
    events = call(mcp_server, "list_activity_log", resource_group_name="rg-horey", start_time="2026-01-01T00:00:00Z",
                  end_time="2026-01-02T00:00:00Z")
    assert [event["operation"] for event in events] == ["Restart VM", "Update VM"]
    assert rest["calls"][0]["params"]["$filter"] == ("eventTimestamp ge '2026-01-01T00:00:00Z' and eventTimestamp le "
                                                     "'2026-01-02T00:00:00Z' and resourceGroupName eq 'rg-horey'")
    assert rest["calls"][1]["url"] == "https://management.azure.com/next-horey"


@pytest.mark.unit
def test_run_log_analytics_query(mcp_server: MCPServer, rest: dict[str, Any]) -> None:
    rest["answers"].append({"tables": [{"name": "PrimaryResult", "columns": [{"name": "Computer"}],
                                        "rows": [["vm-horey"], ["vm-horey-2"]]}]})
    tables = call(mcp_server, "run_log_analytics_query", workspace_id="workspace-horey", query="Heartbeat | take 2",
                  max_rows=1)
    assert rest["calls"][0]["url"] == "https://api.loganalytics.io/v1/workspaces/workspace-horey/query"
    assert rest["calls"][0]["json"] == {"query": "Heartbeat | take 2", "timespan": "PT1H"}
    assert tables == [{"name": "PrimaryResult", "columns": ["Computer"], "row_count": 2, "truncated": True,
                       "rows": [["vm-horey"]]}]


@pytest.mark.unit
def test_get_network_security_group(mcp_server: MCPServer, api: MagicMock) -> None:
    api.network_client.get_raw.return_value = {
        "name": "nsg-horey", "id": "nsg", "etag": "x",
        "security_rules": [{"name": "b", "priority": 200, "direction": "Inbound", "access": "Deny"},
                           {"name": "a", "priority": 100, "direction": "Inbound", "access": "Allow",
                            "destination_port_range": "22"}],
        "network_interfaces": [{"id": NIC_ID}]}
    nsg = call(mcp_server, "get_network_security_group", resource_group_name="rg-horey", name="nsg-horey")
    api.network_client.get_raw.assert_called_with("network_security_groups", "rg-horey", "nsg-horey")
    assert [rule["name"] for rule in nsg["security_rules"]] == ["a", "b"]
    assert nsg["network_interface_ids"] == [NIC_ID]
    assert "etag" not in nsg


@pytest.mark.unit
def test_get_load_balancer_backend_health(mcp_server: MCPServer, rest: dict[str, Any]) -> None:
    rest["answers"].append({"value": [{"name": {"value": "DipAvailability"}, "timeseries": [
        {"metadatavalues": [{"name": {"value": "backendipaddress"}, "value": "10.0.0.4"}],
         "data": [{"timeStamp": "t1", "average": 100.0, "minimum": 100.0},
                  {"timeStamp": "t2", "average": 0.0, "minimum": 0.0}]}]}]})
    health = call(mcp_server, "get_load_balancer_backend_health", load_balancer_id="lb-horey")
    assert rest["calls"][0]["params"]["$filter"] == "BackendIPAddress eq '*' and BackendPort eq '*'"
    assert health == [{"backend": {"backendipaddress": "10.0.0.4"}, "average": 50.0, "last": 0.0, "minimum": 0.0}]


@pytest.mark.unit
def test_get_flow_log_status(mcp_server: MCPServer, api: MagicMock) -> None:
    api.network_client.get_all_flow_logs.return_value = [
        {"name": "flow-horey", "enabled": True, "target_resource_id": "/NSG/ID", "storage_id": "storage-horey"}]
    assert call(mcp_server, "get_flow_log_status", target_resource_id="/nsg/id")["configured"] is True
    assert call(mcp_server, "get_flow_log_status", target_resource_id="/other")["configured"] is False
