"""
MCP tools of horey.infrastructure_api ECSServiceControlAPI: changes to running ECS services. Not read-only: annotated
destructive, so MCP clients ask for approval before each call.
"""

from typing import Any

from horey.infrastructure_api.ecs_service_control_api import ECSServiceControlAPI
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


class ECSServiceControlAPIMCPTools(BaseMCPTools):
    """
    ECSServiceControlAPI tools.
    """

    def ecs_control(self, configuration_name: str | None) -> ECSServiceControlAPI:
        """
        ECSServiceControlAPI of the configuration environment.
        """

        return ECSServiceControlAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(destructive=True, idempotent=True)
        def ecs_set_desired_count(cluster_name: str, service_name: str, desired_count: int,
                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            CHANGES the service: set an ECS service desired task count (0-1000), nothing else, e.g. 0 to stop a crash
            loop. Running tasks above the new count are stopped. Returns the previous and new desired count, running
            and pending counts, and the Application Auto Scaling target of the service with a warning when its
            capacity range would move the count back. Needs ecs:UpdateService.
            """
            return self.ecs_control(configuration_name).set_desired_count(cluster_name, service_name, desired_count)
