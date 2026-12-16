"""
Read-only inspection tools, P1: ELB listeners/attributes, ACM, ECS extras, Application Auto Scaling, EC2/VPC
networking and instance diagnostics, IAM, STS, CloudTrail, tagging. AWS stubbed with botocore Stubber.
"""

import base64
import copy
import datetime
import json
from typing import Any

import pytest
from inspection_stubs import NOW, StubbedAWS, arn, call, call_error, fixture_aws, fixture_mcp_server  # pylint: disable= unused-import
from mcp.server.mcpserver import MCPServer

# pylint: disable= missing-function-docstring

LB_ARN = arn("elasticloadbalancing", "loadbalancer/app/alb-horey/50dc6c495c0c9188")
TG_ARN = arn("elasticloadbalancing", "targetgroup/tg-horey/73e2d6bc24d8a067")
LISTENER_ARN = arn("elasticloadbalancing", "listener/app/alb-horey/50dc6c495c0c9188/f2f7dc8efc522ab2")
CERT_ARN = arn("acm", "certificate/12345678-1234-1234-1234-123456789012")
ROLE_ARN = "arn:aws:iam::000000000000:role/role-horey"
POLICY_ARN = "arn:aws:iam::000000000000:policy/policy-horey"
CLUSTER = "cluster-horey"


def iam_role(name: str = "role-horey") -> dict[str, Any]:
    return {"Path": "/", "RoleName": name, "RoleId": "AROAHOREY0000000000000", "Arn": f"arn:aws:iam::000000000000:role/{name}",
            "CreateDate": NOW, "MaxSessionDuration": 3600,
            "AssumeRolePolicyDocument": json.dumps({"Version": "2012-10-17", "Statement": [
                {"Effect": "Allow", "Principal": {"Service": "ecs-tasks.amazonaws.com"}, "Action": "sts:AssumeRole"}]})}


def instance_profile(name: str = "profile-horey") -> dict[str, Any]:
    return {"Path": "/", "InstanceProfileName": name, "InstanceProfileId": "AIPAHOREY0000000000000",
            "Arn": f"arn:aws:iam::000000000000:instance-profile/{name}", "CreateDate": NOW, "Roles": [iam_role()]}


def cloudtrail_event(name: str, resource: str, username: str = "user-horey") -> dict[str, Any]:
    detail = {"userIdentity": {"type": "AssumedRole", "arn": f"arn:aws:sts::000000000000:assumed-role/role-horey/{username}",
                               "sessionContext": {"sessionIssuer": {"arn": ROLE_ARN}}},
              "sourceIPAddress": "203.0.113.5", "userAgent": "agent-horey", "awsRegion": "us-east-1",
              "requestParameters": {"groupId": resource, "password": "password-horey",
                                    "note": "token=token-horey-value"},
              "responseElements": {"credentials": {"sessionToken": "session-horey"}},
              "errorCode": "Client.UnauthorizedOperation", "errorMessage": "not authorized"}
    return {"EventId": f"id-{name}", "EventName": name, "ReadOnly": "false", "EventTime": NOW, "Username": username,
            "EventSource": "ec2.amazonaws.com", "Resources": [{"ResourceType": "AWS::EC2::SecurityGroup",
                                                               "ResourceName": resource}],
            "CloudTrailEvent": json.dumps(detail)}


# Every tool: (arguments, service and operation of its first AWS call, a "not found" error code of that call).
TOOLS = {
    "elb_get_listener_rules": ({"load_balancer_name_or_arn": "alb-horey"}, "elbv2", "describe_load_balancers",
                               "LoadBalancerNotFound"),
    "elb_get_attributes": ({"load_balancer_name_or_arn": LB_ARN}, "elbv2", "describe_load_balancers",
                           "LoadBalancerNotFound"),
    "acm_list_certificates": ({}, "acm", "list_certificates", "ResourceNotFoundException"),
    "acm_get_certificate": ({"certificate_arn": CERT_ARN}, "acm", "describe_certificate", "ResourceNotFoundException"),
    "ecs_get_task_definition": ({"family_or_arn": "td-horey"}, "ecs", "describe_task_definition",
                                "ClientException"),
    "ecs_list_container_instances": ({"cluster_name": CLUSTER}, "ecs", "list_container_instances",
                                     "ClusterNotFoundException"),
    "ecs_describe_capacity_providers": ({}, "ecs", "describe_capacity_providers", "ClusterNotFoundException"),
    "application_autoscaling_describe": ({"service_namespace": "ecs"}, "application-autoscaling",
                                         "describe_scalable_targets", "ObjectNotFoundException"),
    "ec2_list_security_groups": ({}, "ec2", "describe_security_groups", "InvalidGroup.NotFound"),
    "ec2_list_network_interfaces": ({}, "ec2", "describe_network_interfaces", "InvalidNetworkInterfaceID.NotFound"),
    "ec2_list_subnets": ({}, "ec2", "describe_subnets", "InvalidSubnetID.NotFound"),
    "ec2_list_route_tables": ({}, "ec2", "describe_route_tables", "InvalidRouteTableID.NotFound"),
    "ec2_list_network_acls": ({}, "ec2", "describe_network_acls", "InvalidNetworkAclID.NotFound"),
    "ec2_list_vpcs": ({}, "ec2", "describe_vpcs", "InvalidVpcID.NotFound"),
    "ec2_list_nat_gateways": ({}, "ec2", "describe_nat_gateways", "NatGatewayNotFound"),
    "ec2_list_vpc_endpoints": ({}, "ec2", "describe_vpc_endpoints", "InvalidVpcEndpointId.NotFound"),
    "ec2_list_reachability_analyses": ({}, "ec2", "describe_network_insights_analyses",
                                       "InvalidNetworkInsightsAnalysisId.NotFound"),
    "ec2_get_reachability_analysis": ({"analysis_id": "nia-horey"}, "ec2", "describe_network_insights_analyses",
                                      "InvalidNetworkInsightsAnalysisId.NotFound"),
    "ec2_describe_instance_status": ({"instance_ids": ["i-horey"]}, "ec2", "describe_instance_status",
                                     "InvalidInstanceID.NotFound"),
    "ec2_get_console_output": ({"instance_id": "i-horey"}, "ec2", "get_console_output", "InvalidInstanceID.NotFound"),
    "ec2_list_volumes": ({}, "ec2", "describe_volumes", "InvalidVolume.NotFound"),
    "ec2_list_snapshots": ({}, "ec2", "describe_snapshots", "InvalidSnapshot.NotFound"),
    "iam_get_role": ({"role_name": "role-horey"}, "iam", "get_role", "NoSuchEntity"),
    "iam_get_policy_document": ({"policy_arn": POLICY_ARN}, "iam", "get_policy", "NoSuchEntity"),
    "iam_simulate_principal_policy": ({"principal_arn": ROLE_ARN, "actions": ["s3:GetBucketPolicy"]}, "iam",
                                      "simulate_principal_policy", "NoSuchEntity"),
    "sts_decode_authorization_message": ({"encoded_message": "encoded-horey"}, "sts", "decode_authorization_message",
                                         "NotFound"),
    "iam_list_roles": ({}, "iam", "list_roles", "NoSuchEntity"),
    "iam_list_instance_profiles": ({}, "iam", "list_instance_profiles", "NoSuchEntity"),
    "iam_get_account_summary": ({}, "iam", "get_account_summary", "NoSuchEntity"),
    "iam_get_access_key_last_used": ({"access_key_id": "AKIAHOREY00000000000"}, "iam", "get_access_key_last_used",
                                     "NoSuchEntity"),
    "cloudtrail_lookup_events": ({}, "cloudtrail", "lookup_events", "ResourceNotFoundException"),
    "resourcegroupstagging_get_resources": ({"tag_filters": {"Name": ["mcp"]}}, "resourcegroupstaggingapi",
                                            "get_resources", "ResourceNotFoundException"),
}

# Simple list tools: (arguments, service, operation, result key, one AWS item).
LIST_TOOLS = {
    "acm_list_certificates": ({}, "acm", "list_certificates", "CertificateSummaryList",
                              {"CertificateArn": CERT_ARN, "DomainName": "horey.com"}),
    "ecs_describe_capacity_providers": ({}, "ecs", "describe_capacity_providers", "capacityProviders",
                                        {"name": "cp-horey"}),
    "ec2_list_security_groups": ({}, "ec2", "describe_security_groups", "SecurityGroups", None),
    "ec2_list_network_interfaces": ({}, "ec2", "describe_network_interfaces", "NetworkInterfaces",
                                    {"NetworkInterfaceId": "eni-horey"}),
    "ec2_list_subnets": ({}, "ec2", "describe_subnets", "Subnets", {"SubnetId": "subnet-horey"}),
    "ec2_list_route_tables": ({}, "ec2", "describe_route_tables", "RouteTables", {"RouteTableId": "rtb-horey"}),
    "ec2_list_network_acls": ({}, "ec2", "describe_network_acls", "NetworkAcls", {"NetworkAclId": "acl-horey"}),
    "ec2_list_vpcs": ({}, "ec2", "describe_vpcs", "Vpcs", {"VpcId": "vpc-horey"}),
    "ec2_list_nat_gateways": ({}, "ec2", "describe_nat_gateways", "NatGateways", {"NatGatewayId": "nat-horey"}),
    "ec2_list_vpc_endpoints": ({}, "ec2", "describe_vpc_endpoints", "VpcEndpoints", {"VpcEndpointId": "vpce-horey"}),
    "ec2_list_reachability_analyses": ({}, "ec2", "describe_network_insights_analyses", "NetworkInsightsAnalyses",
                                       {"NetworkInsightsAnalysisId": "nia-horey"}),
    "ec2_list_volumes": ({}, "ec2", "describe_volumes", "Volumes", {"VolumeId": "vol-horey"}),
    "ec2_list_snapshots": ({}, "ec2", "describe_snapshots", "Snapshots", {"SnapshotId": "snap-horey"}),
    "iam_list_roles": ({}, "iam", "list_roles", "Roles", iam_role()),
    "iam_list_instance_profiles": ({}, "iam", "list_instance_profiles", "InstanceProfiles", instance_profile()),
    "cloudtrail_lookup_events": ({}, "cloudtrail", "lookup_events", "Events", cloudtrail_event("Describe", "sg-1")),
    "resourcegroupstagging_get_resources": ({"tag_filters": {"Name": ["mcp"]}}, "resourcegroupstaggingapi",
                                            "get_resources", "ResourceTagMappingList",
                                            {"ResourceARN": arn("ecs", "service/cluster-horey/mcp")}),
}


def required_list_response(operation: str, key: str, items: list[Any]) -> dict[str, Any]:
    response: dict[str, Any] = {key: items}
    if operation in ("list_roles", "list_instance_profiles"):
        response["IsTruncated"] = False
    return response


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_access_denied(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, _ = TOOLS[tool_name]
    aws.error(service_name, operation, "AccessDenied", "User: role-horey is not authorized", 403)
    text = call_error(mcp_server, tool_name, arguments)
    assert "AccessDenied (access_denied)" in text and "is not authorized" in text


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_not_found(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, code = TOOLS[tool_name]
    aws.error(service_name, operation, code, "resource-horey not found")
    text = call_error(mcp_server, tool_name, arguments)
    assert code in text and "resource-horey not found" in text
    if "NotFound" in code or code.startswith("NoSuch") or code == "ResourceNotFoundException":
        assert f"{code} (not_found)" in text


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(LIST_TOOLS))
def test_list_empty(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, key, _ = LIST_TOOLS[tool_name]
    aws.add(service_name, operation, required_list_response(operation, key, []))
    result = call(mcp_server, tool_name, arguments)
    assert result["items"] == [] and result["count"] == 0 and result["truncated"] is False


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(name for name, value in LIST_TOOLS.items() if value[4] is not None))
def test_list_truncated(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, key, item = LIST_TOOLS[tool_name]
    aws.add(service_name, operation, required_list_response(operation, key, [copy.deepcopy(item), copy.deepcopy(item)]))
    result = call(mcp_server, tool_name, {**arguments, "limit": 1})
    assert result["count"] == 1 and result["truncated"] is True


# ---- ELB / ACM ----

@pytest.mark.unit
def test_elb_get_listener_rules(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elbv2", "describe_load_balancers", {"LoadBalancers": [{"LoadBalancerArn": LB_ARN,
                                                                    "LoadBalancerName": "alb-horey"}]},
            expected_params={"Names": ["alb-horey"]})
    aws.add("elbv2", "describe_listeners", {"Listeners": [{
        "ListenerArn": LISTENER_ARN, "Port": 443, "Protocol": "HTTPS", "SslPolicy": "ELBSecurityPolicy-TLS13-1-2-2021-06",
        "Certificates": [{"CertificateArn": CERT_ARN}],
        "DefaultActions": [{"Type": "fixed-response", "FixedResponseConfig": {"StatusCode": "404"}}]}]},
            expected_params={"LoadBalancerArn": LB_ARN})
    aws.add("elbv2", "describe_rules", {"Rules": [
        {"RuleArn": "rule-default", "Priority": "default", "IsDefault": True, "Conditions": [], "Actions": []},
        {"RuleArn": "rule-20", "Priority": "20", "IsDefault": False,
         "Conditions": [{"Field": "path-pattern", "PathPatternConfig": {"Values": ["/mcp*"]}}],
         "Actions": [{"Type": "forward", "TargetGroupArn": TG_ARN}]},
        {"RuleArn": "rule-3", "Priority": "3", "IsDefault": False,
         "Conditions": [{"Field": "host-header", "HostHeaderConfig": {"Values": ["mcp.horey.com"]}}],
         "Actions": [{"Type": "authenticate-oidc", "Order": 1, "AuthenticateOidcConfig": {
             "Issuer": "https://horey.com", "AuthorizationEndpoint": "https://horey.com/a",
             "TokenEndpoint": "https://horey.com/t", "UserInfoEndpoint": "https://horey.com/u",
             "ClientId": "client-horey", "ClientSecret": "secret-horey"}},
                     {"Type": "forward", "Order": 2, "ForwardConfig": {"TargetGroups": [
                         {"TargetGroupArn": TG_ARN, "Weight": 90}, {"TargetGroupArn": TG_ARN + "2", "Weight": 10}]}}]}]},
            expected_params={"ListenerArn": LISTENER_ARN})
    result = call(mcp_server, "elb_get_listener_rules", {"load_balancer_name_or_arn": "alb-horey"})
    listener = result["listeners"][0]
    assert listener["port"] == 443 and listener["certificate_arns"] == [CERT_ARN]
    assert listener["default_actions"][0]["fixed_response_config"] == {"status_code": "404"}
    assert [rule["priority"] for rule in listener["rules"]] == ["3", "20"]
    assert listener["rules"][0]["conditions"] == [{"field": "host-header", "config": {"values": ["mcp.horey.com"]}}]
    assert listener["rules"][0]["actions"][1]["target_groups"] == [{"arn": TG_ARN, "weight": 90},
                                                                   {"arn": TG_ARN + "2", "weight": 10}]
    assert "secret-horey" not in json.dumps(result)


@pytest.mark.unit
def test_elb_get_attributes(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elbv2", "describe_load_balancers", {"LoadBalancers": [{"LoadBalancerArn": LB_ARN,
                                                                    "LoadBalancerName": "alb-horey"}]},
            expected_params={"LoadBalancerArns": [LB_ARN]})
    aws.add("elbv2", "describe_load_balancer_attributes", {"Attributes": [
        {"Key": "idle_timeout.timeout_seconds", "Value": "60"}, {"Key": "access_logs.s3.enabled", "Value": "false"}]})
    aws.add("elbv2", "describe_target_groups", {"TargetGroups": [{"TargetGroupArn": TG_ARN,
                                                                  "TargetGroupName": "tg-horey"}]},
            expected_params={"LoadBalancerArn": LB_ARN})
    aws.add("elbv2", "describe_target_group_attributes", {"Attributes": [
        {"Key": "deregistration_delay.timeout_seconds", "Value": "300"}]}, expected_params={"TargetGroupArn": TG_ARN})
    result = call(mcp_server, "elb_get_attributes", {"load_balancer_name_or_arn": LB_ARN})
    assert result["load_balancer"]["attributes"]["idle_timeout.timeout_seconds"] == "60"
    assert result["target_groups"][0]["attributes"] == {"deregistration_delay.timeout_seconds": "300"}


@pytest.mark.unit
def test_acm_list_certificates_filtered(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("acm", "list_certificates", {"CertificateSummaryList": [
        {"CertificateArn": CERT_ARN, "DomainName": "horey.com", "SubjectAlternativeNameSummaries": ["mcp.horey.com"],
         "Status": "ISSUED", "NotAfter": NOW},
        {"CertificateArn": CERT_ARN + "2", "DomainName": "other.com"}]})
    result = call(mcp_server, "acm_list_certificates", {"domain_contains": "MCP", "status": "issued"})
    assert [item["arn"] for item in result["items"]] == [CERT_ARN]
    assert aws.regions[-1] == ("acm", "us-east-1")


@pytest.mark.unit
def test_acm_get_certificate(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    not_after = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=10, hours=1)
    aws.add("acm", "describe_certificate", {"Certificate": {
        "CertificateArn": CERT_ARN, "DomainName": "horey.com", "SubjectAlternativeNames": ["horey.com", "*.horey.com"],
        "Status": "ISSUED", "Type": "AMAZON_ISSUED", "NotAfter": not_after, "InUseBy": [LB_ARN],
        "RenewalEligibility": "ELIGIBLE",
        "DomainValidationOptions": [{"DomainName": "horey.com", "ValidationMethod": "DNS", "ValidationStatus": "SUCCESS",
                                     "ResourceRecord": {"Name": "_x.horey.com.", "Type": "CNAME", "Value": "_y.acm."}}]}},
            expected_params={"CertificateArn": CERT_ARN})
    result = call(mcp_server, "acm_get_certificate", {"certificate_arn": CERT_ARN})
    assert result["days_to_expiry"] == 10 and result["in_use_by"] == [LB_ARN] and result["in_use"] is True
    assert result["domain_validation"][0]["validation_status"] == "SUCCESS"


# ---- ECS extras ----

@pytest.mark.unit
def test_ecs_get_task_definition_never_returns_values(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "describe_task_definition", {"taskDefinition": {
        "taskDefinitionArn": arn("ecs", "task-definition/td-horey:7"), "family": "td-horey", "revision": 7,
        "networkMode": "awsvpc", "cpu": "256", "memory": "512", "taskRoleArn": ROLE_ARN,
        "containerDefinitions": [{
            "name": "mcp", "image": "repo-horey/mcp:1", "essential": True,
            "command": ["serve", "--api-key=apikey-horey-value"],
            "environment": [{"name": "PORT", "value": "8080"}, {"name": "DB_PASSWORD", "value": "password-horey"}],
            "secrets": [{"name": "API_TOKEN", "valueFrom": arn("secretsmanager", "secret:secret-horey")}],
            "repositoryCredentials": {"credentialsParameter": arn("secretsmanager", "secret:registry-horey")},
            "logConfiguration": {"logDriver": "awslogs", "options": {"awslogs-group": "/ecs/horey",
                                                                     "splunk-token": "token-horey"}}}]},
        "tags": [{"key": "env_name", "value": "development"}]},
            expected_params={"taskDefinition": "td-horey", "include": ["TAGS"]})
    result = call(mcp_server, "ecs_get_task_definition", {"family_or_arn": "td-horey"})
    container = result["containers"][0]
    assert container["environment_variable_names"] == ["DB_PASSWORD", "PORT"]
    assert container["secrets"] == [{"name": "API_TOKEN", "value_from": arn("secretsmanager", "secret:secret-horey")}]
    assert container["log_configuration"]["options"] == {"awslogs-group": "/ecs/horey", "splunk-token": "***redacted***"}
    assert result["tags"] == {"env_name": "development"} and result["revision"] == 7
    dumped = json.dumps(result)
    for secret in ["password-horey", "8080", "token-horey", "apikey-horey-value"]:
        assert secret not in dumped


@pytest.mark.unit
def test_ecs_list_container_instances(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    instance_arn = arn("ecs", f"container-instance/{CLUSTER}/ci-horey")
    aws.add("ecs", "list_container_instances", {"containerInstanceArns": [instance_arn]},
            expected_params={"cluster": CLUSTER})
    aws.add("ecs", "describe_container_instances", {"containerInstances": [{
        "containerInstanceArn": instance_arn, "ec2InstanceId": "i-horey", "status": "ACTIVE", "agentConnected": False,
        "runningTasksCount": 2, "pendingTasksCount": 0, "versionInfo": {"agentVersion": "1.80.0"},
        "remainingResources": [{"name": "CPU", "type": "INTEGER", "integerValue": 512},
                               {"name": "PORTS", "type": "STRINGSET", "stringSetValue": ["22"]}],
        "registeredResources": [{"name": "CPU", "type": "INTEGER", "integerValue": 2048}]}]},
            expected_params={"cluster": CLUSTER, "containerInstances": [instance_arn]})
    item = call(mcp_server, "ecs_list_container_instances", {"cluster_name": CLUSTER})["items"][0]
    assert item["agent_connected"] is False and item["agent_version"] == "1.80.0"
    assert item["remaining_resources"] == {"CPU": 512} and item["registered_resources"] == {"CPU": 2048}


@pytest.mark.unit
def test_application_autoscaling_describe(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    resource_id = f"service/{CLUSTER}/service-horey"
    aws.add("application-autoscaling", "describe_scalable_targets", {"ScalableTargets": [{
        "ServiceNamespace": "ecs", "ResourceId": resource_id, "ScalableDimension": "ecs:service:DesiredCount",
        "MinCapacity": 1, "MaxCapacity": 4, "RoleARN": ROLE_ARN, "CreationTime": NOW}]},
            expected_params={"ServiceNamespace": "ecs", "ResourceIds": [resource_id]})
    aws.add("application-autoscaling", "describe_scaling_policies", {"ScalingPolicies": []},
            expected_params={"ServiceNamespace": "ecs", "ResourceId": resource_id})
    aws.add("application-autoscaling", "describe_scaling_activities", {"ScalingActivities": [{
        "ActivityId": "a-horey", "ServiceNamespace": "ecs", "ResourceId": resource_id,
        "ScalableDimension": "ecs:service:DesiredCount", "Description": "Setting desired count to 4.",
        "Cause": "monitor alarm high-cpu-horey", "StartTime": NOW, "StatusCode": "Successful"}]},
            expected_params={"ServiceNamespace": "ecs", "ResourceId": resource_id})
    result = call(mcp_server, "application_autoscaling_describe", {"service_namespace": "ecs",
                                                                   "resource_id": resource_id})
    assert result["scalable_targets"][0]["max_capacity"] == 4
    assert result["scaling_activities"][0]["cause"] == "monitor alarm high-cpu-horey"


# ---- EC2 / VPC ----

@pytest.mark.unit
def test_ec2_list_security_groups_with_eni_counts(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_security_groups", {"SecurityGroups": [
        {"GroupId": "sg-a", "GroupName": "sg-horey-mcp", "VpcId": "vpc-horey", "Description": "mcp",
         "IpPermissions": [{"IpProtocol": "tcp", "FromPort": 8080, "ToPort": 8080,
                            "UserIdGroupPairs": [{"GroupId": "sg-alb"}]}], "IpPermissionsEgress": []},
        {"GroupId": "sg-b", "GroupName": "sg-horey-unused"},
        {"GroupId": "sg-c", "GroupName": "sg-other"}]},
            expected_params={"Filters": [{"Name": "tag:env_name", "Values": ["dev*"]},
                                         {"Name": "vpc-id", "Values": ["vpc-horey"]}]})
    aws.add("ec2", "describe_network_interfaces", {"NetworkInterfaces": [
        {"NetworkInterfaceId": "eni-1", "Groups": [{"GroupId": "sg-a"}]},
        {"NetworkInterfaceId": "eni-2", "Groups": [{"GroupId": "sg-a"}, {"GroupId": "sg-zzz"}]}]},
            expected_params={"Filters": [{"Name": "group-id", "Values": ["sg-a", "sg-b"]}]})
    result = call(mcp_server, "ec2_list_security_groups", {"name_contains": "horey", "vpc_id": "vpc-horey",
                                                           "tags": {"env_name": ["dev*"]}})
    assert [(item["id"], item["network_interface_count"]) for item in result["items"]] == [("sg-a", 2), ("sg-b", 0)]
    assert result["items"][0]["ingress"][0]["security_groups"] == [{"id": "sg-alb", "description": None}]


@pytest.mark.unit
def test_ec2_list_network_interfaces_by_ip(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_network_interfaces", {"NetworkInterfaces": [
        {"NetworkInterfaceId": "eni-other", "PrivateIpAddresses": [{"PrivateIpAddress": "10.0.0.1"}]},
        {"NetworkInterfaceId": "eni-alb", "Description": "ELB app/alb-horey/50dc6c495c0c9188",
         "InterfaceType": "interface", "RequesterId": "amazon-elb", "RequesterManaged": True,
         "PrivateIpAddresses": [{"PrivateIpAddress": "10.0.49.217"}], "SubnetId": "subnet-horey"}]},
            expected_params={"Filters": []})
    result = call(mcp_server, "ec2_list_network_interfaces", {"ip_address": "10.0.49.217"})
    assert result["count"] == 1
    assert result["items"][0]["description"] == "ELB app/alb-horey/50dc6c495c0c9188"
    assert result["items"][0]["requester_id"] == "amazon-elb"


@pytest.mark.unit
def test_ec2_list_route_tables_by_subnet(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_route_tables", {"RouteTables": [{
        "RouteTableId": "rtb-horey", "VpcId": "vpc-horey", "Tags": [{"Key": "Name", "Value": "rtb-horey-private"}],
        "Routes": [{"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-horey", "State": "blackhole"}]}]},
            expected_params={"Filters": [{"Name": "association.subnet-id", "Values": ["subnet-horey"]}]})
    item = call(mcp_server, "ec2_list_route_tables", {"subnet_id": "subnet-horey"})["items"][0]
    assert item["name"] == "rtb-horey-private"
    assert item["routes"] == [{"destination_cidr_block": "0.0.0.0/0", "nat_gateway_id": "nat-horey",
                               "state": "blackhole"}]


@pytest.mark.unit
def test_ec2_list_network_acls_sorted(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_network_acls", {"NetworkAcls": [{"NetworkAclId": "acl-horey", "Entries": [
        {"RuleNumber": 32767, "Egress": False, "RuleAction": "deny"},
        {"RuleNumber": 100, "Egress": True, "RuleAction": "allow"},
        {"RuleNumber": 100, "Egress": False, "RuleAction": "allow"}]}]})
    entries = call(mcp_server, "ec2_list_network_acls")["items"][0]["entries"]
    assert [(entry["egress"], entry["rule_number"]) for entry in entries] == [(False, 100), (False, 32767), (True, 100)]


@pytest.mark.unit
def test_ec2_get_reachability_analysis(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_network_insights_analyses", {"NetworkInsightsAnalyses": [{
        "NetworkInsightsAnalysisId": "nia-horey", "NetworkInsightsPathId": "nip-horey", "Status": "succeeded",
        "NetworkPathFound": False, "StartDate": NOW,
        "Explanations": [{"ExplanationCode": "ENI_SG_RULES_MISMATCH", "SecurityGroup": {"Id": "sg-horey"}}]}]},
            expected_params={"NetworkInsightsAnalysisIds": ["nia-horey"]})
    aws.add("ec2", "describe_network_insights_paths", {"NetworkInsightsPaths": [{
        "NetworkInsightsPathId": "nip-horey", "Source": "i-a", "Destination": "i-b", "Protocol": "tcp",
        "DestinationPort": 443}]}, expected_params={"NetworkInsightsPathIds": ["nip-horey"]})
    result = call(mcp_server, "ec2_get_reachability_analysis", {"analysis_id": "nia-horey"})
    assert result["network_path_found"] is False
    assert result["explanations"][0]["explanation_code"] == "ENI_SG_RULES_MISMATCH"
    assert result["path"]["destination_port"] == 443


@pytest.mark.unit
def test_ec2_get_reachability_analysis_missing(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_network_insights_analyses", {"NetworkInsightsAnalyses": []})
    assert "(not_found)" in call_error(mcp_server, "ec2_get_reachability_analysis", {"analysis_id": "nia-horey"})


@pytest.mark.unit
def test_ec2_describe_instance_status(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_instance_status", {"InstanceStatuses": [{
        "InstanceId": "i-horey", "InstanceState": {"Code": 16, "Name": "running"},
        "SystemStatus": {"Status": "impaired", "Details": [{"Name": "reachability", "Status": "failed"}]},
        "InstanceStatus": {"Status": "ok"}, "Events": [{"Code": "instance-retirement", "NotBefore": NOW}]}]},
            expected_params={"InstanceIds": ["i-horey"], "IncludeAllInstances": True})
    item = call(mcp_server, "ec2_describe_instance_status", {"instance_ids": ["i-horey"]})["items"][0]
    assert item["state"] == "running" and item["system_status"]["status"] == "impaired"
    assert item["events"][0]["code"] == "instance-retirement"


@pytest.mark.unit
def test_ec2_get_console_output_scrubbed_and_truncated(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "get_console_output", {"InstanceId": "i-horey", "Timestamp": NOW,
                                          "Output": base64.b64encode(
                                              b"boot\nexport DB_PASSWORD=password-horey\nkernel panic").decode()},
            expected_params={"InstanceId": "i-horey", "Latest": True})
    result = call(mcp_server, "ec2_get_console_output", {"instance_id": "i-horey", "max_chars": 30})
    assert "password-horey" not in result["output"]
    assert result["output"].endswith("kernel panic") and result["truncated"] is True and len(result["output"]) == 30


@pytest.mark.unit
def test_ec2_list_snapshots_only_own(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-horey", "State": "completed",
                                                         "Progress": "100%", "StartTime": NOW}]},
            expected_params={"Filters": [{"Name": "volume-id", "Values": ["vol-horey"]}], "OwnerIds": ["self"]})
    item = call(mcp_server, "ec2_list_snapshots", {"volume_id": "vol-horey"})["items"][0]
    assert item["snapshot_id"] == "snap-horey" and item["start_time"] == "2026-12-16T10:00:00Z"


@pytest.mark.unit
def test_ec2_list_volumes_by_instance(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_volumes", {"Volumes": [{"VolumeId": "vol-horey", "Size": 30, "VolumeType": "gp3",
                                                     "Tags": [{"Key": "Name", "Value": "vol-horey-root"}]}]},
            expected_params={"Filters": [{"Name": "attachment.instance-id", "Values": ["i-horey"]},
                                         {"Name": "status", "Values": ["in-use"]}]})
    item = call(mcp_server, "ec2_list_volumes", {"instance_id": "i-horey", "state": "in-use"})["items"][0]
    assert item["name"] == "vol-horey-root" and item["size"] == 30


# ---- IAM / STS / CloudTrail / tagging ----

@pytest.mark.unit
def test_iam_get_role(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    role = iam_role()
    role["RoleLastUsed"] = {"LastUsedDate": NOW, "Region": "us-east-1"}
    aws.add("iam", "get_role", {"Role": role}, expected_params={"RoleName": "role-horey"})
    aws.add("iam", "list_attached_role_policies", {"AttachedPolicies": [{"PolicyName": "policy-horey",
                                                                         "PolicyArn": POLICY_ARN}],
                                                   "IsTruncated": False})
    aws.add("iam", "list_role_policies", {"PolicyNames": ["inline-horey"], "IsTruncated": False})
    result = call(mcp_server, "iam_get_role", {"role_name": "role-horey"})
    assert result["trust_policy"]["Statement"][0]["Principal"] == {"Service": "ecs-tasks.amazonaws.com"}
    assert result["attached_policies"] == [{"name": "policy-horey", "arn": POLICY_ARN}]
    assert result["inline_policy_names"] == ["inline-horey"]
    assert result["last_used"] == {"date": "2026-12-16T10:00:00Z", "region": "us-east-1"}


@pytest.mark.unit
def test_iam_get_policy_document_managed_and_inline(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    document = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "ecs:Describe*",
                                                        "Resource": "*"}]}
    aws.add("iam", "get_policy", {"Policy": {"PolicyName": "policy-horey", "DefaultVersionId": "v3",
                                             "AttachmentCount": 2}}, expected_params={"PolicyArn": POLICY_ARN})
    aws.add("iam", "get_policy_version", {"PolicyVersion": {"Document": json.dumps(document), "VersionId": "v3"}},
            expected_params={"PolicyArn": POLICY_ARN, "VersionId": "v3"})
    result = call(mcp_server, "iam_get_policy_document", {"policy_arn": POLICY_ARN})
    assert result["version_id"] == "v3" and result["document"]["Statement"][0]["Action"] == "ecs:Describe*"
    aws.add("iam", "get_role_policy", {"RoleName": "role-horey", "PolicyName": "inline-horey",
                                       "PolicyDocument": json.dumps(document)})
    result = call(mcp_server, "iam_get_policy_document", {"role_name": "role-horey",
                                                          "inline_policy_name": "inline-horey"})
    assert result["policy_name"] == "inline-horey" and result["document"]["Version"] == "2012-10-17"


@pytest.mark.unit
def test_iam_simulate_principal_policy(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("iam", "simulate_principal_policy", {"EvaluationResults": [{
        "EvalActionName": "s3:GetBucketPolicy", "EvalResourceName": "*", "EvalDecision": "explicitDeny",
        "MatchedStatements": [{"SourcePolicyId": "policy-horey", "SourcePolicyType": "IAM Policy"}],
        "MissingContextValues": []}], "IsTruncated": False},
            expected_params={"PolicySourceArn": ROLE_ARN, "ActionNames": ["s3:GetBucketPolicy"]})
    item = call(mcp_server, "iam_simulate_principal_policy", {"principal_arn": ROLE_ARN,
                                                              "actions": ["s3:GetBucketPolicy"]})["items"][0]
    assert item["decision"] == "explicitDeny" and item["matched_statements"][0]["source_policy_id"] == "policy-horey"


@pytest.mark.unit
def test_sts_decode_authorization_message(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("sts", "decode_authorization_message",
            {"DecodedMessage": json.dumps({"allowed": False, "explicitDeny": True})},
            expected_params={"EncodedMessage": "encoded-horey"})
    assert call(mcp_server, "sts_decode_authorization_message",
                {"encoded_message": " encoded-horey\n"})["decoded"] == {"allowed": False, "explicitDeny": True}


@pytest.mark.unit
def test_iam_get_account_summary_and_access_key(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("iam", "get_account_summary", {"SummaryMap": {"Roles": 120, "RolesQuota": 1000}})
    assert call(mcp_server, "iam_get_account_summary")["summary"] == {"Roles": 120, "RolesQuota": 1000}
    aws.add("iam", "get_access_key_last_used", {"UserName": "user-horey", "AccessKeyLastUsed": {
        "LastUsedDate": NOW, "ServiceName": "s3", "Region": "us-east-1"}})
    result = call(mcp_server, "iam_get_access_key_last_used", {"access_key_id": "AKIAHOREY00000000000"})
    assert result == {"user_name": "user-horey", "last_used": {"last_used_date": "2026-12-16T10:00:00Z",
                                                               "service_name": "s3", "region": "us-east-1"}}


@pytest.mark.unit
def test_cloudtrail_lookup_events(aws: StubbedAWS, mcp_server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    del monkeypatch
    aws.add("cloudtrail", "lookup_events", {"Events": [
        cloudtrail_event("AuthorizeSecurityGroupIngress", "sg-horey"),
        cloudtrail_event("RevokeSecurityGroupIngress", "sg-horey")]})
    result = call(mcp_server, "cloudtrail_lookup_events", {"resource_name": "sg-horey",
                                                           "event_name": "AuthorizeSecurityGroupIngress",
                                                           "start_time": "2026-12-01T00:00:00Z",
                                                           "include_request_parameters": True})
    assert result["count"] == 1
    event = result["items"][0]
    assert event["principal_arn"].endswith("/user-horey") and event["session_issuer_arn"] == ROLE_ARN
    assert event["source_ip"] == "203.0.113.5" and event["error_code"] == "Client.UnauthorizedOperation"
    assert event["request_parameters"]["groupId"] == "sg-horey"
    dumped = json.dumps(result)
    for secret in ["password-horey", "token-horey-value", "session-horey"]:
        assert secret not in dumped


@pytest.mark.unit
def test_cloudtrail_lookup_events_sends_one_attribute(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": []}, expected_params={
        "StartTime": datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc),
        "EndTime": datetime.datetime(2026, 12, 2, tzinfo=datetime.timezone.utc),
        "LookupAttributes": [{"AttributeKey": "EventName", "AttributeValue": "PutRolePolicy"}]})
    call(mcp_server, "cloudtrail_lookup_events", {"event_name": "PutRolePolicy", "username": "user-horey",
                                                  "start_time": "2026-12-01", "end_time": "2026-12-02"})


@pytest.mark.unit
def test_resourcegroupstagging_get_resources(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("resourcegroupstaggingapi", "get_resources", {"ResourceTagMappingList": [{
        "ResourceARN": arn("ecs", "service/cluster-horey/mcp"), "Tags": [{"Key": "Name", "Value": "mcp"}]}]},
            expected_params={"TagFilters": [{"Key": "Name", "Values": ["mcp"]}, {"Key": "env_name"}],
                             "ResourceTypeFilters": ["ecs:service"]})
    result = call(mcp_server, "resourcegroupstagging_get_resources", {"tag_filters": {"Name": ["mcp"], "env_name": []},
                                                                      "resource_types": ["ecs:service"]})
    assert result["items"] == [{"arn": arn("ecs", "service/cluster-horey/mcp"), "tags": {"Name": "mcp"}}]
