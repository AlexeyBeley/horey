"""
Regression tests: get_environment reports subnet Name tag mismatches as warnings, get_load_balancer explains
why a load balancer was not found. AWS mocked.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from horey.aws_api.aws_clients.elbv2_client import ELBV2Client
from horey.aws_api.aws_services_entities.elbv2_load_balancer import LoadBalancer
from horey.aws_api.aws_services_entities.subnet import Subnet
from horey.aws_api.aws_services_entities.vpc import VPC
from horey.infrastructure_api.environment_api import EnvironmentAPI
from horey.infrastructure_api.environment_api_configuration_policy import EnvironmentAPIConfigurationPolicy
from horey.infrastructure_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring


def make_subnet(subnet_id: str, name: str, az_id: str) -> Subnet:
    subnet = Subnet({})
    subnet.id = subnet_id
    subnet.availability_zone_id = az_id
    subnet.tags = [{"Key": "Name", "Value": name}]
    return subnet


def make_load_balancer(name: str, state: str = "active") -> LoadBalancer:
    load_balancer = LoadBalancer({})
    load_balancer.name = name
    load_balancer.arn = f"arn:aws:elasticloadbalancing:us-east-1:000000000000:loadbalancer/app/{name}/0"
    load_balancer.state = {"Code": state, "Reason": "reason-horey"} if state != "active" else {"Code": state}
    return load_balancer


# Tagged with a different naming scheme than the configuration's default subnet_name_template generates.
SUBNETS = [make_subnet("subnet-public-horey-1", "subnet-env-horey-public_use1-az1", "use1-az1"),
           make_subnet("subnet-private-horey-1", "subnet-env-horey-private_use1-az1", "use1-az1"),
           make_subnet("subnet-public-horey-2", "subnet-env-horey-public_use1-az2", "use1-az2"),
           make_subnet("subnet-private-horey-2", "subnet-env-horey-private_use1-az2", "use1-az2")]

LOAD_BALANCERS = [make_load_balancer("alb-horey-mcp-internal"), make_load_balancer("alb-horey-web"),
                  make_load_balancer("alb-horey-failed", state="failed")]


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    vpc = VPC({})
    vpc.id = "vpc-horey"
    vpc.tags = [{"Key": "Name", "Value": "vpc-horey"}]
    monkeypatch.setattr(EnvironmentAPI, "vpc", property(lambda _self: vpc))
    monkeypatch.setattr(EnvironmentAPI, "subnets", property(lambda _self: SUBNETS))

    def get_region_load_balancers(_self: Any, _region: Any, names: Any = None, full_information: bool = True,
                                  get_tags: bool = True, filters_req: Any = None) -> list[LoadBalancer]:
        del names, full_information, get_tags
        requested = (filters_req or {}).get("Names")
        return [load_balancer for load_balancer in LOAD_BALANCERS
                if requested is None or load_balancer.name in requested]

    monkeypatch.setattr(ELBV2Client, "get_region_load_balancers", get_region_load_balancers)

    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    configuration = {"region": "us-east-1", "vpc_name": "vpc-horey", "project_name_abbr": "horey",
                     "environment_name": "development", "availability_zones_count": 2,
                     "data_directory_path": str(tmp_path / "data")}
    (configurations_dir_path / "infrastructure_api_configuration.json").write_text(json.dumps(configuration))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "infrastructure_api", configurations_dir_path))
    return mcp_server


def call_tool(mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any]) -> CallToolResult:
    result = asyncio.run(mcp_server.call_tool(f"infrastructure_api_{tool_name}", arguments))
    assert isinstance(result, CallToolResult)
    return result


def tool_error(mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any]) -> str:
    with pytest.raises(ToolError) as error_info:
        call_tool(mcp_server, tool_name, arguments)
    return str(error_info.value)


@pytest.mark.unit
def test_get_environment_subnet_name_mismatch_is_a_warning(mcp_server: MCPServer) -> None:
    result = call_tool(mcp_server, "get_environment", {})
    assert not result.is_error
    environment = result.structured_content
    assert environment["vpc_id"] == "vpc-horey"
    assert environment["public_subnets"] == ["subnet-public-horey-1", "subnet-public-horey-2"]
    assert environment["private_subnets"] == ["subnet-private-horey-1", "subnet-private-horey-2"]
    assert len(environment["warnings"]) == 4
    # The actual tag and the name generated from the configuration are labeled correctly.
    assert ("Subnet subnet-public-horey-1 tag Name is 'subnet-env-horey-public_use1-az1', expected from the "
            "configuration subnet_name_template: 'subnet_horey_development_public_use1-az1'") in environment["warnings"][0]


@pytest.mark.unit
def test_subnet_name_mismatch_still_raises_for_provisioning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(EnvironmentAPI, "subnets", property(lambda _self: SUBNETS))
    configuration = EnvironmentAPIConfigurationPolicy()
    configuration.region = "us-east-1"
    configuration.project_name_abbr = "horey"
    configuration.environment_name = "development"
    environment_api = EnvironmentAPI.__new__(EnvironmentAPI)
    environment_api.configuration = configuration
    environment_api._private_subnets = environment_api._public_subnets = None  # pylint: disable= protected-access
    with pytest.raises(ValueError, match="tag Name is 'subnet-env-horey-public_use1-az1'"):
        _ = environment_api.public_subnets


@pytest.mark.unit
def test_get_environment_matching_template_has_no_warnings(tmp_path: Path, mcp_server: MCPServer) -> None:
    del mcp_server
    configurations_dir_path = tmp_path / "configurations"
    configuration_file_path = configurations_dir_path / "infrastructure_api_configuration.json"
    configuration = json.loads(configuration_file_path.read_text())
    configuration["subnet_name_template"] = "subnet-env-horey-{type}_{id}"
    configuration_file_path.write_text(json.dumps(configuration))
    fresh_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(fresh_server, "infrastructure_api", configurations_dir_path))
    result = call_tool(fresh_server, "get_environment", {})
    assert not result.is_error
    assert result.structured_content["warnings"] == []


@pytest.mark.unit
def test_get_load_balancer_not_found_suggests_names(mcp_server: MCPServer) -> None:
    text = tool_error(mcp_server, "get_load_balancer", {"name": "mcp"})
    assert "LoadBalancerNotFound: no load balancer named 'mcp' in us-east-1 (3 load balancers in the region)" in text
    assert "Closest names: alb-horey-mcp-internal" in text
    assert "Could not update" not in text


@pytest.mark.unit
def test_get_load_balancer_not_found_without_similar_names(mcp_server: MCPServer) -> None:
    text = tool_error(mcp_server, "get_load_balancer", {"name": "zzzzzzzz"})
    assert "LoadBalancerNotFound" in text
    assert "No similar names" in text


@pytest.mark.unit
def test_get_load_balancer_inactive_state(mcp_server: MCPServer) -> None:
    text = tool_error(mcp_server, "get_load_balancer", {"name": "alb-horey-failed"})
    assert "LoadBalancerNotActive: load balancer 'alb-horey-failed' in us-east-1 is in state 'failed'" in text
    assert "reason-horey" in text


@pytest.mark.unit
def test_get_load_balancer_access_denied_is_surfaced(mcp_server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("An error occurred (AccessDenied) when calling the DescribeLoadBalancers operation: "
                           "User: horey is not authorized")

    monkeypatch.setattr(ELBV2Client, "get_region_load_balancers", denied)
    text = tool_error(mcp_server, "get_load_balancer", {"name": "alb-horey-web"})
    assert "AccessDenied" in text
    assert "LoadBalancerNotFound" not in text
