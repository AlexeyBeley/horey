"""
Read-only inspection of EC2 networking and instances: security groups, network interfaces, subnets, route tables,
network ACLs, VPCs, NAT gateways, VPC endpoints, Reachability Analyzer results (existing analyses only, nothing is
started), instance status, console output (scrubbed), volumes and snapshots.
"""

from typing import Any

from horey.aws_api.aws_clients.read_only_client import AWSReadOnlyError
from horey.infrastructure_api.inspection_api import InspectionAPI


class VPCInspectionAPI(InspectionAPI):
    """
    EC2 and VPC resources of the environment region (any VPC, unlike EC2API which works in the environment VPC).
    """

    AWS_OPERATIONS = {
        "ec2": {"describe_security_groups": "ec2:DescribeSecurityGroups",
                "describe_network_interfaces": "ec2:DescribeNetworkInterfaces",
                "describe_subnets": "ec2:DescribeSubnets",
                "describe_route_tables": "ec2:DescribeRouteTables",
                "describe_network_acls": "ec2:DescribeNetworkAcls",
                "describe_vpcs": "ec2:DescribeVpcs",
                "describe_nat_gateways": "ec2:DescribeNatGateways",
                "describe_vpc_endpoints": "ec2:DescribeVpcEndpoints",
                "describe_network_insights_analyses": "ec2:DescribeNetworkInsightsAnalyses",
                "describe_network_insights_paths": "ec2:DescribeNetworkInsightsPaths",
                "describe_instance_status": "ec2:DescribeInstanceStatus",
                "get_console_output": "ec2:GetConsoleOutput",
                "describe_volumes": "ec2:DescribeVolumes",
                "describe_snapshots": "ec2:DescribeSnapshots"},
    }

    MAX_FILTER_VALUES = 200

    @staticmethod
    def filters(tag_filters: dict[str, list[str]] | None = None, **named: str | list[str] | None) -> list[dict[str, Any]]:
        """
        EC2 Filters from tag filters ({"key": ["values with * wildcards"]}, [] - the tag exists) and named filters
        (argument name with "__" for "." and "_" for "-", e.g. vpc_id="vpc-1" -> {"Name": "vpc-id", ...},
        association__subnet_id -> "association.subnet-id").
        Empty values are skipped.
        """

        ret = []
        for key, values in (tag_filters or {}).items():
            ret.append({"Name": f"tag:{key}", "Values": values} if values else {"Name": "tag-key", "Values": [key]})
        for name, value in named.items():
            if value:
                ret.append({"Name": name.replace("__", ".").replace("_", "-"), "Values": value if isinstance(value, list) else [value]})
        return ret

    def name_matches(self, item: dict[str, Any], name_contains: str, *extra_names: str | None) -> bool:
        """
        Name tag (or another name, e.g. GroupName) contains the substring.
        """

        names = [self.tags_to_dict(item.get("Tags")).get("Name")] + list(extra_names)
        return any(self.contains(name, name_contains) for name in names if name) or not name_contains

    # pylint: disable= too-many-arguments
    def list_security_groups(self, name_contains: str = "", vpc_id: str = "",
                             tag_filters: dict[str, list[str]] | None = None, group_ids: list[str] | None = None,
                             limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Security groups with "NetworkInterfaceCount": the ENIs using each.

        :return: DescribeSecurityGroups items, truncated
        """

        groups, truncated = self.take("ec2", "describe_security_groups", "SecurityGroups", self.clamp_limit(limit),
                                      predicate=lambda group: self.name_matches(group, name_contains,
                                                                                group.get("GroupName")),
                                      Filters=self.filters(tag_filters, vpc_id=vpc_id, group_id=group_ids))
        counts = {group["GroupId"]: 0 for group in groups}
        for chunk in self.chunks(list(counts), self.MAX_FILTER_VALUES):
            interfaces, _ = self.take("ec2", "describe_network_interfaces", "NetworkInterfaces", 10 ** 6,
                                      Filters=[{"Name": "group-id", "Values": chunk}])
            for interface in interfaces:
                for group in interface.get("Groups", []):
                    if group.get("GroupId") in counts:
                        counts[group["GroupId"]] += 1
        for group in groups:
            group["NetworkInterfaceCount"] = counts[group["GroupId"]]
        return groups, truncated

    def list_network_interfaces(self, ip_address: str = "", subnet_id: str = "", description_contains: str = "",
                                vpc_id: str = "", limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Network interfaces, by private or public IP.

        :return: DescribeNetworkInterfaces items, truncated
        """

        def predicate(interface: dict[str, Any]) -> bool:
            if not self.contains(interface.get("Description"), description_contains):
                return False
            if not ip_address:
                return True
            addresses = [address.get("PrivateIpAddress") for address in interface.get("PrivateIpAddresses", [])]
            addresses += [(address.get("Association") or {}).get("PublicIp")
                          for address in interface.get("PrivateIpAddresses", [])]
            addresses += [(interface.get("Association") or {}).get("PublicIp")]
            addresses += [address.get("Ipv6Address") for address in interface.get("Ipv6Addresses", [])]
            return ip_address in addresses

        return self.take("ec2", "describe_network_interfaces", "NetworkInterfaces", self.clamp_limit(limit),
                         predicate=predicate, Filters=self.filters(subnet_id=subnet_id, vpc_id=vpc_id))

    def list_resources(self, operation: str, result_key: str, filters: list[dict[str, Any]], name_contains: str = "",
                       limit: int | None = None, **request: Any) -> tuple[list[dict[str, Any]], bool]:
        """
        Generic EC2 Describe* list with Filters and a Name tag substring.
        """

        return self.take("ec2", operation, result_key, self.clamp_limit(limit),
                         predicate=lambda item: self.name_matches(item, name_contains), Filters=filters, **request)

    def get_reachability_analysis(self, analysis_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """
        An existing Reachability Analyzer analysis and its path.

        :param analysis_id: "nia-..."
        :return: DescribeNetworkInsightsAnalyses item, DescribeNetworkInsightsPaths item
        """

        analyses = self.call("ec2", "describe_network_insights_analyses",
                             NetworkInsightsAnalysisIds=[analysis_id]).get("NetworkInsightsAnalyses", [])
        if not analyses:
            raise AWSReadOnlyError("ec2", "DescribeNetworkInsightsAnalyses", "InvalidNetworkInsightsAnalysisId.NotFound",
                                   f"Analysis {analysis_id} not found")
        analysis = analyses[0]
        paths = self.call("ec2", "describe_network_insights_paths",
                          NetworkInsightsPathIds=[analysis["NetworkInsightsPathId"]]).get("NetworkInsightsPaths", [])
        return analysis, paths[0] if paths else None

    def list_reachability_analyses(self, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Existing Reachability Analyzer analyses, newest first.
        """

        analyses, truncated = self.take("ec2", "describe_network_insights_analyses", "NetworkInsightsAnalyses",
                                        self.clamp_limit(limit))
        return sorted(analyses, key=lambda item: str(item.get("StartDate")), reverse=True), truncated

    def describe_instance_status(self, instance_ids: list[str]) -> list[dict[str, Any]]:
        """
        Status checks and scheduled events, also of stopped instances.
        """

        statuses, _ = self.take("ec2", "describe_instance_status", "InstanceStatuses", self.MAX_LIMIT,
                                InstanceIds=instance_ids, IncludeAllInstances=True)
        return statuses

    def get_console_output(self, instance_id: str, latest: bool = True, max_chars: int = 20000) -> dict[str, Any]:
        """
        Console output, credentials scrubbed, the last max_chars characters.

        :return: {"InstanceId", "Timestamp", "Output", "Truncated", "TotalChars"}
        """

        response = self.call("ec2", "get_console_output", InstanceId=instance_id, Latest=latest)
        output = self.scrub_text(response.get("Output") or "")
        max_chars = max(1, min(max_chars, 200000))
        return {"InstanceId": instance_id, "Timestamp": response.get("Timestamp"), "Output": output[-max_chars:],
                "Truncated": len(output) > max_chars, "TotalChars": len(output)}
