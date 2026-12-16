"""
Read-only inspection of Route 53: hosted zones, records, health checks, DNS answers, query logging
and Route 53 Resolver rules and endpoints.
"""

from typing import Any

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.infrastructure_api.inspection_api import InspectionAPI


class Route53InspectionAPI(InspectionAPI):
    """
    Route 53 hosted zones and records.
    """

    AWS_OPERATIONS = {
        "route53": {"list_hosted_zones": "route53:ListHostedZones",
                    "get_hosted_zone": "route53:GetHostedZone",
                    "list_resource_record_sets": "route53:ListResourceRecordSets",
                    "list_health_checks": "route53:ListHealthChecks",
                    "get_health_check_status": "route53:GetHealthCheckStatus",
                    "test_dns_answer": "route53:TestDNSAnswer",
                    "list_query_logging_configs": "route53:ListQueryLoggingConfigs"},
        "route53resolver": {
            "list_resolver_rules": "route53resolver:ListResolverRules",
            "list_resolver_rule_associations": "route53resolver:ListResolverRuleAssociations",
            "list_resolver_endpoints": "route53resolver:ListResolverEndpoints",
            "list_resolver_endpoint_ip_addresses": "route53resolver:ListResolverEndpointIpAddresses"},
    }

    @staticmethod
    def zone_id(hosted_zone_id: str) -> str:
        """
        "/hostedzone/Z123" -> "Z123".
        """

        return hosted_zone_id.rsplit("/", 1)[-1]

    @staticmethod
    def dns_name(name: str) -> str:
        """
        Lower case without the trailing dot; "\\052" (escaped "*") as "*".
        """

        return name.replace("\\052", "*").rstrip(".").lower()

    def list_hosted_zones(self, name_contains: str = "", private_only: bool | None = None,
                          limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Hosted zones; the private ones with their associated VPCs.

        :param name_contains: case-insensitive zone name substring
        :param private_only: True - private zones, False - public zones, None - all
        :param limit:
        :return: ListHostedZones items with "VPCs" for private zones, truncated
        """

        def predicate(zone: dict[str, Any]) -> bool:
            private = zone.get("Config", {}).get("PrivateZone", False)
            return self.contains(zone["Name"], name_contains) and (private_only is None or private == private_only)

        zones, truncated = self.take(self.aws_api.route53_client.yield_list_hosted_zones_raw(self.region),
                                     self.clamp_limit(limit), predicate=predicate)
        for zone in zones:
            if zone.get("Config", {}).get("PrivateZone"):
                zone["VPCs"] = self.aws_api.route53_client.get_hosted_zone_raw(self.region,
                                                                               {"Id": zone["Id"]}).get("VPCs", [])
        return zones, truncated

    def find_hosted_zone(self, hosted_zone_id_or_name: str) -> dict[str, Any]:
        """
        Hosted zone by id ("Z123", "/hostedzone/Z123") or exact name ("horey.com").

        :param hosted_zone_id_or_name:
        :return: ListHostedZones item
        :raises AWSAPIError: NoSuchHostedZone, or InvalidInput when the name matches several zones.
        """

        value = hosted_zone_id_or_name.strip()
        if "." not in value:
            return self.aws_api.route53_client.get_hosted_zone_raw(self.region,
                                                                   {"Id": self.zone_id(value)})["HostedZone"]

        zones, _ = self.take(self.aws_api.route53_client.yield_list_hosted_zones_raw(self.region), 10 ** 6,
                             predicate=lambda zone: self.dns_name(zone["Name"]) == self.dns_name(value))
        if not zones:
            raise AWSAPIError("route53", "ListHostedZones", "NoSuchHostedZone", f"No hosted zone named {value}")
        if len(zones) > 1:
            raise AWSAPIError("route53", "ListHostedZones", "InvalidInput",
                              f"Several hosted zones named {value}, pass the id: " + ", ".join(
                                  f"{self.zone_id(zone['Id'])} "
                                  f"({'private' if zone.get('Config', {}).get('PrivateZone') else 'public'})"
                                  for zone in zones))
        return zones[0]

    # pylint: disable= too-many-arguments
    def list_records(self, hosted_zone_id_or_name: str, name_contains: str = "", record_type: str = "",
                     limit: int | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        """
        Records of a hosted zone.

        :param hosted_zone_id_or_name:
        :param name_contains: case-insensitive record name substring
        :param record_type: e.g. A, CNAME, TXT; empty - all
        :param limit:
        :return: hosted zone, ListResourceRecordSets items, truncated
        """

        zone = self.find_hosted_zone(hosted_zone_id_or_name)
        record_type = record_type.upper()

        def predicate(record: dict[str, Any]) -> bool:
            return (self.contains(self.dns_name(record["Name"]), name_contains)
                    and (not record_type or record["Type"] == record_type))

        records, truncated = self.take(self.aws_api.route53_client.yield_list_resource_record_sets_raw(
            self.region, {"HostedZoneId": self.zone_id(zone["Id"])}), self.clamp_limit(limit, default=200),
            predicate=predicate)
        return zone, records, truncated

    def list_health_checks(self, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Health checks with their configuration.
        """

        return self.take(self.aws_api.route53_client.yield_list_health_checks_raw(self.region), self.clamp_limit(limit))

    def get_health_check_status(self, health_check_id: str) -> list[dict[str, Any]]:
        """
        The latest observation of each Route 53 checker region.
        """

        return self.aws_api.route53_client.get_health_check_status_raw(
            self.region, {"HealthCheckId": health_check_id}).get("HealthCheckObservations", [])

    # pylint: disable= too-many-arguments
    def test_dns_answer(self, hosted_zone_id: str, record_name: str, record_type: str, resolver_ip: str = "",
                        edns0_client_subnet_ip: str = "") -> dict[str, Any]:
        """
        What Route 53 answers for a record (from a resolver / client subnet perspective).
        """

        request = {"HostedZoneId": self.zone_id(hosted_zone_id), "RecordName": record_name,
                   "RecordType": record_type.upper()}
        if resolver_ip:
            request["ResolverIP"] = resolver_ip
        if edns0_client_subnet_ip:
            request["EDNS0ClientSubnetIP"] = edns0_client_subnet_ip
        return self.aws_api.route53_client.test_dns_answer_raw(self.region, request)

    def list_query_logging_configs(self, hosted_zone_id: str = "") -> list[dict[str, Any]]:
        """
        Public hosted zones' DNS query logging configurations.
        """

        request = {"HostedZoneId": self.zone_id(hosted_zone_id)} if hosted_zone_id else {}
        configs, _ = self.take(self.aws_api.route53_client.yield_list_query_logging_configs_raw(self.region, request),
                               self.MAX_LIMIT)
        return configs

    def list_resolver_rules(self, domain_contains: str = "", limit: int | None = None,
                            region: str = "") -> tuple[list[dict[str, Any]], bool]:
        """
        Resolver rules with "Associations" (VPC ids).
        """

        resolver_client = self.aws_api.route53resolver_client
        rules, truncated = self.take(resolver_client.yield_list_resolver_rules_raw(self.get_region(region)),
                                     self.clamp_limit(limit),
                                     predicate=lambda rule: self.contains(rule.get("DomainName"), domain_contains))
        associations: list[dict[str, Any]] = []
        if rules:
            associations = list(resolver_client.yield_list_resolver_rule_associations_raw(self.get_region(region)))
        for rule in rules:
            rule["Associations"] = [association for association in associations
                                    if association.get("ResolverRuleId") == rule.get("Id")]
        return rules, truncated

    def list_resolver_endpoints(self, region: str = "") -> list[dict[str, Any]]:
        """
        Resolver endpoints with "IpAddresses".
        """

        resolver_client = self.aws_api.route53resolver_client
        endpoints, _ = self.take(resolver_client.yield_list_resolver_endpoints_raw(self.get_region(region)),
                                 self.MAX_LIMIT)
        for endpoint in endpoints:
            endpoint["IpAddresses"], _ = self.take(resolver_client.yield_list_resolver_endpoint_ip_addresses_raw(
                self.get_region(region), {"ResolverEndpointId": endpoint["Id"]}), self.MAX_LIMIT)
        return endpoints
