"""
Read-only inspection of Elastic Load Balancing v2 (application, network, gateway load balancers) and ACM certificates.
"""

from typing import Any

from horey.aws_api.aws_clients.read_only_client import AWSReadOnlyError
from horey.infrastructure_api.inspection_api import InspectionAPI


class ELBInspectionAPI(InspectionAPI):
    """
    Load balancers, target groups and their health.
    """

    AWS_OPERATIONS = {
        "elbv2": {"describe_load_balancers": "elasticloadbalancing:DescribeLoadBalancers",
                  "describe_tags": "elasticloadbalancing:DescribeTags",
                  "describe_target_groups": "elasticloadbalancing:DescribeTargetGroups",
                  "describe_target_health": "elasticloadbalancing:DescribeTargetHealth"},
    }

    DESCRIBE_TAGS_MAX_ARNS = 20

    def get_tags(self, arns: list[str]) -> dict[str, dict[str, str]]:
        """
        Tags of load balancers / target groups by ARN.

        :param arns:
        :return: {arn: {key: value}}
        """

        tags: dict[str, dict[str, str]] = {}
        for chunk in self.chunks(arns, self.DESCRIBE_TAGS_MAX_ARNS):
            for description in self.call("elbv2", "describe_tags", ResourceArns=chunk).get("TagDescriptions", []):
                tags[description["ResourceArn"]] = self.tags_to_dict(description.get("Tags"))
        return tags

    def list_load_balancers(self, name_contains: str = "", tag_filters: dict[str, list[str]] | None = None,
                            limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Load balancers of the region with their tags.

        :param name_contains: case-insensitive name substring
        :param tag_filters: {"tag key": ["values", "*" wildcards]}, [] - the tag exists
        :param limit:
        :return: DescribeLoadBalancers items with "Tags" ({key: value}), truncated
        """

        limit = self.clamp_limit(limit)
        if not tag_filters:
            load_balancers, truncated = self.take("elbv2", "describe_load_balancers", "LoadBalancers", limit,
                                                  predicate=lambda item: self.contains(item["LoadBalancerName"],
                                                                                       name_contains))
            tags = self.get_tags([item["LoadBalancerArn"] for item in load_balancers])
            for load_balancer in load_balancers:
                load_balancer["Tags"] = tags.get(load_balancer["LoadBalancerArn"], {})
            return load_balancers, truncated

        candidates, _ = self.take("elbv2", "describe_load_balancers", "LoadBalancers", 10 ** 6,
                                  predicate=lambda item: self.contains(item["LoadBalancerName"], name_contains))
        tags = self.get_tags([item["LoadBalancerArn"] for item in candidates])
        load_balancers = []
        for load_balancer in candidates:
            load_balancer["Tags"] = tags.get(load_balancer["LoadBalancerArn"], {})
            if self.tags_match(load_balancer["Tags"], tag_filters):
                load_balancers.append(load_balancer)
        return load_balancers[:limit], len(load_balancers) > limit

    def get_target_group(self, target_group_arn_or_name: str) -> dict[str, Any]:
        """
        Target group by ARN or name.

        :param target_group_arn_or_name:
        :return: DescribeTargetGroups item
        """

        key = "TargetGroupArns" if target_group_arn_or_name.startswith("arn:") else "Names"
        target_groups = self.call("elbv2", "describe_target_groups",
                                  **{key: [target_group_arn_or_name]}).get("TargetGroups", [])
        if not target_groups:
            raise AWSReadOnlyError("elbv2", "DescribeTargetGroups", "TargetGroupNotFound",
                                   f"Target group {target_group_arn_or_name} not found in {self.region.region_mark}")
        return target_groups[0]

    def get_target_health(self, target_group_arn_or_name: str) -> dict[str, Any]:
        """
        Target group with its health check settings and the health of each target.

        :param target_group_arn_or_name:
        :return: DescribeTargetGroups item with "TargetHealthDescriptions"
        """

        target_group = self.get_target_group(target_group_arn_or_name)
        target_group["TargetHealthDescriptions"] = self.call(
            "elbv2", "describe_target_health",
            TargetGroupArn=target_group["TargetGroupArn"]).get("TargetHealthDescriptions", [])
        return target_group
