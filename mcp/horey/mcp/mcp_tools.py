"""
MCP tools of the horey.mcp package itself. Loaded like any other horey package's mcp_tools.
"""

import importlib.util
import re
import tempfile
from pathlib import Path
from typing import Any

from horey.mcp.mcp_tools_registry import MCPToolsRegistry


def register_mcp_tools(registry: MCPToolsRegistry) -> None:
    """
    Register the tools.

    :param registry: horey.mcp.mcp_tools_registry.MCPToolsRegistry
    :return:
    """

    @registry.tool(read_only=True)
    def list_packages() -> dict[str, list[str]]:
        """List the horey packages and external plugins loaded into this MCP server and the tools each one exposes."""
        return dict(registry.loaded_packages)

    # horey.infrastructure_api is not a horey.mcp dependency: the tool exists when it is installed,
    # e.g. HOREY_MCP_PACKAGES="infrastructure_api".
    if importlib.util.find_spec("horey.infrastructure_api") is not None:
        register_download_config_from_aws_secrets(registry)


def strip_configuration_prefix(name: str, package_names: list[str]) -> str:
    """
    Drop the prefix before <package_name>_configuration, e.g. org_horey_jenkins_api_configuration_dev.json ->
    jenkins_api_configuration_dev.json. The prefix ends with "_". Several packages match (e.g. "api" and
    "jenkins_api") - the longest package name wins. No package matches - the name is returned as is.

    :param name: file name.
    :param package_names: e.g. ["jenkins_api", "github_api"]
    :return:
    """

    extensions = "|".join(re.escape(extension) for extension in MCPToolsRegistry.CONFIGURATION_FILE_EXTENSIONS)
    for package_name in sorted(package_names, key=len, reverse=True):
        match = re.search(rf"(?:^|_)({re.escape(package_name)}_configuration(?:_[^/]*)?(?:{extensions}))$", name)
        if match:
            return match.group(1)
    return name


def register_download_config_from_aws_secrets(registry: MCPToolsRegistry) -> None:
    """
    Register download_config_from_aws_secrets.

    :param registry:
    :return:
    """

    # pylint: disable= import-outside-toplevel
    from horey.infrastructure_api.environment_api_configuration_policy import EnvironmentAPIConfigurationPolicy
    from horey.infrastructure_api.infrastructure_api import InfrastructureAPI
    from horey.infrastructure_api.secrets_api import SecretsAPI
    from horey.infrastructure_api.secrets_api_configuration_policy import SecretsAPIConfigurationPolicy

    def secrets_api(region: str) -> SecretsAPI:
        environment_api_configuration = EnvironmentAPIConfigurationPolicy()
        environment_api_configuration.region = region
        environment_api_configuration.data_directory_path = Path(tempfile.gettempdir()) / "horey_mcp"
        # Own AWSAccount: does not touch the process wide one the packages' tools may use.
        environment_api = InfrastructureAPI.get_isolated_environment_api(environment_api_configuration,
                                                                         f"mcp_secrets_{region}")
        secrets_api_configuration = SecretsAPIConfigurationPolicy()
        secrets_api_configuration.region = region
        return SecretsAPI(secrets_api_configuration, environment_api)

    @registry.tool(destructive=True, idempotent=True)
    def download_config_from_aws_secrets(secret_name: str, region: str, file_name: str | None = None,
                                         overwrite: bool = False) -> dict[str, Any]:
        """
        Download a configuration file from an AWS Secrets Manager secret string into the MCP server configurations
        directory, readable by its owner only (0600). The value is not returned.
        file_name: <package_name>_configuration[_<suffix>].py|json to be used by the package tools, e.g.
        jenkins_api_configuration_dev.json. Default: the last segment of secret_name without the prefix before
        <package_name>_configuration of a loaded package, e.g. secret org_horey_jenkins_api_configuration.json
        is saved as jenkins_api_configuration.json.
        An existing file is replaced only with overwrite; the package tools that already used it keep the old values
        until the server restarts. AWS credentials: the server environment (variables, profile or role).
        """
        if registry.configurations_dir_path is None:
            raise ValueError("The MCP server has no configurations directory")

        name = file_name or strip_configuration_prefix(secret_name.rstrip("/").rsplit("/", 1)[-1],
                                                       list(registry.loaded_packages))
        if not name or Path(name).name != name or name in (".", "..") or name.startswith("."):
            raise ValueError(f"File name expected, not a path: {name!r}")

        file_path = (registry.configurations_dir_path / name).absolute()
        if file_path.exists() and not overwrite:
            raise FileExistsError(f"{name} exists in the configurations directory, pass overwrite=True to replace it")

        secrets_api(region).download_secret_file(secret_name, file_path, overwrite=overwrite)
        return {"secret_name": secret_name, "region": region, "file_name": name, "file_path": str(file_path),
                "size_bytes": file_path.stat().st_size}
