"""
MCP tools of horey.infrastructure_api ECSInspectionAPI: read-only ECS services, tasks, task definitions
(variable names only, never values), container instances, capacity providers and Application Auto Scaling.
"""

from typing import Any

from horey.infrastructure_api.ecs_inspection_api import ECSInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, resource_name, tags_dict, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


def task_definition_name(arn: str | None) -> str | None:
    """
    "arn:aws:ecs:...:task-definition/family-horey:7" -> "family-horey:7".
    """

    return resource_name(arn)


def service_summary(service: dict[str, Any]) -> dict[str, Any]:
    """
    The fields of an ECS service for listing.
    """

    return {"name": service.get("serviceName"), "arn": service.get("serviceArn"), "status": service.get("status"),
            "launch_type": service.get("launchType"),
            "capacity_provider_strategy": to_snake(service.get("capacityProviderStrategy", [])),
            "desired_count": service.get("desiredCount"), "running_count": service.get("runningCount"),
            "pending_count": service.get("pendingCount"),
            "task_definition": task_definition_name(service.get("taskDefinition")),
            "load_balanced": bool(service.get("loadBalancers")),
            "service_discovery": bool(service.get("serviceRegistries")),
            "created_at": to_snake(service.get("createdAt"))}


def service_details(service: dict[str, Any]) -> dict[str, Any]:
    """
    The fields of an ECS service for debugging its reachability and health.
    """

    network = (service.get("networkConfiguration") or {}).get("awsvpcConfiguration") or {}
    return {**service_summary(service),
            "cluster_arn": service.get("clusterArn"), "platform_version": service.get("platformVersion"),
            "scheduling_strategy": service.get("schedulingStrategy"),
            "health_check_grace_period_seconds": service.get("healthCheckGracePeriodSeconds"),
            "load_balancers": [{"target_group_arn": item.get("targetGroupArn"),
                                "load_balancer_name": item.get("loadBalancerName"),
                                "container_name": item.get("containerName"),
                                "container_port": item.get("containerPort")}
                               for item in service.get("loadBalancers", [])],
            "network_configuration": {"subnets": network.get("subnets", []),
                                      "security_groups": network.get("securityGroups", []),
                                      "assign_public_ip": network.get("assignPublicIp")} if network else None,
            "service_registries": to_snake(service.get("serviceRegistries", [])),
            "service_connect": [to_snake(deployment.get("serviceConnectConfiguration"))
                                for deployment in service.get("deployments", [])
                                if deployment.get("serviceConnectConfiguration")][:1],
            "deployment_configuration": to_snake(service.get("deploymentConfiguration")),
            "deployments": [{"id": deployment.get("id"), "status": deployment.get("status"),
                             "rollout_state": deployment.get("rolloutState"),
                             "rollout_state_reason": deployment.get("rolloutStateReason"),
                             "task_definition": task_definition_name(deployment.get("taskDefinition")),
                             "desired_count": deployment.get("desiredCount"),
                             "running_count": deployment.get("runningCount"),
                             "pending_count": deployment.get("pendingCount"),
                             "failed_tasks": deployment.get("failedTasks"),
                             "created_at": to_snake(deployment.get("createdAt")),
                             "updated_at": to_snake(deployment.get("updatedAt"))}
                            for deployment in service.get("deployments", [])],
            "enable_execute_command": service.get("enableExecuteCommand"),
            "events_total": service.get("eventsTotal"),
            "events": [{"created_at": to_snake(event.get("createdAt")), "message": event.get("message")}
                       for event in service.get("events", [])]}


def task_summary(task: dict[str, Any]) -> dict[str, Any]:
    """
    The fields of an ECS task: status, why it stopped, containers' exit codes, IPs.
    """

    return {"task_id": resource_name(task.get("taskArn")), "task_arn": task.get("taskArn"),
            "task_definition": task_definition_name(task.get("taskDefinitionArn")), "group": task.get("group"),
            "last_status": task.get("lastStatus"), "desired_status": task.get("desiredStatus"),
            "health_status": task.get("healthStatus"), "launch_type": task.get("launchType"),
            "capacity_provider": task.get("capacityProviderName"), "cpu": task.get("cpu"), "memory": task.get("memory"),
            "availability_zone": task.get("availabilityZone"),
            "container_instance": resource_name(task.get("containerInstanceArn")),
            "created_at": to_snake(task.get("createdAt")), "started_at": to_snake(task.get("startedAt")),
            "stopping_at": to_snake(task.get("stoppingAt")), "stopped_at": to_snake(task.get("stoppedAt")),
            "stop_code": task.get("stopCode"), "stopped_reason": task.get("stoppedReason"),
            "containers": [{"name": container.get("name"), "image": container.get("image"),
                            "last_status": container.get("lastStatus"), "health_status": container.get("healthStatus"),
                            "exit_code": container.get("exitCode"), "reason": container.get("reason"),
                            "network_bindings": to_snake(container.get("networkBindings", []))}
                           for container in task.get("containers", [])],
            "network_interfaces": to_snake(task.get("networkInterfaces", []))}


def container_definition_summary(container: dict[str, Any]) -> dict[str, Any]:
    """
    Container definition: image, resources, ports, health check, variable NAMES, secret ARNs, logs.
    """

    return {"name": container.get("name"), "image": container.get("image"), "essential": container.get("essential"),
            "cpu": container.get("cpu"), "memory": container.get("memory"),
            "memory_reservation": container.get("memoryReservation"),
            "port_mappings": to_snake(container.get("portMappings", [])),
            "health_check": to_snake(container.get("healthCheck")),
            "command": container.get("command"), "entry_point": container.get("entryPoint"),
            "environment_variable_names": container.get("environment", []),
            "environment_files": to_snake(container.get("environmentFiles", [])),
            "secrets": [{"name": secret.get("name"), "value_from": secret.get("valueFrom")}
                        for secret in container.get("secrets", [])],
            "log_configuration": to_snake(container.get("logConfiguration")),
            "depends_on": to_snake(container.get("dependsOn", [])),
            "mount_points": to_snake(container.get("mountPoints", [])),
            "repository_credentials": to_snake(container.get("repositoryCredentials")),
            "readonly_root_filesystem": container.get("readonlyRootFilesystem"), "user": container.get("user")}


def task_definition_summary(task_definition: dict[str, Any]) -> dict[str, Any]:
    """
    Task definition without values of environment variables or secrets.
    """

    return {"arn": task_definition.get("taskDefinitionArn"), "family": task_definition.get("family"),
            "revision": task_definition.get("revision"), "status": task_definition.get("status"),
            "cpu": task_definition.get("cpu"), "memory": task_definition.get("memory"),
            "network_mode": task_definition.get("networkMode"),
            "requires_compatibilities": task_definition.get("requiresCompatibilities", []),
            "runtime_platform": to_snake(task_definition.get("runtimePlatform")),
            "task_role_arn": task_definition.get("taskRoleArn"),
            "execution_role_arn": task_definition.get("executionRoleArn"),
            "registered_at": to_snake(task_definition.get("registeredAt")),
            "registered_by": task_definition.get("registeredBy"),
            "containers": [container_definition_summary(container)
                           for container in task_definition.get("containerDefinitions", [])],
            "volumes": to_snake(task_definition.get("volumes", [])),
            "ephemeral_storage": to_snake(task_definition.get("ephemeralStorage")),
            "tags": tags_dict(task_definition.get("tags"))}


def resources_by_name(resources: list[dict[str, Any]]) -> dict[str, Any]:
    """
    ECS container instance resources: {"CPU": 1024, "MEMORY": 3891, ...}.
    """

    return {resource["name"]: resource.get("integerValue", resource.get("doubleValue", resource.get("longValue")))
            for resource in resources if resource.get("type") != "STRINGSET"}


def container_instance_summary(instance: dict[str, Any]) -> dict[str, Any]:
    """
    Container instance: EC2 id, status, agent, tasks, remaining/registered CPU and memory.
    """

    return {"arn": instance.get("containerInstanceArn"), "ec2_instance_id": instance.get("ec2InstanceId"),
            "status": instance.get("status"), "status_reason": instance.get("statusReason"),
            "agent_connected": instance.get("agentConnected"), "agent_update_status": instance.get("agentUpdateStatus"),
            "agent_version": (instance.get("versionInfo") or {}).get("agentVersion"),
            "docker_version": (instance.get("versionInfo") or {}).get("dockerVersion"),
            "running_tasks": instance.get("runningTasksCount"), "pending_tasks": instance.get("pendingTasksCount"),
            "remaining_resources": resources_by_name(instance.get("remainingResources", [])),
            "registered_resources": resources_by_name(instance.get("registeredResources", [])),
            "capacity_provider": instance.get("capacityProviderName"),
            "health_status": (instance.get("healthStatus") or {}).get("overallStatus"),
            "registered_at": to_snake(instance.get("registeredAt"))}


class ECSInspectionAPIMCPTools(BaseMCPTools):
    """
    ECSInspectionAPI tools.
    """

    def ecs(self, configuration_name: str | None) -> ECSInspectionAPI:
        """
        ECSInspectionAPI of the configuration environment.
        """

        return ECSInspectionAPI(self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def ecs_list_services(cluster_name: str, name_contains: str = "", limit: int = 50,
                              configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the services of an ECS cluster: name, status, launch type / capacity providers, desired/running/pending
            counts, task definition (family:revision), whether a load balancer or service discovery fronts it.
            Use it to see what runs in a cluster and pick a service for ecs_get_service.
            name_contains: case-insensitive service name substring. limit: 1-500; truncated: more exist.
            """
            services, truncated = self.ecs(configuration_name).list_services(cluster_name, name_contains=name_contains,
                                                                             limit=limit)
            return page([service_summary(service) for service in services], truncated)

        @self.registry.tool(read_only=True)
        def ecs_get_service(cluster_name: str, service_name: str, events_limit: int = 10,
                            configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an ECS service: counts, load balancers (target group ARN, container name and port), network
            configuration (subnets, security groups, public IP), service discovery / Service Connect, deployments
            (rollout state, failed tasks), health check grace period and the newest events.
            Use it to find what fronts a service (then elb_get_target_health on the target group) and why it is
            unhealthy (events like "unable to place a task", "failed container health checks").
            events_limit: newest events returned, events_total - all kept by ECS.
            """
            return service_details(self.ecs(configuration_name).get_service(cluster_name, service_name,
                                                                            events_limit=events_limit))

        @self.registry.tool(read_only=True)
        def ecs_list_tasks(cluster_name: str, service_name: str = "", desired_status: str = "RUNNING",
                           include_stopped_recent: bool = False, limit: int = 50,
                           configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the tasks of an ECS cluster or service, newest first: task id, task definition, last/desired and
            health status, AZ, start/stop times, stop code and reason, per-container exit code and reason, ENI private
            (and public) IPs. Use it to get a service's real IPs and to explain crashed tasks (OutOfMemory,
            "Essential container in task exited", image pull failures).
            desired_status: RUNNING | PENDING | STOPPED. include_stopped_recent: also the stopped tasks, which ECS keeps
            for about an hour. limit: 1-500; truncated: more exist.
            """
            tasks, truncated = self.ecs(configuration_name).list_tasks(
                cluster_name, service_name=service_name, desired_status=desired_status,
                include_stopped_recent=include_stopped_recent, limit=limit)
            return page([task_summary(task) for task in tasks], truncated)

        @self.registry.tool(read_only=True)
        def ecs_get_task(cluster_name: str, task_id: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get one ECS task by id or ARN: the ecs_list_tasks fields. Stopped tasks are kept by ECS for about an hour.
            """
            return task_summary(self.ecs(configuration_name).get_task(cluster_name, task_id))

        @self.registry.tool(read_only=True)
        def ecs_get_task_definition(family_or_arn: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an ECS task definition: revision, status, cpu/memory, network mode, task and execution roles, containers
            (image, essential, ports, health check, command, environment variable NAMES only, secrets as name + ARN
            reference only, log configuration, mounts), volumes, tags. Values of variables and secrets are never
            returned. Use it to compare the running revision (ecs_get_service task_definition) with the intended one.
            family_or_arn: "family" (latest active), "family:revision" or ARN.
            """
            return task_definition_summary(self.ecs(configuration_name).get_task_definition(family_or_arn))

        @self.registry.tool(read_only=True)
        def ecs_list_container_instances(cluster_name: str, limit: int = 50,
                                         configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the container instances (EC2 capacity) of an ECS cluster: EC2 instance id, status, agent connected and
            version, running/pending tasks, remaining and registered CPU/memory, capacity provider, health.
            Use it when tasks can not be placed (no capacity, disconnected agent). Fargate-only clusters have none.
            limit: 1-500; truncated: more exist.
            """
            instances, truncated = self.ecs(configuration_name).list_container_instances(cluster_name, limit=limit)
            return page([container_instance_summary(instance) for instance in instances], truncated)

        @self.registry.tool(read_only=True)
        def ecs_describe_capacity_providers(names: list[str] | None = None, limit: int = 50,
                                            configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe ECS capacity providers: status, auto scaling group ARN, managed scaling (status, target capacity,
            step sizes), managed termination protection and draining, update status, tags.
            Use it when a cluster does not scale out for pending tasks.
            names: capacity provider names; empty - all of the region. limit: 1-500; truncated: more exist.
            """
            providers, truncated = self.ecs(configuration_name).describe_capacity_providers(names=names, limit=limit)
            return page([{"name": provider.get("name"), "arn": provider.get("capacityProviderArn"),
                          "status": provider.get("status"), "update_status": provider.get("updateStatus"),
                          "update_status_reason": provider.get("updateStatusReason"),
                          "auto_scaling_group_provider": to_snake(provider.get("autoScalingGroupProvider")),
                          "tags": tags_dict(provider.get("tags"))} for provider in providers], truncated)

        @self.registry.tool(read_only=True)
        def application_autoscaling_describe(service_namespace: str, resource_id: str = "", activities_limit: int = 20,
                                             configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe Application Auto Scaling: scalable targets (min/max capacity, suspended state), scaling policies
            (target tracking / step settings, alarms) and the newest scaling activities (status, cause, message).
            Use it to explain why a service scaled, or did not.
            service_namespace: ecs, dynamodb, rds, lambda, elasticache... resource_id: e.g.
            "service/cluster-horey/service-horey" (ECS), "table/table-horey" (DynamoDB); empty - the whole namespace.
            """
            result = self.ecs(configuration_name).describe_application_autoscaling(
                service_namespace, resource_id=resource_id, activities_limit=activities_limit)
            return {"scalable_targets": to_snake(result["ScalableTargets"]),
                    "scaling_policies": to_snake(result["ScalingPolicies"]),
                    "scaling_activities": [{"resource_id": activity.get("ResourceId"),
                                            "status": activity.get("StatusCode"),
                                            "status_message": activity.get("StatusMessage"),
                                            "description": activity.get("Description"), "cause": activity.get("Cause"),
                                            "start_time": to_snake(activity.get("StartTime")),
                                            "end_time": to_snake(activity.get("EndTime"))}
                                           for activity in result["ScalingActivities"]]}
