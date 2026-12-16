"""
MCP tools of horey.infrastructure_api Route53InspectionAPI: read-only hosted zones, records, health checks,
DNS answers, query logging and Route 53 Resolver.
"""

from typing import Any

from horey.infrastructure_api.mcp_tools.aws_format import page, snake_case, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.route53_inspection_api import Route53InspectionAPI


def hosted_zone_summary(zone: dict[str, Any]) -> dict[str, Any]:
    """
    Hosted zone: id, name, private flag, record count, VPCs of a private zone.
    """

    config = zone.get("Config") or {}
    ret = {"id": Route53InspectionAPI.zone_id(zone["Id"]), "name": zone["Name"],
           "private": config.get("PrivateZone", False), "comment": config.get("Comment"),
           "record_count": zone.get("ResourceRecordSetCount")}
    if "VPCs" in zone:
        ret["vpcs"] = to_snake(zone["VPCs"])
    return ret


def routing_policy(record: dict[str, Any]) -> str:
    """
    The routing policy of a record set from its fields.
    """

    for key, policy in [("Weight", "weighted"), ("Region", "latency"), ("Failover", "failover"),
                        ("GeoLocation", "geolocation"), ("GeoProximityLocation", "geoproximity"),
                        ("CidrRoutingConfig", "ip-based"), ("MultiValueAnswer", "multivalue")]:
        if key in record:
            return policy
    return "simple"


def record_summary(record: dict[str, Any]) -> dict[str, Any]:
    """
    Record set: name, type, TTL, values or alias target, routing policy.
    """

    alias = record.get("AliasTarget")
    ret = {"name": record["Name"].replace("\\052", "*"), "type": record["Type"], "ttl": record.get("TTL"),
           "values": [item["Value"] for item in record.get("ResourceRecords", [])],
           "alias_target": {"dns_name": alias.get("DNSName"), "hosted_zone_id": alias.get("HostedZoneId"),
                            "evaluate_target_health": alias.get("EvaluateTargetHealth")} if alias else None,
           "routing_policy": routing_policy(record), "set_identifier": record.get("SetIdentifier"),
           "health_check_id": record.get("HealthCheckId")}
    for key in ["Weight", "Region", "Failover", "GeoLocation", "GeoProximityLocation", "CidrRoutingConfig",
                "MultiValueAnswer"]:
        if key in record:
            ret[snake_case(key)] = to_snake(record[key])
    return ret


class Route53InspectionAPIMCPTools(BaseMCPTools):
    """
    Route53InspectionAPI tools.
    """

    def route53(self, configuration_name: str | None) -> Route53InspectionAPI:
        """
        Route53InspectionAPI of the configuration environment account.
        """

        return Route53InspectionAPI(self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def route53_list_hosted_zones(name_contains: str = "", private_only: bool | None = None, limit: int = 50,
                                      configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the Route 53 hosted zones of the account: id, name, private flag, record count, comment, and the
            associated VPCs of private zones. Use it to find the zone holding a service's friendly DNS name.
            name_contains: case-insensitive zone name substring. private_only: true - private zones only,
            false - public only, null - all. limit: 1-500; truncated: more exist.
            """
            zones, truncated = self.route53(configuration_name).list_hosted_zones(
                name_contains=name_contains, private_only=private_only, limit=limit)
            return page([hosted_zone_summary(zone) for zone in zones], truncated)

        # pylint: disable= redefined-builtin
        @self.registry.tool(read_only=True)
        def route53_list_records(hosted_zone_id_or_name: str, name_contains: str = "", type: str = "",
                                 limit: int = 200, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the records of a Route 53 hosted zone: name, type, TTL, values or alias target (DNS name, hosted zone
            id, evaluate target health), routing policy, set identifier, health check id.
            Use it to find the friendly DNS name pointing to a load balancer (search name_contains or compare
            alias_target.dns_name with elb_list_load_balancers dns_name) and what a name resolves to.
            hosted_zone_id_or_name: "Z0123...", or the zone name, e.g. "horey.com" (ambiguous names fail with the ids).
            name_contains: case-insensitive record name substring. type: A, AAAA, CNAME, TXT, MX...
            limit: 1-500; truncated: more exist.
            """
            zone, records, truncated = self.route53(configuration_name).list_records(
                hosted_zone_id_or_name, name_contains=name_contains, record_type=type, limit=limit)
            return page([record_summary(record) for record in records], truncated,
                        hosted_zone=hosted_zone_summary(zone))

        @self.registry.tool(read_only=True)
        def route53_list_health_checks(limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the Route 53 health checks: id, type, target (IP / domain, port, resource path), interval, failure
            threshold, regions, inverted, disabled, child checks or CloudWatch alarm. Status with
            route53_get_health_check_status. limit: 1-500; truncated: more exist.
            """
            checks, truncated = self.route53(configuration_name).list_health_checks(limit=limit)
            return page([{"id": check.get("Id"), "config": to_snake(check.get("HealthCheckConfig")),
                          "cloud_watch_alarm_configuration": to_snake(check.get("CloudWatchAlarmConfiguration"))}
                         for check in checks], truncated)

        @self.registry.tool(read_only=True)
        def route53_get_health_check_status(health_check_id: str,
                                            configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the latest status of a Route 53 health check from each checker region: region, checker IP, status
            text (e.g. "Success: HTTP Status Code 200" or "Failure: Connection timed out") and time; plus the healthy
            count. Use it when DNS failover happens unexpectedly.
            """
            observations = self.route53(configuration_name).get_health_check_status(health_check_id)
            items = [{"region": observation.get("Region"), "ip_address": observation.get("IPAddress"),
                      "status": (observation.get("StatusReport") or {}).get("Status"),
                      "checked_time": to_snake((observation.get("StatusReport") or {}).get("CheckedTime"))}
                     for observation in observations]
            return {"items": items,
                    "healthy_count": sum(1 for item in items if str(item["status"]).startswith("Success"))}

        @self.registry.tool(read_only=True)
        def route53_test_dns_answer(hosted_zone_id: str, record_name: str, record_type: str, resolver_ip: str = "",
                                    edns0_client_subnet_ip: str = "",
                                    configuration_name: str | None = None) -> dict[str, Any]:
            """
            Ask Route 53 what it answers for a record in a hosted zone (as a resolver / client subnet would see it):
            response code, record data, protocol. Use it for geolocation / latency / weighted routing questions.
            """
            return to_snake(self.route53(configuration_name).test_dns_answer(
                hosted_zone_id, record_name, record_type, resolver_ip=resolver_ip,
                edns0_client_subnet_ip=edns0_client_subnet_ip))

        @self.registry.tool(read_only=True)
        def route53_list_query_logging_configs(hosted_zone_id: str = "",
                                               configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the DNS query logging configurations of public hosted zones: id, hosted zone id, CloudWatch Logs log
            group ARN (read the queries with filter_log_events). hosted_zone_id: empty - all.
            """
            return {"items": to_snake(self.route53(configuration_name).list_query_logging_configs(
                hosted_zone_id=hosted_zone_id))}

        @self.registry.tool(read_only=True)
        def route53resolver_list_rules(domain_contains: str = "", limit: int = 50, region: str = "",
                                       configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the Route 53 Resolver rules of the environment region: id, name, domain, rule type (FORWARD, SYSTEM,
            RECURSIVE), status, target IPs, resolver endpoint, owner, sharing, and the associated VPCs.
            Use it when a private domain resolves differently inside the VPC. limit: 1-500; truncated: more exist.
            """
            rules, truncated = self.route53(configuration_name).list_resolver_rules(
                domain_contains=domain_contains, limit=limit, region=region)
            return page(to_snake(rules), truncated)

        @self.registry.tool(read_only=True)
        def route53resolver_list_endpoints(region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the Route 53 Resolver endpoints of the environment region: id, name, direction (INBOUND / OUTBOUND),
            status and message, VPC, security groups, and their IP addresses (subnet, IP, status).
            """
            return {"items": to_snake(self.route53(configuration_name).list_resolver_endpoints(region=region))}
