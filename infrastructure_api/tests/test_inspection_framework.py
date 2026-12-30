"""
The read-only inspection framework: explicit horey.aws_api client methods for every declared operation, error
categories, the IAM policy generated from AWS_OPERATIONS (the only read-only guard), read-only tool annotations,
output formatting and secret scrubbing.
"""

import asyncio
import datetime
import json
from pathlib import Path

import boto3
import pytest
from inspection_stubs import StubbedAWS, fixture_aws, fixture_mcp_server, call_error  # pylint: disable= unused-import
from mcp.server.mcpserver import MCPServer

from horey.aws_api.aws_api import AWSAPI
from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.inspection_api import InspectionAPI
from horey.infrastructure_api.inspection_apis import (FORBIDDEN_IAM_ACTIONS, READ_ONLY_API_CLASSES,
                                                      get_read_only_iam_policy)
from horey.infrastructure_api.mcp_tools import register_mcp_tools
from horey.infrastructure_api.mcp_tools.aws_format import resource_name, snake_case, to_snake
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

AWS_API = AWSAPI()
POLICY_FILE_PATH = Path(__file__).parent.parent / "docs" / "aws_read_only_inspection_policy.json"

# IAM action names that differ from the boto3 operation name.
IAM_ACTION_EXCEPTIONS = {
    ("s3", "list_buckets"): "s3:ListAllMyBuckets",
    ("s3", "get_bucket_encryption"): "s3:GetEncryptionConfiguration",
    ("s3", "get_bucket_lifecycle_configuration"): "s3:GetLifecycleConfiguration",
    ("s3", "get_bucket_replication"): "s3:GetReplicationConfiguration",
    ("s3", "get_bucket_notification_configuration"): "s3:GetBucketNotification",
    ("s3", "get_bucket_cors"): "s3:GetBucketCORS",
    ("s3", "get_public_access_block"): "s3:GetBucketPublicAccessBlock",
    ("s3", "get_object_lock_configuration"): "s3:GetBucketObjectLockConfiguration",
    ("cloudwatch", "get_metric_data"): "cloudwatch:GetMetricData",
}
IAM_PREFIXES = {"elbv2": "elasticloadbalancing", "sesv2": "ses", "resourcegroupstaggingapi": "tag", "opensearch": "es"}

# boto3 client name -> AWSAPI client attribute.
AWS_API_CLIENTS = {"acm": "acm_client", "application-autoscaling": "application_autoscaling_client",
                   "cloudfront": "cloudfront_client", "cloudtrail": "cloudtrail_client",
                   "cloudwatch": "cloud_watch_client", "lambda": "lambda_client",
                   "dynamodb": "dynamodb_client", "ec2": "ec2_client", "ecs": "ecs_client", "eks": "eks_client",
                   "elasticache": "elasticache_client",
                   "elbv2": "elbv2_client", "iam": "iam_client", "opensearch": "opensearch_client",
                   "resourcegroupstaggingapi": "resource_groups_tagging_api_client", "route53": "route53_client",
                   "route53resolver": "route53resolver_client", "s3": "s3_client",
                   "secretsmanager": "secretsmanager_client", "ses": "ses_client",
                   "sesv2": "sesv2_client", "ssm": "ssm_client", "sts": "sts_client"}
# Client methods not named <operation>_raw / yield_<operation>_raw.
CLIENT_METHOD_EXCEPTIONS = {("cloudtrail", "lookup_events"): "yield_events_raw",
                            ("cloudwatch", "get_metric_data"): "get_metric_data_page_raw",
                            ("s3", "get_bucket_website"): "get_bucket_website_configuration_raw"}

INSPECTION_TOOL_PREFIXES = ("elb_", "ecs_", "route53_", "route53resolver_", "acm_", "application_autoscaling_",
                            "ec2_list_security_groups", "ec2_list_network_interfaces", "ec2_list_subnets",
                            "ec2_list_route_tables", "ec2_list_network_acls", "ec2_list_vpcs",
                            "ec2_list_nat_gateways", "ec2_list_vpc_endpoints", "ec2_get_reachability_analysis",
                            "ec2_list_reachability_analyses", "ec2_describe_instance_status",
                            "ec2_get_console_output", "ec2_list_volumes", "ec2_list_snapshots", "iam_", "sts_",
                            "cloudtrail_", "resourcegroupstagging_", "eks_", "sesv2_", "ses_", "dynamodb_", "s3_",
                            "cloudwatch_list_metrics", "cloudwatch_get_metric_data", "ssm_", "elasticache_",
                            "secretsmanager_", "opensearch_", "cloudfront_", "lambda_", "http_probe")
# Write tools sharing an inspection prefix: annotated destructive instead.
WRITE_TOOLS = {"ecs_set_desired_count"}


@pytest.mark.unit
@pytest.mark.parametrize("code, category", [
    ("AccessDenied", "access_denied"), ("AccessDeniedException", "access_denied"),
    ("UnauthorizedOperation", "access_denied"), ("LoadBalancerNotFound", "not_found"),
    ("InvalidSubnetID.NotFound", "not_found"), ("NoSuchBucketPolicy", "not_found"),
    ("ResourceNotFoundException", "not_found"), ("NoSuchEntity", "not_found"), ("Throttling", "throttling"),
    ("TooManyRequestsException", "throttling"), ("ValidationError", "invalid_request"),
    ("InvalidParameterValue", "invalid_request"), ("InternalFailure", "other")])
def test_error_categories(code: str, category: str) -> None:
    error = AWSAPIError("elbv2", "DescribeLoadBalancers", code, "message-horey")
    assert error.category == category
    assert str(error) == f"{code} ({category}) calling elbv2 DescribeLoadBalancers: message-horey"


@pytest.mark.unit
def test_param_validation_error_is_invalid_request(monkeypatch: pytest.MonkeyPatch) -> None:
    unstubbed = boto3.client("ec2", region_name="us-east-1", aws_access_key_id="testing",
                             aws_secret_access_key="testing")
    monkeypatch.setattr(AWS_API.ec2_client, "get_session_client", lambda region=None: unstubbed)
    with pytest.raises(AWSAPIError, match=r"ParamValidationError \(invalid_request\) calling ec2 describe_vpcs"):
        list(AWS_API.ec2_client.yield_describe_vpcs_raw(Region.get_region("us-east-1"), {"VpcIds": "vpc-not-a-list"}))


@pytest.mark.unit
def test_aws_operations_exist_and_match_iam_actions() -> None:
    for api_class in READ_ONLY_API_CLASSES:
        for service_name, operations in api_class.AWS_OPERATIONS.items():
            client = boto3.client(service_name, region_name="us-east-1", aws_access_key_id="testing",
                                  aws_secret_access_key="testing")
            for operation, action in operations.items():
                assert operation in client.meta.method_to_api_mapping, f"{service_name}.{operation}"
                expected = IAM_ACTION_EXCEPTIONS.get(
                    (service_name, operation),
                    f"{IAM_PREFIXES.get(service_name, service_name)}:{client.meta.method_to_api_mapping[operation]}")
                assert action == expected, f"{api_class.__name__} {service_name}.{operation}"


@pytest.mark.unit
def test_every_operation_has_an_explicit_aws_api_client_method() -> None:
    for api_class in READ_ONLY_API_CLASSES:
        for service_name, operations in api_class.AWS_OPERATIONS.items():
            client = getattr(AWS_API, AWS_API_CLIENTS[service_name])
            assert client.client_name == service_name
            for operation in operations:
                names = [CLIENT_METHOD_EXCEPTIONS.get((service_name, operation)), f"{operation}_raw",
                         f"yield_{operation}_raw"]
                assert any(name and hasattr(client, name) for name in names), \
                    f"{type(client).__name__} has no method for {api_class.__name__} {service_name}.{operation}"


@pytest.mark.unit
def test_iam_policy_is_least_privilege_and_published() -> None:
    policy = get_read_only_iam_policy()
    actions = [action for statement in policy["Statement"] for action in statement["Action"]]
    assert len(actions) == len(set(actions))
    assert all("*" not in action for action in actions)
    assert not set(actions) & set(FORBIDDEN_IAM_ACTIONS)
    assert all(statement["Effect"] == "Allow" for statement in policy["Statement"])
    assert json.loads(POLICY_FILE_PATH.read_text()) == policy, \
        "Regenerate: python -m horey.infrastructure_api.inspection_apis > docs/aws_read_only_inspection_policy.json"


@pytest.mark.unit
def test_inspection_tools_are_read_only(mcp_server: MCPServer) -> None:
    tools = asyncio.run(mcp_server.list_tools())
    inspection_tools = [tool for tool in tools
                        if tool.name.removeprefix("infrastructure_api_").startswith(INSPECTION_TOOL_PREFIXES)
                        and tool.name.removeprefix("infrastructure_api_") not in WRITE_TOOLS]
    assert len(inspection_tools) >= 8
    for tool in inspection_tools:
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, tool.name
        assert "configuration_name" in tool.input_schema["properties"], tool.name
        assert tool.description and len(tool.description) > 80, tool.name


@pytest.mark.unit
def test_inspection_tools_registered(tmp_path: Path) -> None:
    registry = MCPToolsRegistry(MCPServer("horey"), "infrastructure_api", tmp_path)
    register_mcp_tools(registry)
    names = [name.removeprefix("infrastructure_api_") for name in registry.tool_names]
    for name in ["elb_list_load_balancers", "elb_get_target_health", "ecs_list_services", "ecs_get_service",
                 "ecs_list_tasks", "ecs_get_task", "route53_list_hosted_zones", "route53_list_records"]:
        assert name in names


@pytest.mark.unit
@pytest.mark.parametrize("name, expected", [
    ("DNSName", "dns_name"), ("LoadBalancerArn", "load_balancer_arn"), ("taskDefinitionArn", "task_definition_arn"),
    ("Ipv6Address", "ipv6_address"), ("SSLPolicy", "ssl_policy"), ("VPCs", "vpcs"), ("TTL", "ttl"),
    ("privateIPv4Address", "private_ipv4_address"), ("HTTPCode", "http_code"), ("already_snake", "already_snake")])
def test_snake_case(name: str, expected: str) -> None:
    assert snake_case(name) == expected


@pytest.mark.unit
def test_to_snake_keeps_opaque_keys_and_formats_times() -> None:
    converted = to_snake({"CreatedTime": datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
                          "Tags": {"env_name": "development", "Name": "name-horey"},
                          "PolicyDocument": {"Statement": [{"Effect": "Allow"}]}, "Nested": [{"VpcId": "vpc-horey"}]})
    assert converted == {"created_time": "2026-01-02T03:04:05Z",
                         "tags": {"env_name": "development", "Name": "name-horey"},
                         "policy_document": {"Statement": [{"Effect": "Allow"}]},
                         "nested": [{"vpc_id": "vpc-horey"}]}


@pytest.mark.unit
def test_resource_name() -> None:
    assert resource_name("arn:aws:ecs:us-east-1:000000000000:task-definition/td-horey:7") == "td-horey:7"
    assert resource_name("arn:aws:sns:us-east-1:000000000000:topic-horey") == "topic-horey"


@pytest.mark.unit
def test_scrub_text() -> None:
    text = ("AWS_ACCESS_KEY_ID=AKIAABCDEFGHIJKLMNOP\npassword: hunter-horey\n"
            "postgres://user-horey:pass-horey@db.horey.com/db\nDB_PASSWORD=\"quoted horey\"\n"
            "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\nboot ok")
    scrubbed = InspectionAPI.scrub_text(text)
    for secret in ["AKIAABCDEFGHIJKLMNOP", "hunter-horey", "pass-horey", "quoted horey", "abc"]:
        assert secret not in scrubbed
    assert "boot ok" in scrubbed and "postgres://user-horey:" in scrubbed


@pytest.mark.unit
def test_is_secret_name() -> None:
    for name in ["DB_PASSWORD", "api_key", "GITHUB_TOKEN", "SECRET", "aws_access_key_id", "PRIVATE_KEY"]:
        assert InspectionAPI.is_secret_name(name), name
    for name in ["PORT", "LOG_LEVEL", "REGION", "SERVICE_NAME"]:
        assert not InspectionAPI.is_secret_name(name), name


@pytest.mark.unit
def test_limit_is_clamped() -> None:
    assert InspectionAPI.clamp_limit(0) == 50
    assert InspectionAPI.clamp_limit(10_000) == 500
    assert InspectionAPI.clamp_limit(-3) == 1
