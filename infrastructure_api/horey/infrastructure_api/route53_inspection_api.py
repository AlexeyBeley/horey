"""
Read-only inspection of Route 53: hosted zones, records, health checks, DNS answers, query logging
and Route 53 Resolver rules and endpoints.
"""

from typing import Any

from horey.aws_api.aws_clients.read_only_client import AWSReadOnlyError
from horey.infrastructure_api.inspection_api import InspectionAPI


class Route53InspectionAPI(InspectionAPI):
    """
    Route 53 hosted zones and records.
    """

    AWS_OPERATIONS = {
        "route53": {"list_hosted_zones": "route53:ListHostedZones",
                    "get_hosted_zone": "route53:GetHostedZone",
                    "list_resource_record_sets": "route53:ListResourceRecordSets"},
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

        zones, truncated = self.take("route53", "list_hosted_zones", "HostedZones", self.clamp_limit(limit),
                                     predicate=predicate)
        for zone in zones:
            if zone.get("Config", {}).get("PrivateZone"):
                zone["VPCs"] = self.call("route53", "get_hosted_zone", Id=zone["Id"]).get("VPCs", [])
        return zones, truncated

    def find_hosted_zone(self, hosted_zone_id_or_name: str) -> dict[str, Any]:
        """
        Hosted zone by id ("Z123", "/hostedzone/Z123") or exact name ("horey.com").

        :param hosted_zone_id_or_name:
        :return: ListHostedZones item
        :raises AWSReadOnlyError: NoSuchHostedZone, or InvalidInput when the name matches several zones.
        """

        value = hosted_zone_id_or_name.strip()
        if "." not in value:
            return self.call("route53", "get_hosted_zone", Id=self.zone_id(value))["HostedZone"]

        zones, _ = self.take("route53", "list_hosted_zones", "HostedZones", 10 ** 6,
                             predicate=lambda zone: self.dns_name(zone["Name"]) == self.dns_name(value))
        if not zones:
            raise AWSReadOnlyError("route53", "ListHostedZones", "NoSuchHostedZone",
                                   f"No hosted zone named {value}")
        if len(zones) > 1:
            raise AWSReadOnlyError("route53", "ListHostedZones", "InvalidInput",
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

        records, truncated = self.take("route53", "list_resource_record_sets", "ResourceRecordSets",
                                       self.clamp_limit(limit, default=200), predicate=predicate,
                                       HostedZoneId=self.zone_id(zone["Id"]))
        return zone, records, truncated
