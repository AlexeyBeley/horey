"""
Read-only inspection of ECS: services, tasks, task definitions (secret values never returned), container instances,
capacity providers and Application Auto Scaling.
"""

from typing import Any

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.infrastructure_api.inspection_api import InspectionAPI


class ECSInspectionAPI(InspectionAPI):
    """
    ECS services and tasks.
    """

    AWS_OPERATIONS = {
        "ecs": {"list_services": "ecs:ListServices",
                "describe_services": "ecs:DescribeServices",
                "list_tasks": "ecs:ListTasks",
                "describe_tasks": "ecs:DescribeTasks",
                "describe_task_definition": "ecs:DescribeTaskDefinition",
                "list_container_instances": "ecs:ListContainerInstances",
                "describe_container_instances": "ecs:DescribeContainerInstances",
                "describe_capacity_providers": "ecs:DescribeCapacityProviders"},
        "ec2": {"describe_network_interfaces": "ec2:DescribeNetworkInterfaces"},
        "application-autoscaling": {
            "describe_scalable_targets": "application-autoscaling:DescribeScalableTargets",
            "describe_scaling_policies": "application-autoscaling:DescribeScalingPolicies",
            "describe_scaling_activities": "application-autoscaling:DescribeScalingActivities"},
    }

    DESCRIBE_SERVICES_MAX = 10
    DESCRIBE_TASKS_MAX = 100

    @staticmethod
    def arn_name(arn: str) -> str:
        """
        Last part of an ECS ARN.
        """

        return arn.rsplit("/", 1)[-1]

    def describe_services(self, cluster_name: str, services: list[str]) -> list[dict[str, Any]]:
        """
        Services by name or ARN, in chunks.

        :param cluster_name:
        :param services:
        :return: DescribeServices items
        :raises AWSAPIError: ServiceNotFoundException when a service is missing
        """

        ret = []
        for chunk in self.chunks(services, self.DESCRIBE_SERVICES_MAX):
            response = self.aws_api.ecs_client.describe_services_raw(self.region, {"cluster": cluster_name,
                                                                                   "services": chunk})
            failures = response.get("failures", [])
            if failures:
                raise AWSAPIError("ecs", "DescribeServices", "ServiceNotFoundException",
                                  f"Cluster {cluster_name}: " + ", ".join(
                                      f"{self.arn_name(failure.get('arn', ''))}: {failure.get('reason')} "
                                      f"{failure.get('detail', '')}".strip() for failure in failures))
            ret += response.get("services", [])
        return ret

    def list_services(self, cluster_name: str, name_contains: str = "",
                      limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Services of a cluster.

        :param cluster_name: name or ARN
        :param name_contains: case-insensitive service name substring
        :param limit:
        :return: DescribeServices items, truncated
        """

        arns, truncated = self.take(self.aws_api.ecs_client.yield_list_services_raw(self.region,
                                                                                    {"cluster": cluster_name}),
                                    self.clamp_limit(limit),
                                    predicate=lambda arn: self.contains(self.arn_name(arn), name_contains))
        services = self.describe_services(cluster_name, arns)
        return sorted(services, key=lambda service: service["serviceName"]), truncated

    def get_service(self, cluster_name: str, service_name: str, events_limit: int = 10) -> dict[str, Any]:
        """
        One service with its latest events.

        :param cluster_name:
        :param service_name: name or ARN
        :param events_limit: newest events kept, 0 - none
        :return: DescribeServices item, "events" cut, "eventsTotal" added
        """

        service = self.describe_services(cluster_name, [service_name])[0]
        events = service.get("events", [])
        service["eventsTotal"] = len(events)
        service["events"] = sorted(events, key=lambda event: event["createdAt"], reverse=True)[:max(0, events_limit)]
        return service

    def get_network_interfaces(self, eni_ids: list[str]) -> dict[str, dict[str, Any]]:
        """
        Network interfaces by id; deleted ones (stopped tasks) are missing from the result instead of failing.

        :param eni_ids:
        :return: {eni id: DescribeNetworkInterfaces item}
        """

        interfaces: dict[str, dict[str, Any]] = {}
        for chunk in self.chunks(sorted(set(eni_ids)), 200):
            items = self.aws_api.ec2_client.yield_describe_network_interfaces_raw(
                self.region, {"Filters": [{"Name": "network-interface-id", "Values": chunk}]})
            interfaces.update({item["NetworkInterfaceId"]: item for item in items})
        return interfaces

    def describe_tasks(self, cluster_name: str, tasks: list[str]) -> list[dict[str, Any]]:
        """
        Tasks with "networkInterfaces": [{"networkInterfaceId", "privateIpv4Address", "publicIp"}] added.

        :param cluster_name:
        :param tasks: ids or ARNs
        :return: DescribeTasks items
        :raises AWSAPIError: TaskNotFoundException when a task is missing
        """

        described = []
        for chunk in self.chunks(tasks, self.DESCRIBE_TASKS_MAX):
            response = self.aws_api.ecs_client.describe_tasks_raw(self.region, {"cluster": cluster_name,
                                                                                "tasks": chunk})
            if response.get("failures"):
                raise AWSAPIError("ecs", "DescribeTasks", "TaskNotFoundException",
                                  f"Cluster {cluster_name}: " + ", ".join(
                                      f"{self.arn_name(failure.get('arn', ''))}: {failure.get('reason')}"
                                      for failure in response["failures"]))
            described += response.get("tasks", [])

        eni_by_task: dict[str, list[dict[str, Any]]] = {}
        for task in described:
            eni_by_task[task["taskArn"]] = []
            for attachment in task.get("attachments", []):
                if attachment.get("type") != "ElasticNetworkInterface":
                    continue
                details = {detail["name"]: detail.get("value") for detail in attachment.get("details", [])}
                eni_by_task[task["taskArn"]].append({"networkInterfaceId": details.get("networkInterfaceId"),
                                                     "privateIpv4Address": details.get("privateIPv4Address"),
                                                     "subnetId": details.get("subnetId"),
                                                     "attachmentStatus": attachment.get("status")})
        eni_ids = [eni["networkInterfaceId"] for enis in eni_by_task.values() for eni in enis
                   if eni["networkInterfaceId"]]
        interfaces = self.get_network_interfaces(eni_ids) if eni_ids else {}
        for task in described:
            for eni in eni_by_task[task["taskArn"]]:
                eni["publicIp"] = (interfaces.get(eni["networkInterfaceId"], {}).get("Association") or {}).get("PublicIp")
            task["networkInterfaces"] = eni_by_task[task["taskArn"]]
        return described

    # pylint: disable= too-many-arguments
    def list_tasks(self, cluster_name: str, service_name: str = "", desired_status: str = "RUNNING",
                   include_stopped_recent: bool = False, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Tasks of a cluster or service.

        :param cluster_name:
        :param service_name: empty - all the cluster tasks
        :param desired_status: RUNNING | PENDING | STOPPED
        :param include_stopped_recent: also the STOPPED ones (ECS keeps them about an hour)
        :param limit:
        :return: describe_tasks items, truncated
        """

        limit = self.clamp_limit(limit)
        request: dict[str, Any] = {"cluster": cluster_name}
        if service_name:
            request["serviceName"] = service_name
        statuses = [desired_status.upper()]
        if include_stopped_recent and "STOPPED" not in statuses:
            statuses.append("STOPPED")
        arns: list[str] = []
        truncated = False
        for status in statuses:
            status_arns, status_truncated = self.take(self.aws_api.ecs_client.yield_list_tasks_raw(
                self.region, {"desiredStatus": status, **request}), limit - len(arns))
            arns += status_arns
            truncated = truncated or status_truncated
        tasks = self.describe_tasks(cluster_name, arns) if arns else []
        return sorted(tasks, key=lambda task: str(task.get("startedAt") or task.get("createdAt")), reverse=True), truncated

    def get_task(self, cluster_name: str, task_id: str) -> dict[str, Any]:
        """
        One task by id or ARN.
        """

        return self.describe_tasks(cluster_name, [task_id])[0]

    def get_task_definition(self, family_or_arn: str) -> dict[str, Any]:
        """
        Task definition without secret values: container "environment" values and "environmentFiles" removed
        (environment becomes the variable names), "secrets" keep only name and valueFrom (an ARN, not the value),
        repository credentials keep only the secret ARN.

        :param family_or_arn: "family" (latest ACTIVE), "family:revision" or ARN
        :return: DescribeTaskDefinition taskDefinition with "tags"
        """

        response = self.aws_api.ecs_client.describe_task_definition_raw(
            self.region, {"taskDefinition": family_or_arn, "include": ["TAGS"]})
        task_definition = response["taskDefinition"]
        task_definition["tags"] = response.get("tags", [])
        for container in task_definition.get("containerDefinitions", []):
            container["environment"] = sorted(variable["name"] for variable in container.get("environment", []))
            container["environmentFiles"] = [{"type": item.get("type")} for item in container.get("environmentFiles", [])]
            container["secrets"] = [{"name": secret.get("name"), "valueFrom": secret.get("valueFrom")}
                                    for secret in container.get("secrets", [])]
            if container.get("repositoryCredentials"):
                container["repositoryCredentials"] = {
                    "credentialsParameter": container["repositoryCredentials"].get("credentialsParameter")}
            log_configuration = container.get("logConfiguration") or {}
            if log_configuration.get("options"):
                log_configuration["options"] = {key: self.REDACTED if self.is_secret_name(key) else value
                                                for key, value in log_configuration["options"].items()}
            if container.get("command"):
                container["command"] = [self.scrub_text(part) for part in container["command"]]
            if container.get("entryPoint"):
                container["entryPoint"] = [self.scrub_text(part) for part in container["entryPoint"]]
        return task_definition

    def list_container_instances(self, cluster_name: str, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Container instances (EC2 capacity) of a cluster.

        :return: DescribeContainerInstances items, truncated
        """

        arns, truncated = self.take(self.aws_api.ecs_client.yield_list_container_instances_raw(
            self.region, {"cluster": cluster_name}), self.clamp_limit(limit))
        instances = []
        for chunk in self.chunks(arns, self.DESCRIBE_TASKS_MAX):
            instances += self.aws_api.ecs_client.describe_container_instances_raw(
                self.region, {"cluster": cluster_name, "containerInstances": chunk}).get("containerInstances", [])
        return instances, truncated

    def describe_capacity_providers(self, names: list[str] | None = None,
                                    limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Capacity providers by name, or all of the region.

        :return: DescribeCapacityProviders items, truncated
        """

        request: dict[str, Any] = {"include": ["TAGS"]}
        if names:
            request["capacityProviders"] = names
        return self.take(self.aws_api.ecs_client.yield_describe_capacity_providers_raw(self.region, request),
                         self.clamp_limit(limit))

    def describe_application_autoscaling(self, service_namespace: str, resource_id: str = "",
                                         activities_limit: int = 20) -> dict[str, list[dict[str, Any]]]:
        """
        Scalable targets, scaling policies and the newest scaling activities of a namespace (or one resource).

        :param service_namespace: ecs, dynamodb, rds, lambda...
        :param resource_id: e.g. "service/cluster-horey/service-horey", "table/table-horey"; empty - all
        :param activities_limit:
        :return: {"ScalableTargets", "ScalingPolicies", "ScalingActivities"}
        """

        request: dict[str, Any] = {"ServiceNamespace": service_namespace}
        autoscaling_client = self.aws_api.application_autoscaling_client
        targets, _ = self.take(autoscaling_client.yield_describe_scalable_targets_raw(
            self.region, {**request, **({"ResourceIds": [resource_id]} if resource_id else {})}), self.MAX_LIMIT)
        if resource_id:
            request["ResourceId"] = resource_id
        policies, _ = self.take(autoscaling_client.yield_describe_scaling_policies_raw(self.region, request),
                                self.MAX_LIMIT)
        activities, _ = self.take(autoscaling_client.yield_describe_scaling_activities_raw(self.region, request),
                                  max(0, activities_limit))
        return {"ScalableTargets": targets, "ScalingPolicies": policies, "ScalingActivities": activities}
