"""
Testing horey MCP server
"""

import asyncio
import base64
import datetime
import hashlib
import json
import secrets
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from horey.configuration_policy.configuration_policy import ConfigurationPolicy
from horey.mcp.google_oauth_provider import GoogleOAuthIdentityError, GoogleOAuthProvider
from horey.mcp.mcp_plugins_installer import MCPPluginsInstaller
from horey.mcp.mcp_server import HoreyMCPServer
from horey.mcp.mcp_server_configuration_policy import MCPServerConfigurationPolicy
from horey.mcp.mcp_tools_loader import MCPToolsLoader
from horey.mcp.mcp_tools import strip_configuration_prefix
from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.open_bao_api.open_bao_api import OpenBaoAPI

if TYPE_CHECKING:
    from starlette.testclient import TestClient

# pylint: disable= missing-function-docstring

FAKE_MCP_TOOLS = '''
def register_mcp_tools(registry) -> None:
    @registry.tool(read_only=True)
    def get_status(name: str) -> dict:
        """Get the status."""
        return {"name": name, "configuration": registry.get_configuration_file_path()}
'''


@pytest.fixture(name="fake_package")
def fixture_fake_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """
    horey.horey_fake_api exposing a single tool, with its configuration file.
    """

    package_dir_path = tmp_path / "horey" / "horey_fake_api"
    package_dir_path.mkdir(parents=True)
    (package_dir_path / "__init__.py").write_text("")
    (package_dir_path / "mcp_tools.py").write_text(FAKE_MCP_TOOLS)

    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    (configurations_dir_path / "horey_fake_api_configuration.json").write_text("{}")

    monkeypatch.syspath_prepend(str(tmp_path))
    return configurations_dir_path


def make_server(configurations_dir_path: Path, packages: list[str] | str | None = None) -> HoreyMCPServer:
    configuration = MCPServerConfigurationPolicy()
    configuration.configurations_dir_path = str(configurations_dir_path)
    configuration.packages = packages
    return HoreyMCPServer(configuration)


@pytest.mark.unit
def test_discover_packages(fake_package: Path) -> None:
    assert fake_package
    packages = MCPToolsLoader.discover_packages()
    assert "horey_fake_api" in packages
    assert "mcp" in packages


@pytest.mark.unit
def test_load_tools(fake_package: Path) -> None:
    server = make_server(fake_package)
    loaded = server.load_tools()
    assert loaded["horey_fake_api"] == ["horey_fake_api_get_status"]
    assert loaded["mcp"] == ["mcp_list_packages", "mcp_download_config_from_aws_secrets"]

    tool_names = [tool.name for tool in asyncio.run(server.mcp_server.list_tools())]
    assert "horey_fake_api_get_status" in tool_names


@pytest.mark.unit
def test_call_tool(fake_package: Path) -> None:
    server = make_server(fake_package, packages="horey_fake_api")
    server.load_tools()
    result = asyncio.run(server.mcp_server.call_tool("horey_fake_api_get_status", {"name": "repo-horey"}))
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    content = result.content[0]
    assert isinstance(content, TextContent)
    status = json.loads(content.text)
    assert status["name"] == "repo-horey"
    assert status["configuration"].endswith("horey_fake_api_configuration.json")


@pytest.mark.unit
def test_missing_requested_package_is_skipped(fake_package: Path) -> None:
    server = make_server(fake_package, packages=["horey_missing_api", "horey_fake_api"])
    loaded = server.load_tools()
    assert list(loaded) == ["horey_fake_api"]
    assert "horey_missing_api" in server.loader.failed_packages


FAILING_MCP_TOOLS = '''
def register_mcp_tools(registry):
    @registry.tool()
    def fail() -> str:
        """Always fails."""
        raise ValueError("repo-horey is broken")
'''


@pytest.mark.unit
def test_tool_error_text_reaches_client(fake_package: Path) -> None:
    package_dir_path = fake_package.parent / "horey" / "horey_failing_api"
    package_dir_path.mkdir()
    (package_dir_path / "__init__.py").write_text("")
    (package_dir_path / "mcp_tools.py").write_text(FAILING_MCP_TOOLS)

    server = make_server(fake_package, packages="horey_failing_api")
    server.load_tools()
    with pytest.raises(ToolError, match="ValueError: repo-horey is broken"):
        asyncio.run(server.mcp_server.call_tool("horey_failing_api_fail", {}))


class HoreyConfigurationPolicy(ConfigurationPolicy):
    """
    Configuration with a single attribute.
    """

    def __init__(self) -> None:
        super().__init__()
        self._name: str | None = None

    @property
    def name(self) -> str | None:
        return self._name

    @name.setter
    def name(self, value: str) -> None:
        self._name = value


@pytest.mark.unit
def test_get_configuration(tmp_path: Path) -> None:
    (tmp_path / "horey_fake_api_configuration.json").write_text('{"name": "repo-horey"}')
    registry = MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path)
    assert registry.get_configuration(HoreyConfigurationPolicy).name == "repo-horey"


@pytest.mark.unit
def test_get_configuration_missing(tmp_path: Path) -> None:
    registry = MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path)
    with pytest.raises(FileNotFoundError, match="horey_fake_api_configuration"):
        registry.get_configuration(HoreyConfigurationPolicy)


MULTI_CONFIGURATION_MCP_TOOLS = '''
from horey.configuration_policy.configuration_policy import ConfigurationPolicy


class HoreyConfigurationPolicy(ConfigurationPolicy):
    def __init__(self):
        super().__init__()
        self._name = None

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, value):
        self._name = value


def register_mcp_tools(registry) -> None:
    @registry.cached_per_configuration
    def api(configuration_name):
        return registry.get_configuration(HoreyConfigurationPolicy, configuration_name)

    @registry.tool(read_only=True)
    def get_name(configuration_name: str | None = None) -> str:
        """Get the configured name."""
        return api(configuration_name).name
'''


@pytest.fixture(name="multi_configuration_package")
def fixture_multi_configuration_package(fake_package: Path) -> Path:
    """
    horey.horey_multi_api with dev and production configurations.
    """

    package_dir_path = fake_package.parent / "horey" / "horey_multi_api"
    package_dir_path.mkdir()
    (package_dir_path / "__init__.py").write_text("")
    (package_dir_path / "mcp_tools.py").write_text(MULTI_CONFIGURATION_MCP_TOOLS)
    (fake_package / "horey_multi_api_configuration_dev_horey.json").write_text('{"name": "dev-horey"}')
    (fake_package / "horey_multi_api_configuration_production_horey.json").write_text('{"name": "production-horey"}')
    return fake_package


def call_tool_text(server: HoreyMCPServer, tool_name: str, arguments: dict[str, Any]) -> str:
    result = asyncio.run(server.mcp_server.call_tool(tool_name, arguments))
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    content = result.content[0]
    assert isinstance(content, TextContent)
    return content.text


@pytest.mark.unit
def test_list_configurations(tmp_path: Path) -> None:
    for file_name in ["horey_fake_api_configuration.py", "horey_fake_api_configuration_dev_horey.json",
                      "horey_fake_api_configurationx_horey.json", "horey_fake_api_configuration_dev_horey.txt",
                      "horey_fake_api_x_configuration.json", "horey_fake_api_horey_configuration.json"]:
        (tmp_path / file_name).write_text("{}")
    (tmp_path / "horey_fake_api_configuration_dir_horey.json").mkdir()
    registry = MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path)
    assert registry.list_configurations() == ["horey_fake_api_configuration.py",
                                              "horey_fake_api_configuration_dev_horey.json"]


@pytest.mark.unit
def test_list_configurations_no_directory(tmp_path: Path) -> None:
    assert not MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path / "missing").list_configurations()
    assert not MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", None).list_configurations()


@pytest.mark.unit
def test_resolve_configuration_name(tmp_path: Path) -> None:
    registry = MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path)
    assert registry.resolve_configuration_name(None) is None

    (tmp_path / "horey_fake_api_configuration_dev_horey.json").write_text("{}")
    assert registry.resolve_configuration_name(None) == "horey_fake_api_configuration_dev_horey.json"

    (tmp_path / "horey_fake_api_configuration_production_horey.json").write_text("{}")
    with pytest.raises(ValueError, match="pass configuration_name.*production_horey"):
        registry.resolve_configuration_name(None)
    assert (registry.resolve_configuration_name("horey_fake_api_configuration_production_horey.json")
            == "horey_fake_api_configuration_production_horey.json")
    with pytest.raises(ValueError, match="Unknown"):
        registry.resolve_configuration_name("horey_fake_api_configuration_staging_horey.json")


@pytest.mark.unit
def test_get_configuration_by_name(tmp_path: Path) -> None:
    (tmp_path / "horey_fake_api_configuration_dev_horey.json").write_text('{"name": "dev-horey"}')
    (tmp_path / "horey_fake_api_configuration_production_horey.json").write_text('{"name": "production-horey"}')
    registry = MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path)
    assert registry.get_configuration(HoreyConfigurationPolicy,
                                      "horey_fake_api_configuration_dev_horey.json").name == "dev-horey"
    with pytest.raises(ValueError, match="pass configuration_name"):
        registry.get_configuration(HoreyConfigurationPolicy)


@pytest.mark.unit
def test_cached_per_configuration(tmp_path: Path) -> None:
    (tmp_path / "horey_fake_api_configuration_dev_horey.json").write_text("{}")
    registry = MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path)
    built: list[str | None] = []

    @registry.cached_per_configuration
    def api(configuration_name: str | None) -> object:
        built.append(configuration_name)
        return object()

    # None resolves to the only configuration: the same object as the explicit name.
    assert api(None) is api("horey_fake_api_configuration_dev_horey.json")
    (tmp_path / "horey_fake_api_configuration_production_horey.json").write_text("{}")
    assert api("horey_fake_api_configuration_production_horey.json") is not api(
        "horey_fake_api_configuration_dev_horey.json")
    assert built == ["horey_fake_api_configuration_dev_horey.json",
                     "horey_fake_api_configuration_production_horey.json"]


@pytest.mark.unit
def test_list_configurations_tool_registered_once(tmp_path: Path) -> None:
    mcp_server = MCPServer("horey")
    registry = MCPToolsRegistry(mcp_server, "horey_fake_api", tmp_path)

    @registry.tool(read_only=True)
    def get_status() -> str:
        """Get the status."""
        return "ok"

    assert registry.tool_names == ["horey_fake_api_get_status"]

    @registry.tool(read_only=True)
    def get_first(configuration_name: str | None = None) -> str | None:
        """Get the first."""
        return configuration_name

    @registry.tool(read_only=True)
    def get_second(configuration_name: str | None = None) -> str | None:
        """Get the second."""
        return configuration_name

    assert registry.tool_names == ["horey_fake_api_get_status", "horey_fake_api_list_configurations",
                                   "horey_fake_api_get_first", "horey_fake_api_get_second"]
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    assert "horey_fake_api_list_configurations" in (tools["horey_fake_api_get_first"].description or "")
    assert "list_configurations" not in (tools["horey_fake_api_get_status"].description or "")


@pytest.mark.unit
def test_multi_configuration_tools(multi_configuration_package: Path) -> None:
    server = make_server(multi_configuration_package, packages="horey_multi_api")
    loaded = server.load_tools()
    assert loaded["horey_multi_api"] == ["horey_multi_api_list_configurations", "horey_multi_api_get_name"]

    result = asyncio.run(server.mcp_server.call_tool("horey_multi_api_list_configurations", {}))
    assert isinstance(result, CallToolResult)
    assert result.structured_content == {"result": ["horey_multi_api_configuration_dev_horey.json",
                              "horey_multi_api_configuration_production_horey.json"]}

    assert call_tool_text(server, "horey_multi_api_get_name",
                          {"configuration_name": "horey_multi_api_configuration_dev_horey.json"}) == "dev-horey"
    assert call_tool_text(server, "horey_multi_api_get_name",
                          {"configuration_name": "horey_multi_api_configuration_production_horey.json"}
                          ) == "production-horey"
    with pytest.raises(ToolError, match="ValueError: There are 2 horey_multi_api configurations"):
        asyncio.run(server.mcp_server.call_tool("horey_multi_api_get_name", {}))


@pytest.mark.unit
def test_server_instructions(fake_package: Path) -> None:
    assert "list_configurations" in (make_server(fake_package).mcp_server.instructions or "")


@pytest.mark.unit
def test_get_configuration_file_path_rejects_paths(tmp_path: Path) -> None:
    (tmp_path / "ssh_key_horey").write_text("")
    registry = MCPToolsRegistry(MCPServer("horey"), "horey_fake_api", tmp_path / "configurations")
    (tmp_path / "configurations").mkdir()
    for file_name in ["../ssh_key_horey", "/etc/hosts", "..", "."]:
        with pytest.raises(ValueError, match="File name expected"):
            registry.get_configuration_file_path(file_name=file_name)
    assert registry.get_configuration_file_path(file_name="missing_horey") is None


class HoreyObject:
    """
    Object with public, private and nested attributes.
    """

    def __init__(self) -> None:
        self.name = "repo-horey"
        self._region = "region-horey"
        self.created = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        self.path = Path("/opt/horey")
        self.children = [{"dict_src_horey": 1}]


class HoreyApiObject:
    """
    Object initialized from an API response.
    """

    def __init__(self) -> None:
        self.dict_src = {"id": "id-horey"}
        self.id = "id-horey"


@pytest.mark.unit
def test_to_jsonable() -> None:
    assert MCPToolsRegistry.to_jsonable(HoreyObject()) == {
        "name": "repo-horey", "region": "region-horey", "created": "2026-01-01T00:00:00+00:00",
        "path": "/opt/horey", "children": [{"dict_src_horey": 1}]}
    assert MCPToolsRegistry.to_jsonable(HoreyApiObject()) == {"id": "id-horey"}
    assert MCPToolsRegistry.to_jsonable({"nested": {"deeper": 1}}, max_depth=1) == {"nested": "{'deeper': 1}"}


FAKE_PLUGIN_MCP_TOOLS = '''
def register_mcp_tools(registry) -> None:
    @registry.tool(read_only=True)
    def get_plugin_status(name: str) -> dict:
        """Get the plugin status."""
        return {"name": name}
'''


def write_fake_plugin(root_dir_path: Path, distribution_name: str, plugin_name: str,
                      module_name: str = "plugin_horey") -> None:
    """
    An installed distribution declaring a horey.mcp.plugins entry point, found by importlib.metadata on sys.path.
    """

    module_dir_path = root_dir_path / module_name
    module_dir_path.mkdir(exist_ok=True)
    (module_dir_path / "__init__.py").write_text("")
    (module_dir_path / "mcp_tools.py").write_text(FAKE_PLUGIN_MCP_TOOLS)

    # Wheel naming: "-" in the distribution name becomes "_", "-" separates the version.
    dist_info_dir_path = root_dir_path / f"{distribution_name.replace('-', '_')}-1.0.0.dist-info"
    dist_info_dir_path.mkdir()
    (dist_info_dir_path / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {distribution_name}\nVersion: 1.0.0\n")
    (dist_info_dir_path / "entry_points.txt").write_text(
        f"[{MCPToolsLoader.PLUGINS_ENTRY_POINT_GROUP}]\n{plugin_name} = {module_name}.mcp_tools:register_mcp_tools\n")


@pytest.fixture(name="fake_plugin")
def fixture_fake_plugin(fake_package: Path) -> Path:
    """
    External plugin plugin_horey, installed next to horey.horey_fake_api.
    """

    write_fake_plugin(fake_package.parent, "plugin-horey", "plugin_horey")
    return fake_package


@pytest.mark.unit
def test_discover_plugins(fake_plugin: Path) -> None:
    assert fake_plugin
    plugins = MCPToolsLoader.discover_plugins()
    assert [entry_point.value for entry_point in plugins["plugin_horey"]] == [
        "plugin_horey.mcp_tools:register_mcp_tools"]


@pytest.mark.unit
def test_load_plugin_tools(fake_plugin: Path) -> None:
    server = make_server(fake_plugin, packages="horey_fake_api")
    loaded = server.load_tools()
    assert loaded["horey_fake_api"] == ["horey_fake_api_get_status"]
    assert loaded["plugin_horey"] == ["plugin_horey_get_plugin_status"]

    result = asyncio.run(server.mcp_server.call_tool("plugin_horey_get_plugin_status", {"name": "repo-horey"}))
    assert isinstance(result, CallToolResult)
    content = result.content[0]
    assert isinstance(content, TextContent)
    assert json.loads(content.text) == {"name": "repo-horey"}


@pytest.mark.unit
def test_plugin_name_collides_with_horey_package(fake_package: Path) -> None:
    write_fake_plugin(fake_package.parent, "plugin-horey", "horey_fake_api")
    server = make_server(fake_package, packages="mcp")
    loaded = server.load_tools()
    assert "horey_fake_api" not in loaded
    assert "collides" in server.loader.failed_packages["horey_fake_api"]


@pytest.mark.unit
def test_duplicate_plugin_name(fake_package: Path) -> None:
    write_fake_plugin(fake_package.parent, "plugin-horey", "plugin_horey")
    write_fake_plugin(fake_package.parent, "plugin-horey-copy", "plugin_horey", module_name="plugin_horey_copy")
    server = make_server(fake_package, packages="mcp")
    loaded = server.load_tools()
    assert "plugin_horey" not in loaded
    assert "several distributions" in server.loader.failed_packages["plugin_horey"]


@pytest.mark.unit
def test_invalid_plugin_name(fake_package: Path) -> None:
    write_fake_plugin(fake_package.parent, "plugin-horey", "Plugin-Horey")
    server = make_server(fake_package, packages="mcp")
    server.load_tools()
    assert "snake_case" in server.loader.failed_packages["Plugin-Horey"]


@pytest.mark.unit
def test_plugin_sources_from_string() -> None:
    configuration = MCPServerConfigurationPolicy()
    configuration.plugin_sources = "/opt/horey/plugin-horey, git+https://horey.com/org-horey/repo-horey.git"
    assert configuration.plugin_sources == ["/opt/horey/plugin-horey",
                                            "git+https://horey.com/org-horey/repo-horey.git"]
    configuration.plugin_sources = ""
    assert configuration.plugin_sources is None


@pytest.mark.unit
def test_plugins_installer_no_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert not MCPPluginsInstaller(None).install()


@pytest.mark.unit
def test_plugins_installer_requires_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(FileNotFoundError, match="uv"):
        MCPPluginsInstaller(["/opt/horey/plugin-horey"]).install()


@pytest.mark.unit
def test_plugins_installer_failed_source_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return_code = 1 if command[-1] == "broken-horey" else 0
        return subprocess.CompletedProcess(command, return_code, stdout="", stderr="repo-horey not found")

    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/uv")
    monkeypatch.setattr(subprocess, "run", fake_run)
    installer = MCPPluginsInstaller(["broken-horey", "/opt/horey/plugin-horey"])
    assert installer.install() == ["/opt/horey/plugin-horey"]
    assert installer.failed_sources == {"broken-horey": "repo-horey not found"}
    assert commands[1] == ["/usr/bin/uv", "pip", "install", "--python", sys.executable, "/opt/horey/plugin-horey"]


@pytest.mark.unit
def test_health_route(fake_package: Path) -> None:
    from starlette.testclient import TestClient  # pylint: disable=import-outside-toplevel

    server = make_server(fake_package, packages="horey_fake_api")
    server.load_tools()
    with TestClient(server.mcp_server.streamable_http_app(), base_url="http://10.0.0.10:8080") as client:
        response = client.get(HoreyMCPServer.HEALTH_CHECK_PATH)
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "loaded_packages": ["horey_fake_api"]}


# Google OAuth

GOOGLE_CLIENT_ID = "client-horey.apps.googleusercontent.com"
OAUTH_BASE_URL = "http://localhost:8090"
CLIENT_REDIRECT_URI = "http://localhost:33418/callback"


def make_oauth_server(configurations_dir_path: Path, **overrides: Any) -> HoreyMCPServer:
    configuration = MCPServerConfigurationPolicy()
    configuration.configurations_dir_path = str(configurations_dir_path)
    configuration.packages = "horey_fake_api"
    configuration.public_url = OAUTH_BASE_URL
    configuration.google_oauth_client_id = GOOGLE_CLIENT_ID
    configuration.google_oauth_client_secret = "secret-horey"
    configuration.google_oauth_allowed_emails = "user-horey@horey.com"
    configuration.google_oauth_allowed_domains = "horey.com"
    for name, value in overrides.items():
        setattr(configuration, name, value)
    return HoreyMCPServer(configuration)


def google_claims(**overrides: Any) -> dict[str, Any]:
    claims = {"iss": "https://accounts.google.com", "aud": GOOGLE_CLIENT_ID, "exp": int(time.time()) + 600,
              "email": "user-horey@horey.com", "email_verified": True}
    claims.update(overrides)
    return claims


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def run_oauth_login(client: "TestClient", server: HoreyMCPServer, claims: dict[str, Any]) -> tuple[str, Any]:
    """
    Register, authorize, Google callback (exchange mocked).

    :return: client id, the callback redirect response
    """

    registration = client.post("/register", json={"redirect_uris": [CLIENT_REDIRECT_URI],
                                                  "token_endpoint_auth_method": "none",
                                                  "grant_types": ["authorization_code", "refresh_token"],
                                                  "response_types": ["code"], "client_name": "client-horey"})
    assert registration.status_code == 201, registration.text
    client_id = registration.json()["client_id"]

    verifier, challenge = pkce_pair()
    authorize = client.get("/authorize", params={"response_type": "code", "client_id": client_id,
                                                 "redirect_uri": CLIENT_REDIRECT_URI, "code_challenge": challenge,
                                                 "code_challenge_method": "S256", "state": "state-horey",
                                                 "scope": "mcp"}, follow_redirects=False)
    assert authorize.status_code == 302, authorize.text
    google_url = urlparse(authorize.headers["location"])
    assert f"{google_url.scheme}://{google_url.netloc}{google_url.path}" == GoogleOAuthProvider.GOOGLE_AUTHORIZE_URL
    google_query = parse_qs(google_url.query)
    assert google_query["redirect_uri"] == [f"{OAUTH_BASE_URL}{GoogleOAuthProvider.CALLBACK_PATH}"]
    assert google_query["client_id"] == [GOOGLE_CLIENT_ID]

    async def fake_exchange(code: str) -> dict[str, Any]:
        assert code == "google-code-horey"
        return claims

    assert server.oauth_provider
    server.oauth_provider.exchange_google_code = fake_exchange  # type: ignore[method-assign]
    callback = client.get(GoogleOAuthProvider.CALLBACK_PATH,
                          params={"state": google_query["state"][0], "code": "google-code-horey"},
                          follow_redirects=False)
    callback.verifier = verifier  # type: ignore[attr-defined]
    return client_id, callback


@pytest.mark.unit
def test_no_oauth_by_default(fake_package: Path) -> None:
    from starlette.testclient import TestClient  # pylint: disable=import-outside-toplevel

    server = make_server(fake_package, packages="horey_fake_api")
    assert server.oauth_provider is None
    with TestClient(server.mcp_server.streamable_http_app(), base_url=OAUTH_BASE_URL) as client:
        assert client.get("/.well-known/oauth-authorization-server").status_code == 404


@pytest.mark.unit
def test_oauth_requires_allow_list(fake_package: Path) -> None:
    with pytest.raises(ValueError, match="allowed"):
        make_oauth_server(fake_package, google_oauth_allowed_emails=None, google_oauth_allowed_domains=None)


@pytest.mark.unit
def test_oauth_unauthenticated(fake_package: Path) -> None:
    from starlette.testclient import TestClient  # pylint: disable=import-outside-toplevel

    server = make_oauth_server(fake_package)
    server.load_tools()
    with TestClient(server.mcp_server.streamable_http_app(), base_url=OAUTH_BASE_URL) as client:
        response = client.post("/mcp", json={})
        assert response.status_code == 401
        assert "resource_metadata" in response.headers["www-authenticate"]

        metadata = client.get("/.well-known/oauth-authorization-server").json()
        assert metadata["issuer"] == OAUTH_BASE_URL
        assert metadata["registration_endpoint"] == f"{OAUTH_BASE_URL}/register"
        resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
        assert resource["resource"] == f"{OAUTH_BASE_URL}/mcp"

        assert client.get(HoreyMCPServer.HEALTH_CHECK_PATH).status_code == 200
        assert client.get(GoogleOAuthProvider.CALLBACK_PATH, params={"state": "unknown-horey"}).status_code == 400


@pytest.mark.unit
def test_oauth_login_flow(fake_package: Path) -> None:
    from starlette.testclient import TestClient  # pylint: disable=import-outside-toplevel

    server = make_oauth_server(fake_package)
    server.load_tools()
    with TestClient(server.mcp_server.streamable_http_app(), base_url=OAUTH_BASE_URL) as client:
        client_id, callback = run_oauth_login(client, server, google_claims())
        assert callback.status_code == 302, callback.text
        redirect = urlparse(callback.headers["location"])
        assert f"{redirect.scheme}://{redirect.netloc}{redirect.path}" == CLIENT_REDIRECT_URI
        redirect_query = parse_qs(redirect.query)
        assert redirect_query["state"] == ["state-horey"]

        token = client.post("/token", data={"grant_type": "authorization_code", "client_id": client_id,
                                             "code": redirect_query["code"][0], "redirect_uri": CLIENT_REDIRECT_URI,
                                             "code_verifier": callback.verifier})
        assert token.status_code == 200, token.text
        tokens = token.json()
        access_token = asyncio.run(server.oauth_provider.load_access_token(tokens["access_token"]))
        assert access_token.subject == "user-horey@horey.com"

        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                      "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "client-horey", "version": "1.0.0"}}}
        response = client.post("/mcp", json=initialize,
                               headers={"Authorization": f"Bearer {tokens['access_token']}",
                                        "Accept": "application/json, text/event-stream"})
        assert response.status_code == 200, response.text

        refreshed = client.post("/token", data={"grant_type": "refresh_token", "client_id": client_id,
                                                "refresh_token": tokens["refresh_token"]})
        assert refreshed.status_code == 200, refreshed.text
        assert asyncio.run(server.oauth_provider.load_access_token(tokens["access_token"])) is None
        assert asyncio.run(server.oauth_provider.load_access_token(refreshed.json()["access_token"]))


@pytest.mark.unit
def test_oauth_login_rejected_email(fake_package: Path) -> None:
    from starlette.testclient import TestClient  # pylint: disable=import-outside-toplevel

    server = make_oauth_server(fake_package)
    with TestClient(server.mcp_server.streamable_http_app(), base_url=OAUTH_BASE_URL) as client:
        _, callback = run_oauth_login(client, server, google_claims(email="other-horey@gmail.com"))
    assert callback.status_code == 302
    assert parse_qs(urlparse(callback.headers["location"]).query)["error"] == ["access_denied"]


@pytest.mark.unit
@pytest.mark.parametrize("overrides, allowed", [
    ({}, True),
    ({"email": "USER-HOREY@horey.com"}, True),
    ({"email": "other-horey@horey.com", "hd": "horey.com"}, True),
    ({"email": "other-horey@horey.com"}, False),
    ({"email": "other-horey@horey.com", "hd": "other-horey.com"}, False),
    ({"email_verified": False}, False),
    ({"aud": "other-client-horey"}, False),
    ({"iss": "https://horey.com"}, False),
    ({"exp": 1}, False),
])
def test_oauth_check_identity(fake_package: Path, overrides: dict[str, Any], allowed: bool) -> None:
    provider = GoogleOAuthProvider(make_oauth_server(fake_package).configuration)
    if allowed:
        claims = google_claims(**overrides)
        assert provider.check_identity(claims) == claims["email"].lower()
    else:
        with pytest.raises(GoogleOAuthIdentityError):
            provider.check_identity(google_claims(**overrides))


@pytest.mark.unit
def test_oauth_configuration_from_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOREY_MCP_PUBLIC_URL", "https://mcp.horey.com/")
    monkeypatch.setenv("HOREY_MCP_GOOGLE_OAUTH_ALLOWED_DOMAINS", "horey.com, org-horey.com")
    monkeypatch.setenv("HOREY_MCP_ACCESS_TOKEN_TTL_SECONDS", "60")
    configuration = MCPServerConfigurationPolicy()
    configuration.init_from_environ()
    assert configuration.public_url == "https://mcp.horey.com"
    assert configuration.google_oauth_allowed_domains == ["horey.com", "org-horey.com"]
    assert configuration.access_token_ttl_seconds == 60


@pytest.mark.unit
def test_oauth_configuration_from_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file_path = tmp_path / "mcp_server_configuration.json"
    file_path.write_text(json.dumps({"google_oauth_allowed_emails": ["user-horey@horey.com", "user2-horey@horey.com"],
                                     "public_url": "https://mcp.horey.com"}))
    monkeypatch.setenv("HOREY_MCP_PUBLIC_URL", "http://localhost:8090")
    configuration = MCPServerConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    configuration.init_from_file()
    configuration.init_from_environ()
    assert configuration.google_oauth_allowed_emails == ["user-horey@horey.com", "user2-horey@horey.com"]
    assert configuration.public_url == "http://localhost:8090"


# Google OAuth client from OpenBao

def make_open_bao_server(configurations_dir_path: Path, monkeypatch: pytest.MonkeyPatch,
                         secret: dict[str, Any]) -> tuple[HoreyMCPServer, list[str]]:
    """
    OAuth server whose Google client is read from a mocked OpenBao secret.

    :return: the server, the requested OpenBao paths
    """

    requested_paths: list[str] = []

    def fake_get_kv_secret(_self: OpenBaoAPI, path: str) -> dict[str, Any]:
        assert _self.configuration.token == "token-horey"
        requested_paths.append(path)
        return secret

    monkeypatch.setattr(OpenBaoAPI, "get_kv_secret", fake_get_kv_secret)
    server = make_oauth_server(configurations_dir_path, google_oauth_client_id=None,
                               google_oauth_client_secret=None,
                               google_oauth_open_bao_secret_path="project_horey",
                               open_bao_token="token-horey")
    return server, requested_paths


@pytest.mark.unit
@pytest.mark.parametrize("client_type", ["web", "installed", None])
def test_google_oauth_client_from_open_bao(fake_package: Path, monkeypatch: pytest.MonkeyPatch,
                                           client_type: str | None) -> None:
    client = {"client_id": GOOGLE_CLIENT_ID, "client_secret": "secret-horey", "project_id": "project-horey"}
    secret = {client_type: client} if client_type else client
    server, requested_paths = make_open_bao_server(fake_package, monkeypatch, secret)
    assert requested_paths == ["project_horey"]
    assert server.configuration.google_oauth_client_id == GOOGLE_CLIENT_ID
    assert server.configuration.google_oauth_client_secret == "secret-horey"
    assert server.oauth_provider is not None


@pytest.mark.unit
def test_google_oauth_client_from_open_bao_invalid_secret(fake_package: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="not a Google OAuth client") as error_info:
        make_open_bao_server(fake_package, monkeypatch, {"web": {"client_id": GOOGLE_CLIENT_ID}})
    assert "secret-horey" not in str(error_info.value)


@pytest.mark.unit
def test_google_oauth_open_bao_requires_token(fake_package: Path) -> None:
    with pytest.raises(ValueError, match="open_bao_token"):
        make_oauth_server(fake_package, google_oauth_client_id=None, google_oauth_client_secret=None,
                          google_oauth_open_bao_secret_path="project_horey")


@pytest.mark.unit
def test_no_open_bao_by_default(fake_package: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_get_kv_secret(_self: OpenBaoAPI, _path: str) -> dict[str, Any]:
        raise AssertionError("OpenBao must not be called")

    monkeypatch.setattr(OpenBaoAPI, "get_kv_secret", fail_get_kv_secret)
    assert make_server(fake_package, packages="horey_fake_api").oauth_provider is None


@pytest.fixture(name="secret_requests")
def fixture_secret_requests(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    # pylint: disable= import-outside-toplevel
    from horey.aws_api.aws_api import AWSAPI

    secrets = {"jenkins_api_configuration_dev_horey.json": '{"host": "horey.com"}',
               "org-horey/github_api_configuration.json": '{"org": "org-horey"}',
               "org-horey/project_horey_jenkins_api_configuration_dev.json": '{"host": "dev.horey.com"}'}
    requests: list[tuple[str, str]] = []

    def get_secret_value(_self: Any, secret_name: str, region: Any = None, ignore_missing: bool = False) -> str:
        assert not ignore_missing
        requests.append((secret_name, region.region_mark))
        if secret_name not in secrets:
            raise RuntimeError(f"ResourceNotFoundException: {secret_name}")
        return secrets[secret_name]

    monkeypatch.setattr(AWSAPI, "get_secret_value", get_secret_value)
    return requests


def call_download_config(server: HoreyMCPServer, arguments: dict[str, Any]) -> dict[str, Any]:
    result = asyncio.run(server.mcp_server.call_tool("mcp_download_config_from_aws_secrets", arguments))
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    assert result.structured_content is not None
    return result.structured_content


@pytest.mark.unit
def test_download_config_from_aws_secrets(tmp_path: Path, secret_requests: list[tuple[str, str]]) -> None:
    server = make_server(tmp_path, packages="mcp")
    server.load_tools()

    ret = call_download_config(server, {"secret_name": "jenkins_api_configuration_dev_horey.json",
                                        "region": "us-west-2"})
    file_path = tmp_path / "jenkins_api_configuration_dev_horey.json"
    assert ret == {"secret_name": "jenkins_api_configuration_dev_horey.json", "region": "us-west-2",
                   "file_name": file_path.name, "file_path": str(file_path),
                   "size_bytes": len('{"host": "horey.com"}')}
    assert file_path.read_text() == '{"host": "horey.com"}'
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o600

    ret = call_download_config(server, {"secret_name": "org-horey/github_api_configuration.json",
                                        "region": "eu-west-1", "file_name": "github_api_configuration_horey.json"})
    assert ret["file_name"] == "github_api_configuration_horey.json"
    assert secret_requests == [("jenkins_api_configuration_dev_horey.json", "us-west-2"),
                               ("org-horey/github_api_configuration.json", "eu-west-1")]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["github_api_configuration_horey.json",
                                                                "jenkins_api_configuration_dev_horey.json"]


@pytest.mark.unit
def test_download_config_from_aws_secrets_does_not_overwrite(tmp_path: Path,
                                                             secret_requests: list[tuple[str, str]]) -> None:
    server = make_server(tmp_path, packages="mcp")
    server.load_tools()
    file_path = tmp_path / "jenkins_api_configuration_dev_horey.json"
    file_path.write_text("{}")
    arguments: dict[str, Any] = {"secret_name": file_path.name, "region": "us-west-2"}

    with pytest.raises(ToolError, match="exists in the configurations directory, pass overwrite=True"):
        asyncio.run(server.mcp_server.call_tool("mcp_download_config_from_aws_secrets", arguments))
    assert file_path.read_text() == "{}"
    assert not secret_requests

    call_download_config(server, {**arguments, "overwrite": True})
    assert file_path.read_text() == '{"host": "horey.com"}'


@pytest.mark.unit
@pytest.mark.parametrize("file_name", ["../jenkins_api_configuration.json", "/tmp/horey.json", ".", "..",
                                       ".hidden_horey.json"])
def test_download_config_from_aws_secrets_rejects_paths(tmp_path: Path, secret_requests: list[tuple[str, str]],
                                                        file_name: str) -> None:
    server = make_server(tmp_path, packages="mcp")
    server.load_tools()
    with pytest.raises(ToolError, match="File name expected"):
        asyncio.run(server.mcp_server.call_tool("mcp_download_config_from_aws_secrets", {
            "secret_name": "jenkins_api_configuration_dev_horey.json", "region": "us-west-2", "file_name": file_name}))
    assert not secret_requests
    assert not list(tmp_path.iterdir())


@pytest.mark.unit
def test_download_config_from_aws_secrets_annotations(tmp_path: Path) -> None:
    server = make_server(tmp_path, packages="mcp")
    server.load_tools()
    tools = {tool.name: tool for tool in asyncio.run(server.mcp_server.list_tools())}
    annotations = tools["mcp_download_config_from_aws_secrets"].annotations
    assert annotations.read_only_hint is False
    assert annotations.destructive_hint is True


@pytest.mark.unit
@pytest.mark.parametrize("name, expected", [
    ("project_horey_jenkins_api_configuration.json", "jenkins_api_configuration.json"),
    ("project_horey_jenkins_api_configuration_dev.py", "jenkins_api_configuration_dev.py"),
    ("jenkins_api_configuration.json", "jenkins_api_configuration.json"),
    ("project_horey_github_api_configuration.json", "github_api_configuration.json"),
    # The prefix must end with "_": "horeyjenkins_api" is not jenkins_api.
    ("horeyjenkins_api_configuration.json", "horeyjenkins_api_configuration.json"),
    ("project_horey_slack_api_configuration.json", "project_horey_slack_api_configuration.json"),
    ("project_horey_jenkins_api_configuration.txt", "project_horey_jenkins_api_configuration.txt"),
])
def test_strip_configuration_prefix(name: str, expected: str) -> None:
    assert strip_configuration_prefix(name, ["jenkins_api", "github_api"]) == expected


@pytest.mark.unit
def test_download_config_from_aws_secrets_strips_prefix(tmp_path: Path, secret_requests: list[tuple[str, str]]) -> None:
    server = make_server(tmp_path, packages="mcp")
    server.load_tools()
    server.loader.loaded_packages["jenkins_api"] = ["jenkins_api_list_jobs"]

    ret = call_download_config(server, {"secret_name": "org-horey/project_horey_jenkins_api_configuration_dev.json",
                                        "region": "us-west-2"})
    assert ret["file_name"] == "jenkins_api_configuration_dev.json"
    assert (tmp_path / "jenkins_api_configuration_dev.json").read_text() == '{"host": "dev.horey.com"}'
    assert secret_requests == [("org-horey/project_horey_jenkins_api_configuration_dev.json", "us-west-2")]
