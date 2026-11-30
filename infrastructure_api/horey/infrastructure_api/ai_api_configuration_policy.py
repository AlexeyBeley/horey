"""
AI API config

"""

from horey.configuration_policy.configuration_policy import ConfigurationPolicy

# pylint: disable= missing-function-docstring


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
