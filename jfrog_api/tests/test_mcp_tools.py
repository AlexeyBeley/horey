"""
Testing horey.jfrog_api MCP tools. Offline: the Artifactory server is mocked.

"""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer

from horey.jfrog_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

from jfrog_api_test_helpers import FakeRegistry, armor, build_key, layer, response

# pylint: disable= missing-function-docstring

URL = "https://artifactory.horey.com"


@pytest.fixture(name="registry")
def fixture_registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    registry = FakeRegistry()
    session = MagicMock()
    session.headers = {}
    session.get.side_effect = registry.get
    monkeypatch.setattr("horey.jfrog_api.jfrog_api.requests.Session", lambda: session)
    registry.session = session
    return registry


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, registry: FakeRegistry) -> MCPServer:
    del registry
    (tmp_path / "jfrog_api_configuration.json").write_text(json.dumps({"url": URL, "token": "token-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "jfrog_api", tmp_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"jfrog_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    return result.structured_content  # type: ignore[union-attr]


@pytest.mark.unit
def test_tools_registered(mcp_server: MCPServer) -> None:
    names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    assert {"jfrog_api_list_configurations", "jfrog_api_list_docker_tags", "jfrog_api_get_docker_manifest",
            "jfrog_api_get_file_info", "jfrog_api_search_aql", "jfrog_api_get_docker_blob",
            "jfrog_api_list_blob_tar_entries", "jfrog_api_read_blob_tar_file",
            "jfrog_api_get_item_properties"} <= names


@pytest.mark.unit
def test_ping(mcp_server: MCPServer, registry: FakeRegistry) -> None:
    registry.add("/api/system/ping", response(text="OK\n"))
    registry.add("/api/system/version", response({"version": "7.100.0"}))
    registry.add("/api/docker/repo-horey/v2/", response(headers={"Docker-Distribution-Api-Version": "registry/2.0"}))
    assert call(mcp_server, "ping", repo_key="repo-horey") == {
        "url": URL, "ping": "OK", "version": "7.100.0",
        "docker_v2_url_template": "{url}/artifactory/api/docker/{repo_key}/v2",
        "docker_v2_url": f"{URL}/artifactory/api/docker/repo-horey/v2/", "docker_v2_ok": True,
        "docker_v2_api_version": "registry/2.0"}


@pytest.mark.unit
def test_list_and_find_newer_docker_tags(mcp_server: MCPServer, registry: FakeRegistry) -> None:
    registry.add("/image-horey/tags/list", response({"tags": [
        "3.12.12-jammy-horey", "3.12.13-jammy-horey", "3.12.10-jammy-horey", "latest"]}))
    listed = call(mcp_server, "list_docker_tags", repo_key="repo-horey", image="image-horey", regex="jammy")
    assert listed["tags"] == ["3.12.10-jammy-horey", "3.12.12-jammy-horey", "3.12.13-jammy-horey"]
    assert listed["total_tags"] == 4
    newer = call(mcp_server, "find_newer_docker_tags", repo_key="repo-horey", image="image-horey",
                 tag="3.12.12-jammy-horey")
    assert newer["tag_exists"] is True
    assert newer["newer_tags"] == ["3.12.13-jammy-horey"]


@pytest.mark.unit
def test_get_file_info(mcp_server: MCPServer, registry: FakeRegistry) -> None:
    def get(url, params=None, **kwargs):
        if params == "stats":
            return response({"downloadCount": 2, "lastDownloaded": 1767225600000, "lastDownloadedBy": "user-horey"})
        return FakeRegistry.get(registry, url, params=params, **kwargs)

    registry.session.get.side_effect = get
    registry.add("/api/storage/repo-horey/image-horey/tag-horey/manifest.json", response(
        {"repo": "repo-horey", "path": "/image-horey/tag-horey/manifest.json", "created": "2026-01-01T00:00:00Z",
         "lastModified": "2026-02-01T00:00:00Z", "size": "1000", "extra": "dropped"}))
    info = call(mcp_server, "get_file_info", repo_key="repo-horey", path="/image-horey/tag-horey/manifest.json")
    assert info["lastModified"] == "2026-02-01T00:00:00Z"
    assert info["stats"]["last_downloaded"] == "2026-01-01T00:00:00+00:00"
    assert "extra" not in info


@pytest.mark.unit
def test_get_docker_blob_json(mcp_server: MCPServer, registry: FakeRegistry) -> None:
    registry.add("/image-horey/blobs/sha256:config", response({"created": "2026-01-01", "history": []}))
    blob = call(mcp_server, "get_docker_blob", repo_key="repo-horey", image="image-horey", digest="sha256:config")
    assert blob["json"] == {"created": "2026-01-01", "history": []}


@pytest.mark.unit
def test_read_blob_tar_file_parses_keys(mcp_server: MCPServer, registry: FakeRegistry) -> None:
    key, key_id, _ = build_key(365, 365)
    registry.add("/image-horey/blobs/sha256:layer", response(content=layer({
        "/etc/apt/sources.list.d/horey.list": b"deb [signed-by=/usr/share/keyrings/horey.gpg] https://horey.com /\n",
        "/usr/share/keyrings/horey.gpg": key,
        "/usr/share/keyrings/horey.asc": armor(key).encode()})))
    files = call(mcp_server, "read_blob_tar_file", repo_key="repo-horey", image="image-horey",
                 digest="sha256:layer", file_path="/etc/apt/sources.list.d/*,/usr/share/keyrings/*")["result"]
    by_path = {file_src["path"]: file_src for file_src in files}
    assert by_path["/etc/apt/sources.list.d/horey.list"]["text"].startswith("deb [signed-by=")
    assert by_path["/usr/share/keyrings/horey.gpg"]["binary"] is True
    assert "content_base64" not in by_path["/usr/share/keyrings/horey.gpg"]
    for path in ("/usr/share/keyrings/horey.gpg", "/usr/share/keyrings/horey.asc"):
        assert by_path[path]["pgp_keys"][0]["key_id"] == key_id
        assert by_path[path]["pgp_keys"][0]["expired"] is True


@pytest.mark.unit
def test_inspect_pgp_key(mcp_server: MCPServer) -> None:
    key, key_id, subkey_id = build_key(365, 365)
    keys = call(mcp_server, "inspect_pgp_key", key=armor(key))["result"]
    assert keys[0]["key_id"] == key_id
    assert keys[0]["subkeys"][0]["key_id"] == subkey_id


@pytest.mark.unit
def test_search_aql_truncates(mcp_server: MCPServer, registry: FakeRegistry) -> None:
    registry.session.post.return_value = response({"results": [{"name": "a"}, {"name": "b"}], "range": {"total": 2}})
    result = call(mcp_server, "search_aql", query='items.find({"repo":"repo-horey"})', max_results=1)
    assert result == {"range": {"total": 2}, "truncated": True, "results": [{"name": "a"}]}
