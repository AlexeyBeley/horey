"""
Horey MCP server: streamable HTTP MCP server exposing the tools of the installed horey packages and external plugins.
"""

import argparse
import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.server import TransportSecuritySettings

from horey.h_logger import get_logger
from horey.mcp import __version__
from horey.mcp.google_oauth_provider import GoogleOAuthProvider
from horey.mcp.mcp_plugins_installer import MCPPluginsInstaller
from horey.mcp.mcp_server_configuration_policy import MCPServerConfigurationPolicy
from horey.mcp.mcp_tools_loader import MCPToolsLoader
from horey.mcp.okta_oauth_provider import OktaOAuthProvider
from horey.mcp.upstream_oauth_provider import UpstreamOAuthProvider
from horey.open_bao_api.open_bao_api import OpenBaoAPI
from horey.open_bao_api.open_bao_api_configuration_policy import OpenBaoAPIConfigurationPolicy

logger = get_logger()

INSTRUCTIONS = (
    "Tools are named <package_name>_<tool>. A package can have several configurations, each one a separate "
    "environment or server (e.g. development, staging, production). Call <package_name>_list_configurations "
    "and pass the chosen file name as configuration_name. If the user did not say which environment to use "
    "and there are several, ask - never assume production."
)


class CallbackQueryRedactingFilter(logging.Filter):
    """
    uvicorn access log: the query string of the OAuth callback requests is replaced, it carries the upstream
    authorization code and state.
    """

    def __init__(self, paths: list[str]) -> None:
        super().__init__()
        self.paths: tuple[str, ...] = tuple(paths)

    def filter(self, record: logging.LogRecord) -> bool:
        """
        Redact, never drop: '%s - "%s %s HTTP/%s" %d' with the path and query string as the third argument.

        :param record:
        :return: True
        """

        args: Any = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path, separator, _ = args[2].partition("?")
            if separator and path in self.paths:
                record.args = (*args[:2], f"{path}?[redacted]", *args[3:])
        return True


class HoreyMCPServer:
    """
    Main class.

    """

    # Load balancer health checks: plain GET answered with 200. The MCP endpoint answers a GET without
    # an MCP session with an error, and rejects the health checker's Host header (DNS rebinding protection).
    HEALTH_CHECK_PATH: str = "/health"

    def __init__(self, configuration: MCPServerConfigurationPolicy | None = None) -> None:
        self.configuration: MCPServerConfigurationPolicy = configuration or MCPServerConfigurationPolicy()
        self.load_google_oauth_client_from_open_bao()
        # After the OpenBao loading: it fills google_oauth_client_id.
        self.auth_provider: str | None = self.configuration.resolve_auth_provider()
        self.oauth_provider: UpstreamOAuthProvider | None = self.generate_oauth_provider(self.auth_provider)
        auth_kwargs = {}
        if self.oauth_provider:
            auth_kwargs = {"auth_server_provider": self.oauth_provider, "auth": self.generate_auth_settings()}
        self.mcp_server: MCPServer = MCPServer(name=self.configuration.server_name, version=__version__,
                                                instructions=INSTRUCTIONS, **auth_kwargs)
        self.loader: MCPToolsLoader = MCPToolsLoader(self.mcp_server, self.configuration.configurations_dir_path,
                                                     packages=self.configuration.packages)
        self.plugins_installer: MCPPluginsInstaller = MCPPluginsInstaller(self.configuration.plugin_sources)
        self.mcp_server.custom_route(self.HEALTH_CHECK_PATH, methods=["GET"], include_in_schema=False)(self.health)
        if self.oauth_provider:
            # Custom routes are not behind the authentication: Google or Okta redirects the browser here.
            self.mcp_server.custom_route(self.oauth_provider.CALLBACK_PATH, methods=["GET"],
                                         include_in_schema=False)(self.oauth_provider.handle_callback)
        self.log_authentication()

    def generate_oauth_provider(self, auth_provider: str | None) -> UpstreamOAuthProvider | None:
        """
        The OAuth provider the MCP clients log in with.

        :param auth_provider: "google", "okta" or None (no authentication).
        :return:
        """

        if auth_provider == "google":
            return GoogleOAuthProvider(self.configuration)
        if auth_provider == "okta":
            return OktaOAuthProvider(self.configuration)
        return None

    def log_authentication(self) -> None:
        """
        Log the authentication mode at startup. Never a secret.

        :return:
        """

        if self.auth_provider == "okta":
            logger.info(f"Authentication: okta (issuer {self.configuration.okta_issuer}, "
                        f"allowed groups: {self.configuration.okta_allowed_groups})")
        elif self.auth_provider == "google":
            logger.info(f"Authentication: google (allowed emails: {self.configuration.google_oauth_allowed_emails}, "
                        f"allowed domains: {self.configuration.google_oauth_allowed_domains})")
        else:
            logger.warning("Authentication: NONE - anything reaching the server can call every tool")

    def load_google_oauth_client_from_open_bao(self) -> None:
        """
        Set google_oauth_client_id and google_oauth_client_secret from the Google OAuth client JSON
        stored in OpenBao at google_oauth_open_bao_secret_path. Not set - nothing is read.

        The JSON downloaded from the Google Cloud console nests the client under "web" (Web application)
        or "installed" (Desktop app), a flat {"client_id": ..., "client_secret": ...} works too.

        :return:
        """

        path = self.configuration.google_oauth_open_bao_secret_path
        if not path:
            return
        if not self.configuration.open_bao_token:
            raise ValueError("open_bao_token must be set when google_oauth_open_bao_secret_path is set")

        open_bao_configuration = OpenBaoAPIConfigurationPolicy()
        open_bao_configuration.address = self.configuration.open_bao_address
        open_bao_configuration.token = self.configuration.open_bao_token
        open_bao_configuration.kv_mount = self.configuration.open_bao_kv_mount
        secret = OpenBaoAPI(open_bao_configuration).get_kv_secret(path)

        client = secret.get("web") or secret.get("installed") or secret
        if not isinstance(client, dict) or not client.get("client_id") or not client.get("client_secret"):
            raise ValueError(f"OpenBao secret '{path}' is not a Google OAuth client: expected keys "
                             f"'web' or 'installed' holding client_id and client_secret, found keys {sorted(secret)}")
        if "installed" in secret:
            logger.warning("The Google OAuth client is a Desktop app client: create a Web application client, "
                           f"with the redirect URI <public_url>{GoogleOAuthProvider.CALLBACK_PATH}")

        self.configuration.google_oauth_client_id = client["client_id"]
        self.configuration.google_oauth_client_secret = client["client_secret"]
        logger.info(f"Google OAuth client loaded from OpenBao secret '{path}'")

    def generate_auth_settings(self) -> AuthSettings:
        """
        The server is the OAuth authorization server (issuer) and the resource server of its MCP clients.
        Clients register themselves (dynamic client registration), as Claude Code does.

        :return:
        """

        public_url = self.configuration.public_url
        scope = self.oauth_provider.SCOPE if self.oauth_provider else UpstreamOAuthProvider.SCOPE
        return AuthSettings(
            issuer_url=public_url,
            resource_server_url=f"{public_url}{self.configuration.streamable_http_path}",
            client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[scope],
                                                                  default_scopes=[scope]),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[scope],
            # The tokens are issued by this server, for this server only.
            validate_token_resource=False,
        )

    async def health(self, _request: Request) -> JSONResponse:
        """
        Health check: the server is up and serving.

        :param _request:
        :return:
        """

        return JSONResponse({"status": "ok", "loaded_packages": sorted(self.loader.loaded_packages)})

    def install_plugins(self) -> list[str]:
        """
        Install the external plugins of plugin_sources with uv.

        :return: installed sources.
        """

        return self.plugins_installer.install()

    def load_tools(self) -> dict[str, list[str]]:
        """
        Load the tools of the horey packages and the external plugins.

        :return:
        """

        return self.loader.load()

    @property
    def transport_security(self) -> TransportSecuritySettings:
        """
        DNS rebinding protection. Enabled explicitly: in a container the server binds 0.0.0.0,
        where the SDK does not enable it by itself.

        :return:
        """

        allowed_hosts = self.configuration.allowed_hosts
        allowed_origins = [f"http://{host}" for host in allowed_hosts]
        if self.configuration.public_url:
            allowed_origins.append(self.configuration.public_url)
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )

    def run(self) -> None:
        """
        Install the plugins, load the tools and serve streamable HTTP.

        :return:
        """

        self.install_plugins()
        self.load_tools()
        if self.oauth_provider:
            logging.getLogger("uvicorn.access").addFilter(
                CallbackQueryRedactingFilter([self.oauth_provider.CALLBACK_PATH]))
        logger.info(f"Serving MCP on http://{self.configuration.host}:{self.configuration.port}"
                    f"{self.configuration.streamable_http_path}")
        self.mcp_server.run(
            transport="streamable-http",
            host=self.configuration.host,
            port=self.configuration.port,
            streamable_http_path=self.configuration.streamable_http_path,
            transport_security=self.transport_security,
        )


def main() -> None:
    """
    Entry point. Configuration: --configuration_file_path, then HOREY_MCP_* environment variables.

    :return:
    """

    parser = argparse.ArgumentParser(description="Horey MCP server")
    parser.add_argument("--configuration_file_path", type=str, required=False)
    arguments = parser.parse_args()

    configuration = MCPServerConfigurationPolicy()
    if arguments.configuration_file_path:
        configuration.configuration_file_full_path = arguments.configuration_file_path
        configuration.init_from_file()
    configuration.init_from_environ()

    HoreyMCPServer(configuration).run()


if __name__ == "__main__":
    main()
