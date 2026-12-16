"""
Read-only inspection of Elastic Load Balancing v2 (application, network, gateway load balancers) and ACM certificates.
"""

from typing import Any

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.infrastructure_api.inspection_api import InspectionAPI


class ELBInspectionAPI(InspectionAPI):
    """
    Load balancers, target groups and their health.
    """

    AWS_OPERATIONS = {
        "elbv2": {"describe_load_balancers": "elasticloadbalancing:DescribeLoadBalancers",
                  "describe_tags": "elasticloadbalancing:DescribeTags",
                  "describe_target_groups": "elasticloadbalancing:DescribeTargetGroups",
                  "describe_target_health": "elasticloadbalancing:DescribeTargetHealth",
                  "describe_listeners": "elasticloadbalancing:DescribeListeners",
                  "describe_rules": "elasticloadbalancing:DescribeRules",
                  "describe_load_balancer_attributes": "elasticloadbalancing:DescribeLoadBalancerAttributes",
                  "describe_target_group_attributes": "elasticloadbalancing:DescribeTargetGroupAttributes"},
        "acm": {"list_certificates": "acm:ListCertificates",
                "describe_certificate": "acm:DescribeCertificate"},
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
            for description in self.aws_api.elbv2_client.describe_tags_raw(
                    self.region, {"ResourceArns": chunk}).get("TagDescriptions", []):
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
            load_balancers, truncated = self.take(
                self.aws_api.elbv2_client.yield_describe_load_balancers_raw(self.region), limit,
                predicate=lambda item: self.contains(item["LoadBalancerName"], name_contains))
            tags = self.get_tags([item["LoadBalancerArn"] for item in load_balancers])
            for load_balancer in load_balancers:
                load_balancer["Tags"] = tags.get(load_balancer["LoadBalancerArn"], {})
            return load_balancers, truncated

        candidates, _ = self.take(self.aws_api.elbv2_client.yield_describe_load_balancers_raw(self.region), 10 ** 6,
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
        target_groups, _ = self.take(self.aws_api.elbv2_client.yield_describe_target_groups_raw(
            self.region, {key: [target_group_arn_or_name]}), 1)
        if not target_groups:
            raise AWSAPIError("elbv2", "DescribeTargetGroups", "TargetGroupNotFound",
                              f"Target group {target_group_arn_or_name} not found in {self.region.region_mark}")
        return target_groups[0]

    def get_target_health(self, target_group_arn_or_name: str) -> dict[str, Any]:
        """
        Target group with its health check settings and the health of each target.

        :param target_group_arn_or_name:
        :return: DescribeTargetGroups item with "TargetHealthDescriptions"
        """

        target_group = self.get_target_group(target_group_arn_or_name)
        target_group["TargetHealthDescriptions"] = self.aws_api.elbv2_client.describe_target_health_raw(
            self.region, {"TargetGroupArn": target_group["TargetGroupArn"]}).get("TargetHealthDescriptions", [])
        return target_group

    def get_load_balancer(self, load_balancer_name_or_arn: str) -> dict[str, Any]:
        """
        Load balancer by name or ARN.

        :param load_balancer_name_or_arn:
        :return: DescribeLoadBalancers item
        """

        key = "LoadBalancerArns" if load_balancer_name_or_arn.startswith("arn:") else "Names"
        load_balancers, _ = self.take(self.aws_api.elbv2_client.yield_describe_load_balancers_raw(
            self.region, {key: [load_balancer_name_or_arn]}), 1)
        return load_balancers[0]

    def get_listener_rules(self, load_balancer_name_or_arn: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """
        Listeners of a load balancer, each with its "Rules" (by priority, default last).

        :param load_balancer_name_or_arn:
        :return: load balancer, DescribeListeners items with "Rules"
        """

        load_balancer = self.get_load_balancer(load_balancer_name_or_arn)
        listeners = list(self.aws_api.elbv2_client.yield_describe_listeners_raw(
            self.region, {"LoadBalancerArn": load_balancer["LoadBalancerArn"]}))
        for listener in listeners:
            rules = list(self.aws_api.elbv2_client.yield_describe_rules_raw(
                self.region, {"ListenerArn": listener["ListenerArn"]}))
            listener["Rules"] = sorted(rules, key=lambda rule: (rule.get("IsDefault", False),
                                                                int(rule["Priority"]) if rule.get("Priority", "").isdigit()
                                                                else 0))
        return load_balancer, sorted(listeners, key=lambda listener: listener.get("Port") or 0)

    def get_attributes(self, load_balancer_name_or_arn: str) -> tuple[dict[str, Any], dict[str, str],
                                                                      list[dict[str, Any]]]:
        """
        Load balancer attributes and the attributes of its target groups.

        :param load_balancer_name_or_arn:
        :return: load balancer, {attribute key: value}, target groups with "Attributes" ({key: value})
        """

        load_balancer = self.get_load_balancer(load_balancer_name_or_arn)
        elbv2_client = self.aws_api.elbv2_client
        attributes = {item["Key"]: item.get("Value") for item in elbv2_client.describe_load_balancer_attributes_raw(
            self.region, {"LoadBalancerArn": load_balancer["LoadBalancerArn"]}).get("Attributes", [])}
        target_groups = list(elbv2_client.yield_describe_target_groups_raw(
            self.region, {"LoadBalancerArn": load_balancer["LoadBalancerArn"]}))
        for target_group in target_groups:
            target_group["Attributes"] = {item["Key"]: item.get("Value") for item in
                                          elbv2_client.describe_target_group_attributes_raw(
                                              self.region, {"TargetGroupArn": target_group["TargetGroupArn"]}).get(
                                              "Attributes", [])}
        return load_balancer, attributes, target_groups

    # pylint: disable= too-many-arguments
    def list_certificates(self, domain_contains: str = "", status: str = "", limit: int | None = None,
                          region: str = "") -> tuple[list[dict[str, Any]], bool]:
        """
        ACM certificates, any key type.

        :param domain_contains: case-insensitive substring of the domain name or a SAN (as listed by ACM)
        :param status: e.g. ISSUED, PENDING_VALIDATION, EXPIRED; empty - all
        :param limit:
        :param region: default - the environment region (CloudFront certificates are in us-east-1)
        :return: ListCertificates summaries, truncated
        """

        request: dict[str, Any] = {"Includes": {"keyTypes": ["RSA_1024", "RSA_2048", "RSA_3072", "RSA_4096",
                                                             "EC_prime256v1", "EC_secp384r1", "EC_secp521r1"]}}
        if status:
            request["CertificateStatuses"] = [status.upper()]

        def predicate(summary: dict[str, Any]) -> bool:
            names = [summary.get("DomainName", "")] + summary.get("SubjectAlternativeNameSummaries", [])
            return any(self.contains(name, domain_contains) for name in names)

        return self.take(self.aws_api.acm_client.yield_list_certificates_raw(self.get_region(region), request),
                         self.clamp_limit(limit), predicate=predicate)

    def get_certificate(self, certificate_arn: str) -> dict[str, Any]:
        """
        ACM certificate details, in the region of its ARN. No private key, no certificate body.
        """

        region = certificate_arn.split(":")[3] if certificate_arn.startswith("arn:") else ""
        return self.aws_api.acm_client.describe_certificate_raw(
            self.get_region(region), {"CertificateArn": certificate_arn})["Certificate"]
