"""
Testing the GitHub Actions logs: GithubAPI and the MCP tools. Offline: requests.get is mocked.

"""

import asyncio
import io
import json
import stat
from pathlib import Path
from typing import Any

import pytest
import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.github_api.github_api import GithubAPI
from horey.github_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

REPO_URL = "https://api.github.com/repos/org-horey/repo-horey/actions"
RUN_URL = f"{REPO_URL}/runs/42"
TIME = "2026-01-01T00:00:00.0000000Z"

BUILD_LOG = "﻿" + "".join(f"{TIME} {line}\n" for line in [
    "##[group]Run make", "##[endgroup]", "\x1b[31mcompiling horey ✓\x1b[0m", "missing horey.h",
    "##[error]Process completed with exit code 2.", "Cleaning up"])
TEST_LOG = f"{TIME} testing horey\r\n{TIME} {'x' * 5000}\n"

JOBS = [
    {"id": 7, "name": "build", "status": "completed", "conclusion": "failure", "html_url": "https://horey.com/7",
     "steps": [{"name": "Checkout", "number": 1, "status": "completed", "conclusion": "success"},
               {"name": "Make", "number": 2, "status": "completed", "conclusion": "failure"},
               {"name": "Deploy", "number": 3, "status": "completed", "conclusion": "skipped"}]},
    {"id": 8, "name": "test", "status": "completed", "conclusion": "cancelled", "steps": []},
    {"id": 9, "name": "deploy", "status": "completed", "conclusion": "skipped", "steps": []},
    {"id": 10, "name": "expired", "status": "completed", "conclusion": "timed_out", "steps": []},
    {"id": 11, "name": "lint", "status": "in_progress", "conclusion": None, "steps": []},
]
BODIES: dict[str, bytes] = {
    f"{REPO_URL}/jobs/7/logs": BUILD_LOG.encode("utf-8"),
    f"{REPO_URL}/jobs/8/logs": TEST_LOG.encode("utf-8"),
    f"{RUN_URL}/logs": b"PK latest",
    f"{RUN_URL}/attempts/1/logs": b"PK first",
}


@pytest.fixture(name="urls")
def fixture_urls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []

    def get(url: str, params: Any = None, **_: Any) -> requests.Response:
        urls.append(url)
        response = requests.Response()
        response.url = url
        response.status_code = 200
        if url in (f"{RUN_URL}/jobs", f"{RUN_URL}/attempts/1/jobs"):
            # Two jobs in a page.
            start = (params["page"] - 1) * 2
            body = json.dumps({"total_count": len(JOBS), "jobs": JOBS[start:start + 2]}).encode("utf-8")
        elif url in BODIES:
            body = BODIES[url]
            response.headers["Content-Type"] = "text/plain"
        else:
            response.status_code = 500 if url.endswith("/jobs/500/logs") else 404
            body = b"{}"
        response.raw = io.BytesIO(body)
        return response

    monkeypatch.setattr(requests, "get", get)
    return urls


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, urls: list[str]) -> MCPServer:
    del urls
    (tmp_path / "github_api_configuration.json").write_text(json.dumps({"owner": "org-horey", "pat": "pat-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "github_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"github_api_{tool_name}", {"repo_name": "repo-horey", **arguments}))
    content: Any = result.structured_content  # type: ignore[union-attr]
    return content["result"] if set(content) == {"result"} else content


@pytest.mark.unit
def test_split_log_lines() -> None:
    assert GithubAPI.split_log_lines(f"{TIME} \x1b[1;31mred\x1b[0m\r\n{TIME} \nplain\n") == ["red", "", "plain"]
    assert GithubAPI.split_log_lines("") == []


@pytest.mark.unit
def test_analyze_workflow_run_failures(mcp_server: MCPServer, urls: list[str]) -> None:
    ret = call(mcp_server, "analyze_workflow_run_failures", run_id=42, context_lines=1)
    assert [job["job_name"] for job in ret] == ["build", "test", "expired"]
    build, test, expired = ret
    assert build["failed_steps"] == [{"number": 2, "name": "Make", "conclusion": "failure"}]
    assert build["errors"] == [{"line_number": 5, "line": "##[error]Process completed with exit code 2.",
                                "before": ["missing horey.h"], "after": ["Cleaning up"]}]
    assert build["errors_count"] == 1
    assert build["tail"] == []
    assert test["errors"] == []
    assert test["tail"][0] == "testing horey"
    assert test["tail"][1].endswith("[cut, 5000 characters]")
    assert expired["log_available"] is False
    assert f"{REPO_URL}/jobs/11/logs" not in urls


@pytest.mark.unit
def test_search_workflow_run_logs(mcp_server: MCPServer) -> None:
    ret = call(mcp_server, "search_workflow_run_logs", run_id=42, pattern="HOREY", limit=2)
    assert ret["total_matches"] == 3
    assert [(match["job_name"], match["line_number"], match["line"]) for match in ret["matches"]] == [
        ("build", 3, "compiling horey ✓"), ("build", 4, "missing horey.h")]
    assert [job["name"] for job in ret["jobs_without_log"]] == ["deploy", "expired", "lint"]

    ret = call(mcp_server, "search_workflow_run_logs", run_id=42, pattern="horey", job_name="test", run_attempt=1)
    assert [match["job_id"] for match in ret["matches"]] == [8]
    with pytest.raises(ToolError, match="No job named 'missing'.*'build'"):
        call(mcp_server, "search_workflow_run_logs", run_id=42, pattern="horey", job_name="missing")


@pytest.mark.unit
def test_get_job_log(mcp_server: MCPServer) -> None:
    assert call(mcp_server, "get_job_log", job_id=7, max_lines=1) == {
        "total_lines": 6, "start_line": 6, "lines": ["Cleaning up"]}
    assert call(mcp_server, "get_job_log", job_id=7, start_line=3, max_lines=2) == {
        "total_lines": 6, "start_line": 3, "lines": ["compiling horey ✓", "missing horey.h"]}
    with pytest.raises(ToolError, match="must be positive"):
        call(mcp_server, "get_job_log", job_id=7, start_line=0)
    with pytest.raises(ToolError, match="404"):
        call(mcp_server, "get_job_log", job_id=10)


@pytest.mark.unit
def test_get_jobs_logs_raises_other_errors(mcp_server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(JOBS[0], "id", 500)
    with pytest.raises(ToolError, match="500"):
        call(mcp_server, "search_workflow_run_logs", run_id=42, pattern="horey")


@pytest.mark.unit
def test_download_job_log(mcp_server: MCPServer, tmp_path: Path) -> None:
    file_path = tmp_path / "logs" / "build.log"
    contents = BODIES[f"{REPO_URL}/jobs/7/logs"]
    ret = call(mcp_server, "download_job_log", job_id=7, file_path=str(file_path))
    assert ret == {"file_path": str(file_path), "size_bytes": len(contents)}
    assert file_path.read_bytes() == contents
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o600

    with pytest.raises(ToolError, match="pass overwrite=True"):
        call(mcp_server, "download_job_log", job_id=8, file_path=str(file_path))
    with pytest.raises(ToolError, match="404"):
        call(mcp_server, "download_job_log", job_id=10, file_path=str(file_path), overwrite=True)
    assert file_path.read_bytes() == contents
    with pytest.raises(ToolError, match="Absolute file path expected"):
        call(mcp_server, "download_job_log", job_id=7, file_path="build.log")
    assert list(file_path.parent.iterdir()) == [file_path]


@pytest.mark.unit
def test_download_workflow_run_logs(mcp_server: MCPServer, tmp_path: Path) -> None:
    file_path = tmp_path / "run.zip"
    call(mcp_server, "download_workflow_run_logs", run_id=42, file_path=str(file_path))
    assert file_path.read_bytes() == b"PK latest"
    call(mcp_server, "download_workflow_run_logs", run_id=42, file_path=str(file_path), run_attempt=1, overwrite=True)
    assert file_path.read_bytes() == b"PK first"
