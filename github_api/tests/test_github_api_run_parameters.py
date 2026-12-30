"""
Testing GithubAPI workflow run step input parameters and its MCP tool. Offline: the GitHub REST calls are mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.github_api.github_api import GithubAPI, GithubAPIConfigurationPolicy
from horey.github_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

RUN_PATH = "repos/org-horey/repo-horey/actions/runs/42"
JOB_URL = "https://api.github.com/repos/org-horey/repo-horey/actions/jobs/7"


def step_log(with_lines: list[str]) -> str:
    lines = ["2026-01-01T00:00:00.0000000Z ##[group]Run actions/checkout@v4",
             "2026-01-01T00:00:00.0000001Z with:"]
    lines += [f"2026-01-01T00:00:00.0000002Z   {line}" for line in with_lines]
    lines += ["2026-01-01T00:00:00.0000003Z env:", "2026-01-01T00:00:00.0000004Z   CI: true",
              "2026-01-01T00:00:00.0000005Z ##[endgroup]", "2026-01-01T00:00:00.0000006Z done"]
    return "\n".join(lines)


RESPONSES: dict[str, Any] = {
    RUN_PATH: {"id": 42, "jobs_url": f"https://api.github.com/{RUN_PATH}/jobs", "status": "completed"},
    f"https://api.github.com/{RUN_PATH}/jobs": {"jobs": [
        {"id": 7, "name": "build", "url": JOB_URL, "steps": [
            {"name": "Checkout", "number": 1, "conclusion": "success"},
            {"name": "Deploy", "number": 2, "conclusion": "skipped"},
            {"name": "Run script", "number": 3, "conclusion": "success"}]},
        {"id": 8, "name": "test", "url": JOB_URL.replace("/7", "/8"), "steps": [
            {"name": "Checkout", "number": 1, "conclusion": "success"}]}]},
    f"{JOB_URL}/steps/1/logs": step_log(["repository: org-horey/repo-horey", "ref: branch-horey"]),
    f"{JOB_URL}/steps/3/logs": "2026-01-01T00:00:00.0000000Z ##[group]Run make\n"
                               "2026-01-01T00:00:00.0000001Z ##[endgroup]",
    f"{JOB_URL.replace('/7', '/8')}/steps/1/logs": step_log(["fetch-depth: 0"]),
}


@pytest.fixture(name="github_api")
def fixture_github_api(monkeypatch: pytest.MonkeyPatch) -> tuple[GithubAPI, list[str]]:
    configuration = GithubAPIConfigurationPolicy()
    configuration.owner = "org-horey"
    configuration.pat = "pat-horey"
    api = GithubAPI(configuration)
    requests: list[str] = []

    def get(_self: GithubAPI, request_path: str, params: Any = None) -> Any:
        del params
        requests.append(request_path)
        return RESPONSES[request_path]

    monkeypatch.setattr(GithubAPI, "get", get)
    return api, requests


@pytest.mark.unit
def test_get_workflow_run(github_api: tuple[GithubAPI, list[str]]) -> None:
    api, _ = github_api
    assert api.get_workflow_run("repo-horey", 42).id == 42


@pytest.mark.unit
def test_get_workflow_run_step_input_parameters_all(github_api: tuple[GithubAPI, list[str]]) -> None:
    api, requests = github_api
    assert api.get_workflow_run_step_input_parameters("repo-horey", 42) == [
        {"job_name": "build", "job_id": 7, "step_name": "Checkout", "step_number": 1,
         "parameters": {"repository": "org-horey/repo-horey", "ref": "branch-horey"}},
        {"job_name": "test", "job_id": 8, "step_name": "Checkout", "step_number": 1,
         "parameters": {"fetch-depth": "0"}}]
    assert f"{JOB_URL}/steps/2/logs" not in requests


@pytest.mark.unit
def test_get_workflow_run_step_input_parameters_filtered(github_api: tuple[GithubAPI, list[str]]) -> None:
    api, requests = github_api
    assert api.get_workflow_run_step_input_parameters("repo-horey", 42, job_name="test", step_name="Checkout") == [
        {"job_name": "test", "job_id": 8, "step_name": "Checkout", "step_number": 1,
         "parameters": {"fetch-depth": "0"}}]
    assert [request for request in requests if request.endswith("/logs")] == [
        f"{JOB_URL.replace('/7', '/8')}/steps/1/logs"]


@pytest.mark.unit
def test_extract_job_step_input_parameters_by_name(github_api: tuple[GithubAPI, list[str]]) -> None:
    api, _ = github_api
    job = api.get_workflow_run_jobs(api.get_workflow_run("repo-horey", 42))[0]
    assert api.extract_job_step_input_parameters(job, "Checkout") == {"repository": "org-horey/repo-horey",
                                                                      "ref": "branch-horey"}
    with pytest.raises(ValueError, match="step with name Missing"):
        api.extract_job_step_input_parameters(job, "Missing")


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, github_api: tuple[GithubAPI, list[str]]) -> MCPServer:
    del github_api
    for name, owner in [("dev", "org-horey"), ("prod", "org-prod-horey")]:
        (tmp_path / f"github_api_configuration_{name}.json").write_text(json.dumps({"owner": owner, "pat": "pat-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "github_api", tmp_path))
    return mcp_server


@pytest.mark.unit
def test_mcp_get_workflow_run_parameters(mcp_server: MCPServer, github_api: tuple[GithubAPI, list[str]]) -> None:
    _, requests = github_api
    result = asyncio.run(mcp_server.call_tool("github_api_get_workflow_run_parameters", {
        "repo_name": "repo-horey", "run_id": 42, "job_name": "build", "step_name": "Checkout",
        "configuration_name": "github_api_configuration_dev.json"}))
    assert result.structured_content["result"] == [  # type: ignore[union-attr]
        {"job_name": "build", "job_id": 7, "step_name": "Checkout", "step_number": 1,
         "parameters": {"repository": "org-horey/repo-horey", "ref": "branch-horey"}}]
    assert requests[-1] == f"{JOB_URL}/steps/1/logs"


@pytest.mark.unit
def test_mcp_get_workflow_run_parameters_configuration_required(mcp_server: MCPServer) -> None:
    with pytest.raises(ToolError, match="There are 2 github_api configurations"):
        asyncio.run(mcp_server.call_tool("github_api_get_workflow_run_parameters",
                                         {"repo_name": "repo-horey", "run_id": 42}))
