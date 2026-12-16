"""
MCP tools of horey.infrastructure_api ELBInspectionAPI: read-only load balancers, target health, listeners,
attributes and ACM certificates of the environment region.
"""

import datetime
from typing import Any

from horey.infrastructure_api.elb_inspection_api import ELBInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, snake_case, to_snake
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


def action_summary(action: dict[str, Any]) -> dict[str, Any]:
    """
    Listener/rule action: type, order and its forward / redirect / fixed-response / authenticate configuration.
    """

    ret: dict[str, Any] = {"type": action.get("Type"), "order": action.get("Order")}
    if action.get("Type") == "forward":
        groups = (action.get("ForwardConfig") or {}).get("TargetGroups") or \
            ([{"TargetGroupArn": action["TargetGroupArn"]}] if action.get("TargetGroupArn") else [])
        ret["target_groups"] = [{"arn": group.get("TargetGroupArn"), "weight": group.get("Weight")} for group in groups]
        ret["stickiness"] = to_snake((action.get("ForwardConfig") or {}).get("TargetGroupStickinessConfig"))
    for key in ["RedirectConfig", "FixedResponseConfig", "AuthenticateOidcConfig", "AuthenticateCognitoConfig"]:
        if key in action:
            config = dict(action[key])
            config.pop("ClientSecret", None)
            ret[snake_case(key)] = to_snake(config)
    return ret


def rule_summary(rule: dict[str, Any]) -> dict[str, Any]:
    """
    Listener rule: priority, conditions, actions.
    """

    conditions = []
    for condition in rule.get("Conditions", []):
        field = condition.get("Field")
        config_key = {"host-header": "HostHeaderConfig", "path-pattern": "PathPatternConfig",
                      "http-header": "HttpHeaderConfig", "query-string": "QueryStringConfig",
                      "http-request-method": "HttpRequestMethodConfig", "source-ip": "SourceIpConfig"}.get(field)
        conditions.append({"field": field,
                           "config": to_snake(condition.get(config_key)) if config_key in condition
                           else {"values": condition.get("Values", [])}})
    return {"arn": rule.get("RuleArn"), "priority": rule.get("Priority"), "is_default": rule.get("IsDefault"),
            "conditions": conditions, "actions": [action_summary(action) for action in rule.get("Actions", [])]}


def listener_summary(listener: dict[str, Any]) -> dict[str, Any]:
    """
    Listener: port, protocol, TLS policy and certificates, default actions, rules.
    """

    return {"arn": listener.get("ListenerArn"), "port": listener.get("Port"), "protocol": listener.get("Protocol"),
            "ssl_policy": listener.get("SslPolicy"),
            "certificate_arns": [certificate.get("CertificateArn") for certificate in listener.get("Certificates", [])],
            "alpn_policy": listener.get("AlpnPolicy", []),
            "default_actions": [action_summary(action) for action in listener.get("DefaultActions", [])],
            "rules": [rule_summary(rule) for rule in listener.get("Rules", []) if not rule.get("IsDefault")]}


def certificate_summary(certificate: dict[str, Any]) -> dict[str, Any]:
    """
    ACM certificate (ListCertificates summary or DescribeCertificate) with days to expiry.
    """

    not_after = certificate.get("NotAfter")
    days_to_expiry = (not_after - datetime.datetime.now(datetime.timezone.utc)).days \
        if isinstance(not_after, datetime.datetime) else None
    ret = {"arn": certificate.get("CertificateArn"), "domain_name": certificate.get("DomainName"),
           "subject_alternative_names": certificate.get("SubjectAlternativeNames",
                                                        certificate.get("SubjectAlternativeNameSummaries", [])),
           "status": certificate.get("Status"), "type": certificate.get("Type"), "key_algorithm":
               certificate.get("KeyAlgorithm"), "in_use": certificate.get("InUse", bool(certificate.get("InUseBy"))),
           "not_before": to_snake(certificate.get("NotBefore")), "not_after": to_snake(not_after),
           "days_to_expiry": days_to_expiry, "renewal_eligibility": certificate.get("RenewalEligibility")}
    if "DomainValidationOptions" in certificate or "InUseBy" in certificate:
        ret.update({"in_use_by": certificate.get("InUseBy", []), "failure_reason": certificate.get("FailureReason"),
                    "issuer": certificate.get("Issuer"), "renewal_summary": to_snake(certificate.get("RenewalSummary")),
                    "domain_validation": [{"domain_name": option.get("DomainName"),
                                           "validation_method": option.get("ValidationMethod"),
                                           "validation_status": option.get("ValidationStatus"),
                                           "resource_record": to_snake(option.get("ResourceRecord"))}
                                          for option in certificate.get("DomainValidationOptions", [])]})
    return ret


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

        @self.registry.tool(read_only=True)
        def elb_get_listener_rules(load_balancer_name_or_arn: str,
                                   configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the listeners of a load balancer (port, protocol, TLS policy, certificate ARNs, default actions) and
            their rules by priority (conditions: host header, path pattern, headers, query, method, source IP; actions:
            forward with target group weights, redirect, fixed-response, authenticate).
            Use it to explain why a host/path goes to a target group or returns 404/503.
            load_balancer_name_or_arn: exact name (see elb_list_load_balancers) or ARN.
            """
            load_balancer, listeners = self.elb(configuration_name).get_listener_rules(load_balancer_name_or_arn)
            return {"load_balancer": load_balancer_summary(load_balancer),
                    "listeners": [listener_summary(listener) for listener in listeners]}

        @self.registry.tool(read_only=True)
        def elb_get_attributes(load_balancer_name_or_arn: str,
                               configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the attributes of a load balancer (idle timeout, deletion protection, access logs bucket/prefix,
            HTTP/2, drop invalid headers, cross-zone, WAF fail-open...) and of each of its target groups
            (deregistration delay, stickiness, slow start, load balancing algorithm...).
            Use it for 502/504 timeouts and sticky-session problems.
            load_balancer_name_or_arn: exact name (see elb_list_load_balancers) or ARN.
            """
            load_balancer, attributes, target_groups = self.elb(configuration_name).get_attributes(
                load_balancer_name_or_arn)
            return {"load_balancer": {"name": load_balancer["LoadBalancerName"], "arn": load_balancer["LoadBalancerArn"],
                                      "attributes": attributes},
                    "target_groups": [{"name": target_group.get("TargetGroupName"),
                                       "arn": target_group.get("TargetGroupArn"),
                                       "attributes": target_group.get("Attributes", {})}
                                      for target_group in target_groups]}

        @self.registry.tool(read_only=True)
        def acm_list_certificates(domain_contains: str = "", status: str = "", limit: int = 50, region: str = "",
                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the ACM certificates: ARN, domain, SANs, status, type, key algorithm, in use, validity dates and days to
            expiry. Use it to find the certificate of a domain; details with acm_get_certificate.
            domain_contains: case-insensitive substring of the domain or a SAN. status: ISSUED, PENDING_VALIDATION,
            EXPIRED, FAILED... region: default the environment region; CloudFront certificates are in us-east-1.
            limit: 1-500; truncated: more exist.
            """
            certificates, truncated = self.elb(configuration_name).list_certificates(
                domain_contains=domain_contains, status=status, limit=limit, region=region)
            return page([certificate_summary(certificate) for certificate in certificates], truncated)

        @self.registry.tool(read_only=True)
        def acm_get_certificate(certificate_arn: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an ACM certificate: domain, SANs, status, type, validity and days to expiry, renewal eligibility and
            status, per-domain validation method/status and DNS validation record, the resources using it, failure
            reason. Use it for TLS failures: expired, not validated or unused certificates. Never the private key.
            """
            return certificate_summary(self.elb(configuration_name).get_certificate(certificate_arn))
