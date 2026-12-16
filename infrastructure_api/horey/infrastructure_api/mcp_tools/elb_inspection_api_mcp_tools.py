"""
MCP tools of horey.infrastructure_api ELBInspectionAPI: read-only load balancers, target health, listeners,
attributes and ACM certificates of the environment region.
"""

from typing import Any

from horey.infrastructure_api.elb_inspection_api import ELBInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


def load_balancer_summary(load_balancer: dict[str, Any]) -> dict[str, Any]:
    """
    The fields of a load balancer needed to reach and debug it.
    """

    state = load_balancer.get("State") or {}
    return {"name": load_balancer["LoadBalancerName"], "arn": load_balancer["LoadBalancerArn"],
            "type": load_balancer.get("Type"), "scheme": load_balancer.get("Scheme"), "state": state.get("Code"),
            "state_reason": state.get("Reason"), "dns_name": load_balancer.get("DNSName"),
            "canonical_hosted_zone_id": load_balancer.get("CanonicalHostedZoneId"),
            "vpc_id": load_balancer.get("VpcId"), "ip_address_type": load_balancer.get("IpAddressType"),
            "availability_zones": [{"zone_name": zone.get("ZoneName"), "subnet_id": zone.get("SubnetId"),
                                    "addresses": to_snake(zone.get("LoadBalancerAddresses", []))}
                                   for zone in load_balancer.get("AvailabilityZones", [])],
            "security_group_ids": load_balancer.get("SecurityGroups", []),
            "created_time": to_snake(load_balancer.get("CreatedTime")), "tags": load_balancer.get("Tags", {})}


def target_group_summary(target_group: dict[str, Any]) -> dict[str, Any]:
    """
    Target group with its health check settings.
    """

    return {"name": target_group.get("TargetGroupName"), "arn": target_group.get("TargetGroupArn"),
            "protocol": target_group.get("Protocol"), "port": target_group.get("Port"),
            "target_type": target_group.get("TargetType"), "vpc_id": target_group.get("VpcId"),
            "load_balancer_arns": target_group.get("LoadBalancerArns", []),
            "health_check": {"enabled": target_group.get("HealthCheckEnabled"),
                             "protocol": target_group.get("HealthCheckProtocol"),
                             "port": target_group.get("HealthCheckPort"), "path": target_group.get("HealthCheckPath"),
                             "matcher": to_snake(target_group.get("Matcher")),
                             "interval_seconds": target_group.get("HealthCheckIntervalSeconds"),
                             "timeout_seconds": target_group.get("HealthCheckTimeoutSeconds"),
                             "healthy_threshold": target_group.get("HealthyThresholdCount"),
                             "unhealthy_threshold": target_group.get("UnhealthyThresholdCount")}}


def target_health_summary(description: dict[str, Any]) -> dict[str, Any]:
    """
    One target: id, port, AZ, state with reason and description.
    """

    target = description.get("Target") or {}
    health = description.get("TargetHealth") or {}
    return {"id": target.get("Id"), "port": target.get("Port"), "availability_zone": target.get("AvailabilityZone"),
            "health_check_port": description.get("HealthCheckPort"), "state": health.get("State"),
            "reason": health.get("Reason"), "description": health.get("Description")}


class ELBInspectionAPIMCPTools(BaseMCPTools):
    """
    ELBInspectionAPI tools.
    """

    def elb(self, configuration_name: str | None) -> ELBInspectionAPI:
        """
        ELBInspectionAPI of the configuration environment.
        """

        return ELBInspectionAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def elb_list_load_balancers(name_contains: str = "", tags: dict[str, list[str]] | None = None,
                                    limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the application/network/gateway load balancers of the environment region: name, ARN, type, scheme
            (internal / internet-facing), state, DNS name (the address), VPC, availability zones, security groups, tags.
            Use it to find a service's address or a load balancer's exact name (get_load_balancer needs it).
            name_contains: case-insensitive name substring. tags: {"tag name": ["values"]}, "*" wildcards,
            [] - the tag exists. limit: 1-500; truncated: more exist.
            """
            load_balancers, truncated = self.elb(configuration_name).list_load_balancers(
                name_contains=name_contains, tag_filters=tags, limit=limit)
            return page([load_balancer_summary(load_balancer) for load_balancer in load_balancers], truncated)

        @self.registry.tool(read_only=True)
        def elb_get_target_health(target_group_arn_or_name: str,
                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the health of each target of a target group (id - instance id or IP, port, AZ, state: healthy,
            unhealthy, draining, unused, initial, unavailable; reason, e.g. Target.FailedHealthChecks, and description,
            e.g. "Health checks failed with these codes: [404]"), the counts by state and the health check settings.
            Use it first when a service behind a load balancer is down; target IPs map to ECS tasks (ecs_list_tasks).
            target_group_arn_or_name: ARN, or name in the environment region.
            """
            target_group = self.elb(configuration_name).get_target_health(target_group_arn_or_name)
            targets = [target_health_summary(description)
                       for description in target_group.get("TargetHealthDescriptions", [])]
            counts: dict[str, int] = {}
            for target in targets:
                counts[target["state"]] = counts.get(target["state"], 0) + 1
            return {"target_group": target_group_summary(target_group), "targets": targets, "state_counts": counts}
