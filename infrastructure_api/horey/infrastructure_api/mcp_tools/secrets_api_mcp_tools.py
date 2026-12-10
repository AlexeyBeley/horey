"""
MCP tools of horey.infrastructure_api SecretsAPI: AWS Secrets Manager secrets, read in the configuration
secrets_manager_region (default: region).
"""

from pathlib import Path
from typing import Any

from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.secrets_api import SecretsAPI
from horey.infrastructure_api.secrets_api_configuration_policy import SecretsAPIConfigurationPolicy


class SecretsAPIMCPTools(BaseMCPTools):
    """
    SecretsAPI tools.
    """

    def secrets_api(self, configuration_name: str | None, region: str | None) -> SecretsAPI:
        """
        SecretsAPI of the configuration environment, reading in region (default: the secrets region).
        """

        api = self.environment_api(configuration_name)
        secrets_api_configuration = SecretsAPIConfigurationPolicy()
        secrets_api_configuration.region = region or api.configuration.secrets_manager_region
        return SecretsAPI(secrets_api_configuration, api)

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def get_secret(secret_name: str, region: str | None = None,
                       configuration_name: str | None = None) -> dict[str, Any]:
            """
            Read an AWS Secrets Manager secret string. The value is returned in the result, i.e. it becomes part of
            the conversation: use download_secret_file when the value only has to reach a file.
            region: default - the environment secrets region.
            """
            api = self.secrets_api(configuration_name, region)
            return {"secret_name": secret_name, "region": api.region.region_mark, "value": api.get_secret(secret_name)}

        @self.registry.tool(destructive=True)
        def download_secret_file(secret_name: str, file_path: str, overwrite: bool = False, region: str | None = None,
                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            Download an AWS Secrets Manager secret string to a file, readable by its owner only (0600).
            The value is not returned. file_path: absolute, on the host running the MCP server (inside the container
            when the server runs in docker). Missing directories are created. An existing file is replaced only with
            overwrite. region: default - the environment secrets region.
            """
            destination = Path(file_path).expanduser()
            if not destination.is_absolute():
                raise ValueError(f"Absolute file path expected: {file_path}")
            if destination.exists() and not overwrite:
                raise FileExistsError(f"{destination} exists, pass overwrite=True to replace it")

            api = self.secrets_api(configuration_name, region)
            api.download_secret_file(secret_name, destination, overwrite=overwrite)
            return {"secret_name": secret_name, "region": api.region.region_mark, "file_path": str(destination),
                    "size_bytes": destination.stat().st_size}
