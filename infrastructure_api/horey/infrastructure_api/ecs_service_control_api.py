"""
Changes to running ECS services, e.g. scaling a crash-looping service to 0. Not read-only: the IAM role needs
ecs:UpdateService (not in the read-only inspection policy) besides the inspection actions used to read the service.
"""

from typing import Any

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.infrastructure_api.ecs_inspection_api import ECSInspectionAPI


# pylint: disable= too-few-public-methods
class ECSServiceControlAPI:
    """
    ECS service desired count.
    """

    MAX_DESIRED_COUNT = 1000

    def __init__(self, environment_api: Any) -> None:
        """

        :param environment_api: EnvironmentAPI - its AWS account and region are used.
        """

        self.environment_api = environment_api
        self.inspection = ECSInspectionAPI(environment_api)

    def set_desired_count(self, cluster_name: str, service_name: str, desired_count: int) -> dict[str, Any]:
        """
        Set the service desired count, nothing else. The Application Auto Scaling target of the service, when any, is
        read first: its MinCapacity / MaxCapacity bring the count back on the next scaling activity.

        :param cluster_name: name or ARN
        :param service_name: name or ARN
        :param desired_count: 0 - MAX_DESIRED_COUNT
        :return: {"cluster_name", "service_name", "previous_desired_count", "desired_count", "running_count",
            "pending_count", "scalable_target", "warning"}
        """

        if not isinstance(desired_count, int) or not 0 <= desired_count <= self.MAX_DESIRED_COUNT:
            raise ValueError(f"desired_count must be an integer 0-{self.MAX_DESIRED_COUNT}: {desired_count}")
        service = self.inspection.get_service(cluster_name, service_name, events_limit=0)
        cluster_short_name = self.inspection.arn_name(service["clusterArn"])
        warning = None
        scalable_target = None
        try:
            resource_id = f"service/{cluster_short_name}/{service['serviceName']}"
            autoscaling_client = self.environment_api.aws_api.application_autoscaling_client
            targets = list(autoscaling_client.yield_describe_scalable_targets_raw(
                self.environment_api.region, {"ServiceNamespace": "ecs", "ResourceIds": [resource_id]}))
        except AWSAPIError as error_inst:
            targets = []
            warning = f"Application Auto Scaling not checked: {error_inst}"
        if targets:
            scalable_target = {"min_capacity": targets[0].get("MinCapacity"),
                               "max_capacity": targets[0].get("MaxCapacity"),
                               "suspended_state": targets[0].get("SuspendedState")}
            if not scalable_target["min_capacity"] <= desired_count <= scalable_target["max_capacity"]:
                warning = (f"Application Auto Scaling capacity is {scalable_target['min_capacity']}-"
                           f"{scalable_target['max_capacity']}: it will move the desired count back into that range")

        response = self.environment_api.aws_api.ecs_client.update_service_desired_count_raw(
            self.environment_api.region, service["clusterArn"], service["serviceName"], desired_count)
        updated = response.get("service", {})
        return {"cluster_name": cluster_short_name, "service_name": service["serviceName"],
                "previous_desired_count": service.get("desiredCount"),
                "desired_count": updated.get("desiredCount", desired_count),
                "running_count": updated.get("runningCount"), "pending_count": updated.get("pendingCount"),
                "scalable_target": scalable_target, "warning": warning}
