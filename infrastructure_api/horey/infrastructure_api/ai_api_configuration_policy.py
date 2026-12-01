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
