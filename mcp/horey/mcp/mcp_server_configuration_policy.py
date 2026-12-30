"""
MCP server configuration policy
"""

import re

from horey.configuration_policy.configuration_policy import ConfigurationPolicy

#pylint: disable= missing-function-docstring, too-many-instance-attributes, too-many-public-methods

AUTH_PROVIDERS = ("google", "okta")
# The Okta scopes the MCP server requests: openid for the ID token, groups for the groups claim,
# offline_access for the Okta refresh token, which every horey token refresh uses to re-check the groups.
DEFAULT_OKTA_SCOPES = ("openid", "email", "profile", "groups", "offline_access")
REQUIRED_OKTA_SCOPES = ("openid", "groups")


class MCPServerConfigurationPolicy(ConfigurationPolicy):
    """
    Main class.

    Environment variables are prefixed with HOREY_MCP_, e.g. HOREY_MCP_PORT=8080,
    HOREY_MCP_PACKAGES=jenkins_api,github_api.
    """

    ENVIRON_ATTRIBUTE_PREFIX: str = "horey_mcp_"

    def __init__(self) -> None:
        super().__init__()
        self._server_name: str = "horey"
        self._host: str = "127.0.0.1"
        self._port: int = 8080
        self._streamable_http_path: str = "/mcp"
        self._configurations_dir_path: str = "/opt/horey/mcp/configurations"
        self._packages: list[str] | None = None
        self._plugin_sources: list[str] | None = None
        self._allowed_hosts: list[str] = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
        self._public_url: str | None = None
        self._google_oauth_client_id: str | None = None
        self._google_oauth_client_secret: str | None = None
        self._google_oauth_allowed_emails: list[str] | None = None
        self._google_oauth_allowed_domains: list[str] | None = None
        self._google_oauth_open_bao_secret_path: str | None = None
        self._auth_provider: str | None = None
        self._okta_issuer: str | None = None
        self._okta_client_id: str | None = None
        self._okta_client_secret: str | None = None
        self._okta_allowed_groups: list[str] | None = None
        self._okta_scopes: list[str] = list(DEFAULT_OKTA_SCOPES)
        self._okta_required_amr: list[str] | None = None
        self._open_bao_address: str = "http://127.0.0.1:8200"
        self._open_bao_token: str | None = None
        self._open_bao_kv_mount: str = "secret"
        self._access_token_ttl_seconds: int = 3600
        self._refresh_token_ttl_seconds: int = 30 * 24 * 3600

    @property
    def server_name(self) -> str:
        return self._server_name

    @server_name.setter
    def server_name(self, value: str) -> None:
        self._server_name = value

    @property
    def host(self) -> str:
        return self._host

    @host.setter
    def host(self, value: str) -> None:
        self._host = value

    @property
    def port(self) -> int:
        return self._port

    @port.setter
    def port(self, value: int | str) -> None:
        self._port = int(value)

    @property
    def streamable_http_path(self) -> str:
        return self._streamable_http_path

    @streamable_http_path.setter
    def streamable_http_path(self, value: str) -> None:
        self._streamable_http_path = value

    @property
    def configurations_dir_path(self) -> str:
        """
        Directory holding the horey packages' configuration files,
        named <package_name>_configuration.py or <package_name>_configuration.json.

        :return:
        """

        return self._configurations_dir_path

    @configurations_dir_path.setter
    def configurations_dir_path(self, value: str) -> None:
        self._configurations_dir_path = value

    @property
    def packages(self) -> list[str] | None:
        """
        Horey packages to load the tools from, e.g. ["jenkins_api", "github_api"].
        None - every installed horey package exposing tools.

        :return:
        """

        return self._packages

    @packages.setter
    def packages(self, value: list[str] | str | None) -> None:
        # Empty (e.g. HOREY_MCP_PACKAGES="") means all packages.
        self._packages = self._to_list(value) or None

    @property
    def plugin_sources(self) -> list[str] | None:
        """
        External MCP plugins installed with uv on server start: anything "uv pip install" accepts,
        e.g. ["/opt/horey/mcp/plugins/plugin-horey", "git+https://horey.com/org-horey/repo-horey.git"].
        None - nothing is installed. Plugins already installed in the environment are loaded anyway.

        :return:
        """

        return self._plugin_sources

    @plugin_sources.setter
    def plugin_sources(self, value: list[str] | str | None) -> None:
        self._plugin_sources = self._to_list(value) or None

    @property
    def allowed_hosts(self) -> list[str]:
        """
        Host header values accepted by the server (DNS rebinding protection).

        :return:
        """

        return self._allowed_hosts

    @allowed_hosts.setter
    def allowed_hosts(self, value: list[str] | str) -> None:
        self._allowed_hosts = self._to_list(value) or []

    @property
    def public_url(self) -> str | None:
        """
        URL the clients reach the server by, without the MCP path, port included when not the default,
        e.g. https://mcp.horey.com or https://mcp.horey.com:1443. The OAuth issuer, the Google redirect URI is
        <public_url>/oauth/google/callback, the Okta one <public_url>/oauth/okta/callback.

        :return:
        """

        return self._public_url

    @public_url.setter
    def public_url(self, value: str | None) -> None:
        self._public_url = value.rstrip("/") if value else None

    @property
    def google_oauth_client_id(self) -> str | None:
        """
        Google OAuth client ID (web application). Set - the server requires Google OAuth.

        :return:
        """

        return self._google_oauth_client_id

    @google_oauth_client_id.setter
    def google_oauth_client_id(self, value: str | None) -> None:
        self._google_oauth_client_id = value or None

    @property
    def google_oauth_client_secret(self) -> str | None:
        return self._google_oauth_client_secret

    @google_oauth_client_secret.setter
    def google_oauth_client_secret(self, value: str | None) -> None:
        self._google_oauth_client_secret = value or None

    @property
    def google_oauth_allowed_emails(self) -> list[str] | None:
        """
        Google accounts allowed to use the server, e.g. ["user-horey@horey.com"].

        :return:
        """

        return self._google_oauth_allowed_emails

    @google_oauth_allowed_emails.setter
    def google_oauth_allowed_emails(self, value: list[str] | str | None) -> None:
        self._google_oauth_allowed_emails = self._to_list(value) or None

    @property
    def google_oauth_allowed_domains(self) -> list[str] | None:
        """
        Google Workspace domains whose accounts are allowed to use the server, e.g. ["horey.com"].

        :return:
        """

        return self._google_oauth_allowed_domains

    @google_oauth_allowed_domains.setter
    def google_oauth_allowed_domains(self, value: list[str] | str | None) -> None:
        self._google_oauth_allowed_domains = self._to_list(value) or None

    @property
    def google_oauth_open_bao_secret_path(self) -> str | None:
        """
        OpenBao KV v2 path of the Google OAuth client JSON (as downloaded from the Google Cloud console),
        e.g. "project_horey". Set - google_oauth_client_id and google_oauth_client_secret are read from it.

        :return:
        """

        return self._google_oauth_open_bao_secret_path

    @google_oauth_open_bao_secret_path.setter
    def google_oauth_open_bao_secret_path(self, value: str | None) -> None:
        self._google_oauth_open_bao_secret_path = value or None

    @property
    def auth_provider(self) -> str | None:
        """
        The OAuth provider the MCP clients log in with: None, "google" or "okta".
        Not set - derived by resolve_auth_provider from the configured client ids.

        :return:
        """

        return self._auth_provider

    @auth_provider.setter
    def auth_provider(self, value: str | None) -> None:
        if value is None or (isinstance(value, str) and not value.strip()):
            self._auth_provider = None
            return
        if not isinstance(value, str) or value.strip().lower() not in AUTH_PROVIDERS:
            raise ValueError(f"auth_provider must be one of {list(AUTH_PROVIDERS)} or empty, received: {value!r}")
        self._auth_provider = value.strip().lower()

    def resolve_auth_provider(self) -> str | None:
        """
        The OAuth provider: auth_provider, or derived from the configuration: "google" when google_oauth_client_id
        or google_oauth_open_bao_secret_path is set, "okta" when okta_client_id is set.
        Call it after the Google client was loaded from OpenBao: that fills google_oauth_client_id late.

        :return: None - no authentication. Raises ValueError when both providers are configured.
        """

        google = bool(self.google_oauth_client_id or self.google_oauth_open_bao_secret_path)
        okta = bool(self.okta_client_id)
        if google and okta:
            raise ValueError("Both Google and Okta OAuth are configured: configure one auth provider")

        if self.auth_provider == "google" and not self.google_oauth_client_id:
            raise ValueError("google_oauth_client_id must be set when auth_provider is google")
        if self.auth_provider == "okta" and not okta:
            raise ValueError("okta_client_id must be set when auth_provider is okta")
        if self.auth_provider:
            return self.auth_provider

        if google:
            return "google"
        if okta:
            return "okta"
        return None

    @property
    def okta_issuer(self) -> str | None:
        """
        Okta authorization server issuer: the org URL for the org authorization server, e.g.
        https://org-horey.okta.com. The groups claim is in the ID token.

        :return:
        """

        return self._okta_issuer

    @okta_issuer.setter
    def okta_issuer(self, value: str | None) -> None:
        self._okta_issuer = value.strip().rstrip("/") if value and value.strip() else None

    @property
    def okta_client_id(self) -> str | None:
        """
        Client ID of the Okta OIDC web app. Set - the server requires Okta login.

        :return:
        """

        return self._okta_client_id

    @okta_client_id.setter
    def okta_client_id(self, value: str | None) -> None:
        self._okta_client_id = value or None

    @property
    def okta_client_secret(self) -> str | None:
        """
        Client secret of the Okta OIDC web app (HOREY_MCP_OKTA_CLIENT_SECRET). A secret: never logged.

        :return:
        """

        return self._okta_client_secret

    @okta_client_secret.setter
    def okta_client_secret(self, value: str | None) -> None:
        self._okta_client_secret = value or None

    @property
    def okta_allowed_groups(self) -> list[str] | None:
        """
        Okta groups whose members may use the server: exact, case-sensitive group names of the ID token groups
        claim, e.g. ["group-horey", "group-horey-admins"]. Required with Okta.

        :return:
        """

        return self._okta_allowed_groups

    @okta_allowed_groups.setter
    def okta_allowed_groups(self, value: list[str] | str | None) -> None:
        groups = self._to_list(value) or None
        for group in groups or []:
            if not isinstance(group, str) or not group or "," in group:
                raise ValueError("okta_allowed_groups entries must be non empty group names without ',': "
                                 "HOREY_MCP_OKTA_ALLOWED_GROUPS is comma separated")
        self._okta_allowed_groups = groups

    @property
    def okta_scopes(self) -> list[str]:
        """
        Scopes requested from Okta. Default: openid, email, profile, groups, offline_access. openid and groups are
        required, offline_access gives the Okta refresh token: without it the clients get no horey refresh token.

        :return:
        """

        return self._okta_scopes

    @okta_scopes.setter
    def okta_scopes(self, value: list[str] | str | None) -> None:
        if isinstance(value, str):
            value = re.split(r"[\s,]+", value.strip())
        scopes = [scope.strip() for scope in value or [] if isinstance(scope, str) and scope.strip()]
        if not scopes:
            self._okta_scopes = list(DEFAULT_OKTA_SCOPES)
            return
        missing = [scope for scope in REQUIRED_OKTA_SCOPES if scope not in scopes]
        if missing:
            raise ValueError(f"okta_scopes must contain {', '.join(REQUIRED_OKTA_SCOPES)}, missing: {', '.join(missing)}")
        self._okta_scopes = scopes

    @property
    def okta_required_amr(self) -> list[str] | None:
        """
        Optional: the Okta ID token amr claim must contain at least one of these values, e.g. ["mfa"].
        MFA is enforced by the Okta sign-on policy, this is a second check. Default: None.

        :return:
        """

        return self._okta_required_amr

    @okta_required_amr.setter
    def okta_required_amr(self, value: list[str] | str | None) -> None:
        self._okta_required_amr = self._to_list(value) or None

    @property
    def open_bao_address(self) -> str:
        """
        OpenBao API address, e.g. http://127.0.0.1:8200, or http://host.docker.internal:8200 from a container.

        :return:
        """

        return self._open_bao_address

    @open_bao_address.setter
    def open_bao_address(self, value: str) -> None:
        self._open_bao_address = value

    @property
    def open_bao_token(self) -> str | None:
        """
        OpenBao token with a read only policy on google_oauth_open_bao_secret_path.

        :return:
        """

        return self._open_bao_token

    @open_bao_token.setter
    def open_bao_token(self, value: str | None) -> None:
        self._open_bao_token = value or None

    @property
    def open_bao_kv_mount(self) -> str:
        return self._open_bao_kv_mount

    @open_bao_kv_mount.setter
    def open_bao_kv_mount(self, value: str) -> None:
        self._open_bao_kv_mount = value

    @property
    def access_token_ttl_seconds(self) -> int:
        return self._access_token_ttl_seconds

    @access_token_ttl_seconds.setter
    def access_token_ttl_seconds(self, value: int | str) -> None:
        self._access_token_ttl_seconds = int(value)

    @property
    def refresh_token_ttl_seconds(self) -> int:
        return self._refresh_token_ttl_seconds

    @refresh_token_ttl_seconds.setter
    def refresh_token_ttl_seconds(self, value: int | str) -> None:
        self._refresh_token_ttl_seconds = int(value)

    @staticmethod
    def _to_list(value: list[str] | str | None) -> list[str] | None:
        """
        Lists can come from environment variables as comma separated strings.

        :param value:
        :return:
        """

        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value
