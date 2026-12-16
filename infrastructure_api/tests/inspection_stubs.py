"""
Stubbed AWS for the read-only inspection tool tests: real boto3 clients with botocore Stubber (no network),
so requests and responses are validated against the AWS service models.
"""

import asyncio
import datetime
import json
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from horey.aws_api.aws_clients.read_only_client import ReadOnlyClient
from horey.infrastructure_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

ACCOUNT = "000000000000"
REGION = "us-east-1"
NOW = datetime.datetime(2026, 12, 16, 10, 0, 0, tzinfo=datetime.timezone.utc)


class StubbedAWS:
    """
    One stubbed boto3 client per service; responses are consumed in the order they were added.
    """

    def __init__(self) -> None:
        self.clients: dict[str, Any] = {}
        self.stubbers: dict[str, Stubber] = {}
        self.regions: list[tuple[str, str]] = []

    def client(self, service_name: str, region_mark: str = REGION) -> Any:
        """
        The stubbed client of a service.
        """

        self.regions.append((service_name, region_mark))
        if service_name not in self.clients:
            client = boto3.client(service_name, region_name=REGION, aws_access_key_id="testing",
                                  aws_secret_access_key="testing")
            stubber = Stubber(client)
            stubber.activate()
            self.clients[service_name] = client
            self.stubbers[service_name] = stubber
        return self.clients[service_name]

    def add(self, service_name: str, operation: str, response: dict[str, Any],
            expected_params: dict[str, Any] | None = None) -> None:
        """
        Expect a call, answer with response.
        """

        self.client(service_name)
        self.regions.pop()
        self.stubbers[service_name].add_response(operation, response, expected_params)

    def error(self, service_name: str, operation: str, code: str, message: str = "message-horey",
              http_status_code: int = 400) -> None:
        """
        Expect a call, answer with an AWS error.
        """

        self.client(service_name)
        self.regions.pop()
        self.stubbers[service_name].add_client_error(operation, service_error_code=code, service_message=message,
                                                     http_status_code=http_status_code)

    def verify(self) -> None:
        """
        All the expected calls were made.
        """

        for stubber in self.stubbers.values():
            stubber.assert_no_pending_responses()


@pytest.fixture(name="aws")
def fixture_aws(monkeypatch: pytest.MonkeyPatch) -> Any:
    """
    ReadOnlyClient sessions replaced by stubbed clients; all expected calls must be made.
    """

    stubbed = StubbedAWS()

    def get_session_client(self: ReadOnlyClient, region: Any = None) -> Any:
        return stubbed.client(self.service_name, region.region_mark if region is not None else REGION)

    monkeypatch.setattr(ReadOnlyClient, "get_session_client", get_session_client)
    yield stubbed
    stubbed.verify()


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path) -> MCPServer:
    """
    MCP server with the infrastructure_api tools and one us-east-1 configuration.
    """

    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    configuration = {"region": REGION, "data_directory_path": str(tmp_path / "data")}
    (configurations_dir_path / "infrastructure_api_configuration_dev_horey.json").write_text(json.dumps(configuration))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "infrastructure_api", configurations_dir_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Call a tool, return its structured result.
    """

    result = asyncio.run(mcp_server.call_tool(f"infrastructure_api_{tool_name}", arguments or {}))
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    assert result.structured_content is not None
    return result.structured_content


def call_error(mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any] | None = None) -> str:
    """
    Call a tool expected to fail, return the error text.
    """

    with pytest.raises(ToolError) as error_info:
        call(mcp_server, tool_name, arguments)
    return str(error_info.value)


def arn(service: str, resource: str) -> str:
    """
    Synthetic ARN in the test account and region.
    """

    return f"arn:aws:{service}:{REGION}:{ACCOUNT}:{resource}"
