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
