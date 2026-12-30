"""
Read-only inspection tools, P0 (finding a service address): ELB load balancers and target health, ECS services and
tasks, Route 53 hosted zones and records. AWS stubbed with botocore Stubber.
"""

from typing import Any

import pytest
from inspection_stubs import NOW, StubbedAWS, arn, call, call_error, fixture_aws, fixture_mcp_server  # pylint: disable= unused-import
from mcp.server.mcpserver import MCPServer

# pylint: disable= missing-function-docstring

LB_ARN = arn("elasticloadbalancing", "loadbalancer/app/alb-horey-internal/50dc6c495c0c9188")
TG_ARN = arn("elasticloadbalancing", "targetgroup/tg-horey-mcp/73e2d6bc24d8a067")
CLUSTER = "cluster-horey"
SERVICE_ARN = arn("ecs", f"service/{CLUSTER}/service-horey-mcp")
TASK_ARN = arn("ecs", f"task/{CLUSTER}/0123456789abcdef0123456789abcdef")


def load_balancer(name: str, lb_arn: str = LB_ARN, scheme: str = "internal") -> dict[str, Any]:
    return {"LoadBalancerArn": lb_arn, "LoadBalancerName": name, "DNSName": f"internal-{name}-1.{'us-east-1'}.elb.amazonaws.com",
            "CanonicalHostedZoneId": "Z35SXDOTRQ7X7K", "CreatedTime": NOW, "Scheme": scheme, "VpcId": "vpc-horey",
            "State": {"Code": "active"}, "Type": "application",
            "AvailabilityZones": [{"ZoneName": "us-east-1a", "SubnetId": "subnet-horey-a"}],
            "SecurityGroups": ["sg-horey"], "IpAddressType": "ipv4"}


def ecs_service(name: str = "service-horey-mcp") -> dict[str, Any]:
    return {"serviceArn": arn("ecs", f"service/{CLUSTER}/{name}"), "serviceName": name, "status": "ACTIVE",
            "clusterArn": arn("ecs", f"cluster/{CLUSTER}"), "launchType": "FARGATE", "desiredCount": 1,
            "runningCount": 1, "pendingCount": 0, "taskDefinition": arn("ecs", "task-definition/td-horey-mcp:7"),
            "loadBalancers": [{"targetGroupArn": TG_ARN, "containerName": "mcp", "containerPort": 8080}],
            "networkConfiguration": {"awsvpcConfiguration": {"subnets": ["subnet-horey-a"],
                                                             "securityGroups": ["sg-horey"],
                                                             "assignPublicIp": "DISABLED"}},
            "healthCheckGracePeriodSeconds": 60, "createdAt": NOW,
            "deployments": [{"id": "ecs-svc/1", "status": "PRIMARY", "rolloutState": "COMPLETED", "desiredCount": 1,
                             "runningCount": 1, "pendingCount": 0, "failedTasks": 2,
                             "taskDefinition": arn("ecs", "task-definition/td-horey-mcp:7"), "createdAt": NOW}],
            "events": [{"id": str(index), "createdAt": NOW.replace(hour=index), "message": f"event-horey-{index}"}
                       for index in range(1, 6)]}


def ecs_task(stopped: bool = False) -> dict[str, Any]:
    task = {"taskArn": TASK_ARN, "taskDefinitionArn": arn("ecs", "task-definition/td-horey-mcp:7"),
            "lastStatus": "STOPPED" if stopped else "RUNNING", "desiredStatus": "STOPPED" if stopped else "RUNNING",
            "healthStatus": "HEALTHY", "launchType": "FARGATE", "availabilityZone": "us-east-1a", "startedAt": NOW,
            "group": "service:service-horey-mcp", "cpu": "256", "memory": "512",
            "attachments": [{"type": "ElasticNetworkInterface", "status": "ATTACHED",
                             "details": [{"name": "networkInterfaceId", "value": "eni-horey"},
                                         {"name": "privateIPv4Address", "value": "10.0.1.10"},
                                         {"name": "subnetId", "value": "subnet-horey-a"}]}],
            "containers": [{"name": "mcp", "image": "repo-horey/mcp:1", "lastStatus": "RUNNING"}]}
    if stopped:
        task.update({"stoppedAt": NOW, "stopCode": "EssentialContainerExited",
                     "stoppedReason": "Essential container in task exited",
                     "containers": [{"name": "mcp", "lastStatus": "STOPPED", "exitCode": 137,
                                     "reason": "OutOfMemoryError: Container killed due to memory usage"}]})
    return task


def hosted_zone(zone_id: str = "Z0HOREY", name: str = "horey.com.", private: bool = False) -> dict[str, Any]:
    return {"Id": f"/hostedzone/{zone_id}", "Name": name, "CallerReference": "ref-horey",
            "Config": {"PrivateZone": private, "Comment": "zone-horey"}, "ResourceRecordSetCount": 3}


def zones_page(zones: list[dict[str, Any]]) -> dict[str, Any]:
    return {"HostedZones": zones, "IsTruncated": False, "MaxItems": "100", "Marker": ""}


def records_page(records: list[dict[str, Any]]) -> dict[str, Any]:
    return {"ResourceRecordSets": records, "IsTruncated": False, "MaxItems": "300"}


RECORDS = [{"Name": "horey.com.", "Type": "NS", "TTL": 172800, "ResourceRecords": [{"Value": "ns-1.horey.com."}]},
           {"Name": "mcp.horey.com.", "Type": "A",
            "AliasTarget": {"HostedZoneId": "Z35SXDOTRQ7X7K", "EvaluateTargetHealth": True,
                            "DNSName": "internal-alb-horey-internal-1.us-east-1.elb.amazonaws.com."}},
           {"Name": "\\052.horey.com.", "Type": "CNAME", "TTL": 300, "SetIdentifier": "blue", "Weight": 10,
            "ResourceRecords": [{"Value": "web.horey.com"}]}]


# Every tool: (arguments, service and operation of its first AWS call, a "not found" error code of that call).
TOOLS = {
    "elb_list_load_balancers": ({}, "elbv2", "describe_load_balancers", "LoadBalancerNotFound"),
    "elb_get_target_health": ({"target_group_arn_or_name": "tg-horey-mcp"}, "elbv2", "describe_target_groups",
                              "TargetGroupNotFound"),
    "ecs_list_services": ({"cluster_name": CLUSTER}, "ecs", "list_services", "ClusterNotFoundException"),
    "ecs_get_service": ({"cluster_name": CLUSTER, "service_name": "service-horey-mcp"}, "ecs", "describe_services",
                        "ClusterNotFoundException"),
    "ecs_list_tasks": ({"cluster_name": CLUSTER}, "ecs", "list_tasks", "ClusterNotFoundException"),
    "ecs_get_task": ({"cluster_name": CLUSTER, "task_id": "0123"}, "ecs", "describe_tasks",
                     "ClusterNotFoundException"),
    "route53_list_hosted_zones": ({}, "route53", "list_hosted_zones", "NoSuchHostedZone"),
    "route53_list_records": ({"hosted_zone_id_or_name": "Z0HOREY"}, "route53", "get_hosted_zone",
                             "NoSuchHostedZone"),
}


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_access_denied(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, _ = TOOLS[tool_name]
    aws.error(service_name, operation, "AccessDenied", "User: role-horey is not authorized", 403)
    text = call_error(mcp_server, tool_name, arguments)
    assert "AccessDenied (access_denied)" in text
    assert "is not authorized" in text


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_not_found(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, code = TOOLS[tool_name]
    aws.error(service_name, operation, code, "resource-horey not found")
    assert f"{code} (not_found)" in call_error(mcp_server, tool_name, arguments)


# ---- ELB ----

@pytest.mark.unit
def test_elb_list_load_balancers(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    other_arn = LB_ARN.replace("alb-horey-internal", "alb-horey-public")
    aws.add("elbv2", "describe_load_balancers",
            {"LoadBalancers": [load_balancer("alb-horey-internal")], "NextMarker": "marker-horey"})
    aws.add("elbv2", "describe_load_balancers",
            {"LoadBalancers": [load_balancer("alb-horey-public", other_arn, "internet-facing")]},
            expected_params={"Marker": "marker-horey"})
    aws.add("elbv2", "describe_tags",
            {"TagDescriptions": [{"ResourceArn": LB_ARN, "Tags": [{"Key": "Name", "Value": "alb-horey-internal"},
                                                                  {"Key": "env_name", "Value": "development"}]},
                                 {"ResourceArn": other_arn}]},
            expected_params={"ResourceArns": [LB_ARN, other_arn]})
    result = call(mcp_server, "elb_list_load_balancers")
    assert result["count"] == 2 and result["truncated"] is False
    first = result["items"][0]
    assert first["dns_name"] == "internal-alb-horey-internal-1.us-east-1.elb.amazonaws.com"
    assert first["scheme"] == "internal" and first["state"] == "active" and first["type"] == "application"
    assert first["tags"] == {"Name": "alb-horey-internal", "env_name": "development"}
    assert first["created_time"] == "2026-12-16T10:00:00Z"
    assert first["availability_zones"] == [{"zone_name": "us-east-1a", "subnet_id": "subnet-horey-a", "addresses": []}]


@pytest.mark.unit
def test_elb_list_load_balancers_filters_and_truncates(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    names = ["alb-horey-mcp-a", "alb-horey-web", "alb-horey-mcp-b"]
    aws.add("elbv2", "describe_load_balancers",
            {"LoadBalancers": [load_balancer(name, LB_ARN.replace("alb-horey-internal", name)) for name in names]})
    aws.add("elbv2", "describe_tags", {"TagDescriptions": []})
    result = call(mcp_server, "elb_list_load_balancers", {"name_contains": "MCP", "limit": 1})
    assert [item["name"] for item in result["items"]] == ["alb-horey-mcp-a"]
    assert result["truncated"] is True


@pytest.mark.unit
def test_elb_list_load_balancers_by_tags(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    arns = {name: LB_ARN.replace("alb-horey-internal", name) for name in ["alb-horey-a", "alb-horey-b"]}
    aws.add("elbv2", "describe_load_balancers", {"LoadBalancers": [load_balancer(name, lb_arn)
                                                                   for name, lb_arn in arns.items()]})
    aws.add("elbv2", "describe_tags", {"TagDescriptions": [
        {"ResourceArn": arns["alb-horey-a"], "Tags": [{"Key": "env_name", "Value": "production"}]},
        {"ResourceArn": arns["alb-horey-b"], "Tags": [{"Key": "env_name", "Value": "development"}]}]})
    result = call(mcp_server, "elb_list_load_balancers", {"tags": {"env_name": ["dev*"]}})
    assert [item["name"] for item in result["items"]] == ["alb-horey-b"]


@pytest.mark.unit
def test_elb_list_load_balancers_empty(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elbv2", "describe_load_balancers", {"LoadBalancers": []})
    assert call(mcp_server, "elb_list_load_balancers") == {"items": [], "count": 0, "truncated": False}


@pytest.mark.unit
def test_elb_get_target_health(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elbv2", "describe_target_groups", {"TargetGroups": [{
        "TargetGroupArn": TG_ARN, "TargetGroupName": "tg-horey-mcp", "Protocol": "HTTP", "Port": 8080,
        "VpcId": "vpc-horey", "HealthCheckProtocol": "HTTP", "HealthCheckPort": "traffic-port",
        "HealthCheckEnabled": True, "HealthCheckIntervalSeconds": 30, "HealthCheckTimeoutSeconds": 5,
        "HealthyThresholdCount": 5, "UnhealthyThresholdCount": 2, "HealthCheckPath": "/health",
        "Matcher": {"HttpCode": "200"}, "LoadBalancerArns": [LB_ARN], "TargetType": "ip"}]},
            expected_params={"Names": ["tg-horey-mcp"]})
    aws.add("elbv2", "describe_target_health", {"TargetHealthDescriptions": [
        {"Target": {"Id": "10.0.1.10", "Port": 8080, "AvailabilityZone": "us-east-1a"},
         "HealthCheckPort": "8080", "TargetHealth": {"State": "healthy"}},
        {"Target": {"Id": "10.0.2.20", "Port": 8080, "AvailabilityZone": "us-east-1b"}, "HealthCheckPort": "8080",
         "TargetHealth": {"State": "unhealthy", "Reason": "Target.ResponseCodeMismatch",
                          "Description": "Health checks failed with these codes: [404]"}}]},
            expected_params={"TargetGroupArn": TG_ARN})
    result = call(mcp_server, "elb_get_target_health", {"target_group_arn_or_name": "tg-horey-mcp"})
    assert result["target_group"]["health_check"]["path"] == "/health"
    assert result["target_group"]["health_check"]["matcher"] == {"http_code": "200"}
    assert result["state_counts"] == {"healthy": 1, "unhealthy": 1}
    assert result["targets"][1] == {"id": "10.0.2.20", "port": 8080, "availability_zone": "us-east-1b",
                                    "health_check_port": "8080", "state": "unhealthy",
                                    "reason": "Target.ResponseCodeMismatch",
                                    "description": "Health checks failed with these codes: [404]"}


@pytest.mark.unit
def test_elb_get_target_health_by_arn_empty(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elbv2", "describe_target_groups", {"TargetGroups": [{"TargetGroupArn": TG_ARN}]},
            expected_params={"TargetGroupArns": [TG_ARN]})
    aws.add("elbv2", "describe_target_health", {"TargetHealthDescriptions": []})
    result = call(mcp_server, "elb_get_target_health", {"target_group_arn_or_name": TG_ARN})
    assert result["targets"] == [] and result["state_counts"] == {}


# ---- ECS ----

@pytest.mark.unit
def test_ecs_list_services(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "list_services", {"serviceArns": [SERVICE_ARN, arn("ecs", f"service/{CLUSTER}/service-horey-web")]},
            expected_params={"cluster": CLUSTER})
    aws.add("ecs", "describe_services", {"services": [ecs_service("service-horey-web"), ecs_service()],
                                         "failures": []},
            expected_params={"cluster": CLUSTER, "services": [SERVICE_ARN,
                                                              arn("ecs", f"service/{CLUSTER}/service-horey-web")]})
    result = call(mcp_server, "ecs_list_services", {"cluster_name": CLUSTER})
    assert [item["name"] for item in result["items"]] == ["service-horey-mcp", "service-horey-web"]
    assert result["items"][0]["task_definition"] == "td-horey-mcp:7"
    assert result["items"][0]["load_balanced"] is True


@pytest.mark.unit
def test_ecs_list_services_truncated(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "list_services", {"serviceArns": [SERVICE_ARN, arn("ecs", f"service/{CLUSTER}/service-horey-mcp2")],
                                     "nextToken": "token-horey"})
    aws.add("ecs", "describe_services", {"services": [ecs_service()]},
            expected_params={"cluster": CLUSTER, "services": [SERVICE_ARN]})
    result = call(mcp_server, "ecs_list_services", {"cluster_name": CLUSTER, "name_contains": "mcp", "limit": 1})
    assert result["count"] == 1 and result["truncated"] is True


@pytest.mark.unit
def test_ecs_list_services_empty(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "list_services", {"serviceArns": []})
    assert call(mcp_server, "ecs_list_services", {"cluster_name": CLUSTER})["items"] == []


@pytest.mark.unit
def test_ecs_get_service(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "describe_services", {"services": [ecs_service()]},
            expected_params={"cluster": CLUSTER, "services": ["service-horey-mcp"]})
    result = call(mcp_server, "ecs_get_service", {"cluster_name": CLUSTER, "service_name": "service-horey-mcp",
                                                  "events_limit": 2})
    assert result["load_balancers"] == [{"target_group_arn": TG_ARN, "load_balancer_name": None,
                                         "container_name": "mcp", "container_port": 8080}]
    assert result["network_configuration"] == {"subnets": ["subnet-horey-a"], "security_groups": ["sg-horey"],
                                               "assign_public_ip": "DISABLED"}
    assert result["deployments"][0]["failed_tasks"] == 2
    assert result["events_total"] == 5
    assert [event["message"] for event in result["events"]] == ["event-horey-5", "event-horey-4"]


@pytest.mark.unit
def test_ecs_get_service_missing(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "describe_services", {"services": [], "failures": [
        {"arn": arn("ecs", f"service/{CLUSTER}/service-horey-missing"), "reason": "MISSING"}]})
    text = call_error(mcp_server, "ecs_get_service", {"cluster_name": CLUSTER, "service_name": "service-horey-missing"})
    assert "ServiceNotFoundException (not_found)" in text and "service-horey-missing: MISSING" in text


@pytest.mark.unit
def test_ecs_list_tasks_with_stopped(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    stopped_arn = TASK_ARN.replace("0123456789", "9999999999")
    aws.add("ecs", "list_tasks", {"taskArns": [TASK_ARN]},
            expected_params={"cluster": CLUSTER, "serviceName": "service-horey-mcp", "desiredStatus": "RUNNING"})
    aws.add("ecs", "list_tasks", {"taskArns": [stopped_arn]},
            expected_params={"cluster": CLUSTER, "serviceName": "service-horey-mcp", "desiredStatus": "STOPPED"})
    stopped = ecs_task(stopped=True)
    stopped["taskArn"] = stopped_arn
    aws.add("ecs", "describe_tasks", {"tasks": [ecs_task(), stopped]},
            expected_params={"cluster": CLUSTER, "tasks": [TASK_ARN, stopped_arn]})
    aws.add("ec2", "describe_network_interfaces", {"NetworkInterfaces": [
        {"NetworkInterfaceId": "eni-horey", "Association": {"PublicIp": "203.0.113.10"}}]},
            expected_params={"Filters": [{"Name": "network-interface-id", "Values": ["eni-horey"]}]})
    result = call(mcp_server, "ecs_list_tasks", {"cluster_name": CLUSTER, "service_name": "service-horey-mcp",
                                                 "include_stopped_recent": True})
    running, stopped_task = result["items"]
    assert running["network_interfaces"] == [{"network_interface_id": "eni-horey", "private_ipv4_address": "10.0.1.10",
                                              "subnet_id": "subnet-horey-a", "attachment_status": "ATTACHED",
                                              "public_ip": "203.0.113.10"}]
    assert stopped_task["stopped_reason"] == "Essential container in task exited"
    assert stopped_task["containers"][0]["exit_code"] == 137
    assert "OutOfMemoryError" in stopped_task["containers"][0]["reason"]


@pytest.mark.unit
def test_ecs_list_tasks_truncated(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "list_tasks", {"taskArns": [TASK_ARN, TASK_ARN + "2"]})
    aws.add("ecs", "describe_tasks", {"tasks": [ecs_task()]})
    aws.add("ec2", "describe_network_interfaces", {"NetworkInterfaces": []})
    result = call(mcp_server, "ecs_list_tasks", {"cluster_name": CLUSTER, "limit": 1})
    assert result["count"] == 1 and result["truncated"] is True
    assert result["items"][0]["network_interfaces"][0]["public_ip"] is None


@pytest.mark.unit
def test_ecs_list_tasks_empty(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "list_tasks", {"taskArns": []})
    assert call(mcp_server, "ecs_list_tasks", {"cluster_name": CLUSTER})["items"] == []


@pytest.mark.unit
def test_ecs_get_task(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "describe_tasks", {"tasks": [ecs_task()]}, expected_params={"cluster": CLUSTER, "tasks": ["0123"]})
    aws.add("ec2", "describe_network_interfaces", {"NetworkInterfaces": []})
    result = call(mcp_server, "ecs_get_task", {"cluster_name": CLUSTER, "task_id": "0123"})
    assert result["task_id"] == "0123456789abcdef0123456789abcdef"
    assert result["network_interfaces"][0]["private_ipv4_address"] == "10.0.1.10"


@pytest.mark.unit
def test_ecs_get_task_missing(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ecs", "describe_tasks", {"tasks": [], "failures": [{"arn": TASK_ARN, "reason": "MISSING"}]})
    assert "TaskNotFoundException (not_found)" in call_error(mcp_server, "ecs_get_task",
                                                             {"cluster_name": CLUSTER, "task_id": "0123"})


# ---- Route 53 ----

@pytest.mark.unit
def test_route53_list_hosted_zones(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "list_hosted_zones", zones_page([hosted_zone(), hosted_zone("Z0PRIVATE", "internal.horey.com.",
                                                                                   private=True)]))
    aws.add("route53", "get_hosted_zone", {"HostedZone": hosted_zone("Z0PRIVATE", "internal.horey.com.", True),
                                           "VPCs": [{"VPCRegion": "us-east-1", "VPCId": "vpc-horey"}]},
            expected_params={"Id": "/hostedzone/Z0PRIVATE"})
    result = call(mcp_server, "route53_list_hosted_zones")
    assert result["items"][0] == {"id": "Z0HOREY", "name": "horey.com.", "private": False, "comment": "zone-horey",
                                  "record_count": 3}
    assert result["items"][1]["vpcs"] == [{"vpc_region": "us-east-1", "vpc_id": "vpc-horey"}]


@pytest.mark.unit
def test_route53_list_hosted_zones_filtered_truncated(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "list_hosted_zones", zones_page([hosted_zone("Z1", "a.horey.com."), hosted_zone("Z2", "b.horey.com."),
                                                        hosted_zone("Z3", "c.horey.com.", private=True)]))
    result = call(mcp_server, "route53_list_hosted_zones", {"private_only": False, "limit": 1})
    assert [item["id"] for item in result["items"]] == ["Z1"] and result["truncated"] is True


@pytest.mark.unit
def test_route53_list_hosted_zones_empty(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "list_hosted_zones", zones_page([]))
    assert call(mcp_server, "route53_list_hosted_zones")["items"] == []


@pytest.mark.unit
def test_route53_list_records_by_zone_name(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "list_hosted_zones", zones_page([hosted_zone(), hosted_zone("Z0OTHER", "other.horey.com.")]))
    aws.add("route53", "list_resource_record_sets", records_page(RECORDS), expected_params={"HostedZoneId": "Z0HOREY"})
    result = call(mcp_server, "route53_list_records", {"hosted_zone_id_or_name": "horey.com"})
    assert result["hosted_zone"]["id"] == "Z0HOREY" and result["count"] == 3
    alias = result["items"][1]
    assert alias["name"] == "mcp.horey.com." and alias["routing_policy"] == "simple"
    assert alias["alias_target"]["dns_name"] == "internal-alb-horey-internal-1.us-east-1.elb.amazonaws.com."
    weighted = result["items"][2]
    assert weighted["name"] == "*.horey.com." and weighted["routing_policy"] == "weighted"
    assert weighted["weight"] == 10 and weighted["values"] == ["web.horey.com"]


@pytest.mark.unit
def test_route53_list_records_filtered_truncated(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "get_hosted_zone", {"HostedZone": hosted_zone()}, expected_params={"Id": "Z0HOREY"})
    aws.add("route53", "list_resource_record_sets", records_page(RECORDS + [dict(RECORDS[1], Name="mcp2.horey.com.")]))
    result = call(mcp_server, "route53_list_records", {"hosted_zone_id_or_name": "/hostedzone/Z0HOREY",
                                                       "name_contains": "MCP", "type": "a", "limit": 1})
    assert [item["name"] for item in result["items"]] == ["mcp.horey.com."] and result["truncated"] is True


@pytest.mark.unit
def test_route53_list_records_empty(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "get_hosted_zone", {"HostedZone": hosted_zone()})
    aws.add("route53", "list_resource_record_sets", records_page([]))
    assert call(mcp_server, "route53_list_records", {"hosted_zone_id_or_name": "Z0HOREY"})["items"] == []


@pytest.mark.unit
def test_route53_list_records_ambiguous_zone_name(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "list_hosted_zones", zones_page([hosted_zone("Z0PUBLIC"), hosted_zone("Z0PRIVATE", private=True)]))
    text = call_error(mcp_server, "route53_list_records", {"hosted_zone_id_or_name": "horey.com."})
    assert "InvalidInput (invalid_request)" in text and "Z0PUBLIC (public), Z0PRIVATE (private)" in text


@pytest.mark.unit
def test_route53_list_records_unknown_zone_name(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "list_hosted_zones", zones_page([hosted_zone()]))
    assert "NoSuchHostedZone (not_found)" in call_error(mcp_server, "route53_list_records",
                                                        {"hosted_zone_id_or_name": "missing.horey.com"})
