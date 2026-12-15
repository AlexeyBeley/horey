"""
Testing horey.jenkins_api MCP tools. Offline: the Jenkins server is mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer

from horey.jenkins_api.jenkins_api import JenkinsAPI
from horey.jenkins_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring


@pytest.fixture(name="server")
def fixture_server(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    server = MagicMock()
    monkeypatch.setattr(JenkinsAPI, "server", server)
    return server


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, server: MagicMock) -> MCPServer:
    del server
    (tmp_path / "jenkins_api_configuration.json").write_text(json.dumps(
        {"host": "https://horey.com", "username": "user-horey", "token": "token-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "jenkins_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"jenkins_api_{tool_name}", arguments))
    assert not result.is_error  # type: ignore[union-attr]
    return result.structured_content  # type: ignore[union-attr]


@pytest.mark.unit
def test_get_build_parameters(mcp_server: MCPServer, server: MagicMock) -> None:
    server.get_build_info.return_value = {"actions": [
        {"_class": "hudson.model.CauseAction", "causes": []},
        {"_class": "hudson.model.ParametersAction", "parameters": [
            {"_class": "hudson.model.StringParameterValue", "name": "BRANCH", "value": "branch-horey"},
            {"_class": "hudson.model.PasswordParameterValue", "name": "TOKEN", "value": "token-horey"},
            {"_class": "hudson.model.BooleanParameterValue", "name": "DRY_RUN", "value": True}]}]}

    assert call(mcp_server, "get_build_parameters", job_name="folder-horey/job-horey", build_number=7) == {
        "job_name": "folder-horey/job-horey", "build_number": 7,
        "parameters": {"BRANCH": "branch-horey", "TOKEN": None, "DRY_RUN": True}}
    server.get_build_info.assert_called_once_with("folder-horey/job-horey", 7)


@pytest.mark.unit
def test_get_build_parameters_not_parameterized(mcp_server: MCPServer, server: MagicMock) -> None:
    server.get_build_info.return_value = {"actions": [{"_class": "hudson.model.CauseAction"}]}
    assert call(mcp_server, "get_build_parameters", job_name="job-horey", build_number=1)["parameters"] == {}
