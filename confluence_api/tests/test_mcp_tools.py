"""
Testing horey.confluence_api MCP tools. Offline: the Confluence API is mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.confluence_api.confluence_api import ConfluenceAPI
from horey.confluence_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

SITE_URL = "https://org-horey.atlassian.net"
PAGE_URL = f"{SITE_URL}/wiki/spaces/SPACEHOREY/pages/123/Page+Horey"


def _response(json_data=None, content=b""):
    response = MagicMock()
    response.json.return_value = json_data
    response.iter_content.return_value = [content]
    response.__enter__.return_value = response
    return response


@pytest.fixture(name="session")
def fixture_session(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    session = MagicMock()
    monkeypatch.setattr("horey.confluence_api.confluence_api.requests.Session", lambda: session)
    monkeypatch.setattr(ConfluenceAPI, "cloud_id", "cloud-id-horey")
    return session


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, session: MagicMock) -> MCPServer:
    del session
    (tmp_path / "confluence_api_configuration.json").write_text(json.dumps(
        {"url": SITE_URL, "user": "user-horey@horey.com", "token": "token-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "confluence_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"confluence_api_{tool_name}", arguments))
    assert not result.is_error  # type: ignore[union-attr]
    return result.structured_content  # type: ignore[union-attr]


@pytest.mark.unit
def test_parse_page_id() -> None:
    assert ConfluenceAPI.parse_page_id("123") == "123"
    assert ConfluenceAPI.parse_page_id(PAGE_URL) == "123"
    assert ConfluenceAPI.parse_page_id(f"{SITE_URL}/wiki/pages/viewpage.action?pageId=456") == "456"
    with pytest.raises(ValueError):
        ConfluenceAPI.parse_page_id("page-horey")


@pytest.mark.unit
def test_read_page(mcp_server: MCPServer, session: MagicMock) -> None:
    session.get.return_value = _response({
        "id": "123", "title": "Page Horey", "status": "current", "spaceId": "9", "parentId": "1",
        "version": {"number": 4}, "body": {"storage": {"value": "<p>horey</p>"}},
        "_links": {"webui": "/spaces/SPACEHOREY/pages/123/Page+Horey"}})

    page = call(mcp_server, "read_page", page=PAGE_URL, max_body_chars=5)
    assert page["id"] == "123"
    assert page["version"] == 4
    assert page["url"] == PAGE_URL
    assert page["body"] == "<p>ho"
    assert page["body_length"] == 12
    assert page["body_truncated"] is True
    args, kwargs = session.get.call_args
    assert args[0] == "https://api.atlassian.com/ex/confluence/cloud-id-horey/wiki/api/v2/pages/123"
    assert kwargs["params"] == {"body-format": "storage"}


@pytest.mark.unit
def test_list_page_attachments(mcp_server: MCPServer, session: MagicMock) -> None:
    session.get.return_value = _response({"results": [
        {"id": "att1", "title": "file-horey.pdf", "mediaType": "application/pdf", "fileSize": 10,
         "version": {"number": 2}, "createdAt": "2026-01-01T00:00:00Z"}], "_links": {}})

    result = call(mcp_server, "list_page_attachments", page="123")["result"]
    assert result == [{"id": "att1", "title": "file-horey.pdf", "media_type": "application/pdf", "file_size": 10,
                       "version": 2, "created_at": "2026-01-01T00:00:00Z", "comment": None}]


@pytest.mark.unit
def test_download_attachment(mcp_server: MCPServer, session: MagicMock, tmp_path: Path) -> None:
    session.get.side_effect = [
        _response({"results": [{"id": "att1", "title": "file-horey.pdf"}], "_links": {}}),
        _response(content=b"data-horey"),
    ]
    dir_path = tmp_path / "downloads"

    result = call(mcp_server, "download_attachment", page="123", attachment_title="file-horey.pdf",
                  dir_path=str(dir_path))
    file_path = dir_path / "file-horey.pdf"
    assert result == {"file_path": str(file_path), "size_bytes": 10}
    assert file_path.read_bytes() == b"data-horey"
    assert file_path.stat().st_mode & 0o777 == 0o600
    assert session.get.call_args_list[1].args[0].endswith("/wiki/rest/api/content/123/child/attachment/att1/download")


@pytest.mark.unit
def test_download_attachment_relative_path(mcp_server: MCPServer) -> None:
    with pytest.raises(ToolError, match="Absolute directory path expected"):
        asyncio.run(mcp_server.call_tool("confluence_api_download_attachment", {
            "page": "123", "attachment_title": "file-horey.pdf", "dir_path": "downloads"}))
