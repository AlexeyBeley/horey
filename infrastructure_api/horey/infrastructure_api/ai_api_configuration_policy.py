"""
AI API config

"""

from horey.configuration_policy.configuration_policy import ConfigurationPolicy

# pylint: disable= missing-function-docstring, too-many-instance-attributes


def to_list(value, name):
    """
    A list setting: a list, or a comma separated string. Entries are stripped, empty ones dropped.

    :param value:
    :param name: the setting, for the error message.
    :return: None for no entries.
    """

    if value is None:
        return None
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be a list or a comma separated string, received type: {type(value).__name__}")
    items = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{name} entries must be strings, received type: {type(item).__name__}")
        if "," in item:
            raise ValueError(f"{name} entries must not contain ',': the MCP server environment variable is comma "
                             f"separated, received: {item!r}")
        if item.strip():
            items.append(item.strip())
    return items or None


class AIAPIConfigurationPolicy(ConfigurationPolicy):
    """
    Main class

    """

    def __init__(self):
        super().__init__()
        self._mcp_service_name = "mcp"
        self._mcp_packages = None
        self._mcp_plugin_scripts_dir_path = None
        self._mcp_efs_security_group_name = None
        self._mcp_efs_access_point_name = None
        self._mcp_efs_file_system_name = None
        self._mcp_google_oauth_client_id = None
        self._mcp_google_oauth_client_secret_name = None
        self._mcp_google_oauth_allowed_emails = None
        self._mcp_google_oauth_allowed_domains = None
        self._mcp_public_url = None
        self._mcp_okta_issuer = None
        self._mcp_okta_client_id = None
        self._mcp_okta_client_secret_name = None
        self._mcp_okta_allowed_groups = None
        self._mcp_okta_required_amr = None

    @property
    def mcp_service_name(self):
        """
        ECS service name, also the ECR repository, log group, task definition and roles name slug.

        :return:
        """

        return self._mcp_service_name

    @mcp_service_name.setter
    def mcp_service_name(self, value):
        self._mcp_service_name = value

    @property
    def mcp_packages(self):
        """
        Horey packages installed into the MCP server image, whose tools it serves, e.g. ["infrastructure_api"].

        :return:
        """

        self.check_defined()
        return self._mcp_packages

    @mcp_packages.setter
    def mcp_packages(self, value):
        if isinstance(value, str):
            value = [item.strip() for item in value.split(",") if item.strip()]
        self._mcp_packages = value

    @property
    def mcp_plugin_scripts_dir_path(self):
        """
        Optional directory of *.sh scripts installing external MCP plugins into the image (see horey.mcp README).
        None - no plugins.

        :return:
        """

        return self._mcp_plugin_scripts_dir_path

    @mcp_plugin_scripts_dir_path.setter
    def mcp_plugin_scripts_dir_path(self, value):
        self._mcp_plugin_scripts_dir_path = value

    @property
    def mcp_efs_security_group_name(self):
        self.check_defined()
        return self._mcp_efs_security_group_name

    @mcp_efs_security_group_name.setter
    def mcp_efs_security_group_name(self, value):
        self._mcp_efs_security_group_name = value

    @property
    def mcp_efs_access_point_name(self):
        self.check_defined()
        return self._mcp_efs_access_point_name

    @mcp_efs_access_point_name.setter
    def mcp_efs_access_point_name(self, value):
        self._mcp_efs_access_point_name = value

    @property
    def mcp_efs_file_system_name(self):
        self.check_defined()
        return self._mcp_efs_file_system_name

    @mcp_efs_file_system_name.setter
    def mcp_efs_file_system_name(self, value):
        self._mcp_efs_file_system_name = value

    @property
    def mcp_google_oauth_client_id(self):
        """
        Google OAuth client ID (web application, redirect URI https://<dns address>/oauth/google/callback).
        Set - the MCP server requires Google login. None - no authentication.

        :return:
        """
        return self._mcp_google_oauth_client_id

    @mcp_google_oauth_client_id.setter
    def mcp_google_oauth_client_id(self, value):
        self._mcp_google_oauth_client_id = value

    @property
    def mcp_google_oauth_client_secret_name(self):
        """
        Secrets Manager secret holding the Google OAuth client secret (plain string), in the environment region.
        Injected by ECS into the container, the execution role is allowed to read it.

        :return:
        """
        return self._mcp_google_oauth_client_secret_name

    @mcp_google_oauth_client_secret_name.setter
    def mcp_google_oauth_client_secret_name(self, value):
        self._mcp_google_oauth_client_secret_name = value

    @property
    def mcp_google_oauth_allowed_emails(self):
        """
        Google accounts allowed to use the MCP server, e.g. ["user-horey@horey.com"].

        :return:
        """
        return self._mcp_google_oauth_allowed_emails

    @mcp_google_oauth_allowed_emails.setter
    def mcp_google_oauth_allowed_emails(self, value):
        self._mcp_google_oauth_allowed_emails = value

    @property
    def mcp_google_oauth_allowed_domains(self):
        """
        Google Workspace domains allowed to use the MCP server, e.g. ["horey.com"].

        :return:
        """
        return self._mcp_google_oauth_allowed_domains

    @mcp_google_oauth_allowed_domains.setter
    def mcp_google_oauth_allowed_domains(self, value):
        self._mcp_google_oauth_allowed_domains = value

    @property
    def mcp_public_url(self):
        """
        The URL the MCP clients and the browser reach the server by, without the MCP path, port included when not 443,
        e.g. "https://mcp.horey.com:1443" when the clients connect through a forwarder. The OAuth issuer and the base
        of the Okta / Google redirect URI. None - "https://<dns address>".

        :return:
        """
        return self._mcp_public_url

    @mcp_public_url.setter
    def mcp_public_url(self, value):
        self._mcp_public_url = value or None

    @property
    def mcp_okta_issuer(self):
        """
        Okta authorization server issuer: the org URL for the org authorization server, e.g.
        "https://org-horey.okta.com".

        :return:
        """
        return self._mcp_okta_issuer

    @mcp_okta_issuer.setter
    def mcp_okta_issuer(self, value):
        self._mcp_okta_issuer = value or None

    @property
    def mcp_okta_client_id(self):
        """
        Client ID of the Okta OIDC web app (redirect URI <public url>/oauth/okta/callback).
        Set - the MCP server requires Okta login. None - no Okta login.

        :return:
        """
        return self._mcp_okta_client_id

    @mcp_okta_client_id.setter
    def mcp_okta_client_id(self, value):
        self._mcp_okta_client_id = value or None

    @property
    def mcp_okta_client_secret_name(self):
        """
        Secrets Manager secret holding the Okta client secret (plain string), in the environment region.
        Injected by ECS into the container, the execution role is allowed to read it.

        :return:
        """
        return self._mcp_okta_client_secret_name

    @mcp_okta_client_secret_name.setter
    def mcp_okta_client_secret_name(self, value):
        self._mcp_okta_client_secret_name = value or None

    @property
    def mcp_okta_allowed_groups(self):
        """
        Okta groups whose members may use the MCP server: exact group names, e.g. ["group-horey"]. A comma separated
        string is accepted, a name can't contain ",".

        :return:
        """
        return self._mcp_okta_allowed_groups

    @mcp_okta_allowed_groups.setter
    def mcp_okta_allowed_groups(self, value):
        self._mcp_okta_allowed_groups = to_list(value, "mcp_okta_allowed_groups")

    @property
    def mcp_okta_required_amr(self):
        """
        Optional: the Okta ID token amr claim must contain one of these values, e.g. ["mfa"].

        :return:
        """
        return self._mcp_okta_required_amr

    @mcp_okta_required_amr.setter
    def mcp_okta_required_amr(self, value):
        self._mcp_okta_required_amr = to_list(value, "mcp_okta_required_amr")
