"""
MCP tools of horey.infrastructure_api SecretsInspectionAPI: Secrets Manager secret metadata, never values.
"""

from typing import Any

from horey.infrastructure_api.mcp_tools.aws_format import to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.secrets_inspection_api import SecretsInspectionAPI


class SecretsInspectionAPIMCPTools(BaseMCPTools):
    """
    SecretsInspectionAPI tools.
    """

    def secrets(self, configuration_name: str | None) -> SecretsInspectionAPI:
        """
        SecretsInspectionAPI of the configuration environment.
        """

        return SecretsInspectionAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def secretsmanager_describe_secret(secret_name: str, region: str | None = None,
                                           configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe a Secrets Manager secret without its value: ARN, name, description, created / last changed /
            last accessed (day precision) / last rotated / deleted dates, rotation settings, KMS key, version ids with
            their stages (AWSCURRENT, AWSPREVIOUS, AWSPENDING), replication status, tags.
            region: default - the environment secrets region.
            """
            api = self.secrets(configuration_name)
            return to_snake(api.describe_secret(
                secret_name, region=region or api.environment_api.configuration.secrets_manager_region))
