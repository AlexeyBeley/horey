"""
Read-only inspection tools, P2: EKS, SES/SESv2, DynamoDB metadata, S3 bucket configuration, Route 53 extras and
Resolver, CloudWatch metrics, SSM parameter metadata. AWS stubbed with botocore Stubber.
"""

import copy
import datetime
import json

import pytest
from inspection_stubs import NOW, StubbedAWS, arn, call, call_error, fixture_aws, fixture_mcp_server  # pylint: disable= unused-import
from mcp.server.mcpserver import MCPServer

# pylint: disable= missing-function-docstring

CLUSTER = "cluster-horey"
ROLE_ARN = "arn:aws:iam::000000000000:role/role-horey"
TABLE = "table-horey"
BUCKET = "bucket-horey"

# Every tool: (arguments, service and operation of its first AWS call, a "not found" error code of that call).
TOOLS = {
    "eks_list_clusters": ({}, "eks", "list_clusters", "ResourceNotFoundException"),
    "eks_get_cluster": ({"cluster_name": CLUSTER}, "eks", "describe_cluster", "ResourceNotFoundException"),
    "eks_list_nodegroups": ({"cluster_name": CLUSTER}, "eks", "list_nodegroups", "ResourceNotFoundException"),
    "eks_get_nodegroup": ({"cluster_name": CLUSTER, "nodegroup_name": "ng-horey"}, "eks", "describe_nodegroup",
                          "ResourceNotFoundException"),
    "eks_list_fargate_profiles": ({"cluster_name": CLUSTER}, "eks", "list_fargate_profiles",
                                  "ResourceNotFoundException"),
    "eks_list_addons": ({"cluster_name": CLUSTER}, "eks", "list_addons", "ResourceNotFoundException"),
    "eks_list_access_entries": ({"cluster_name": CLUSTER}, "eks", "list_access_entries", "ResourceNotFoundException"),
    "sesv2_get_account": ({}, "sesv2", "get_account", "NotFoundException"),
    "sesv2_list_email_identities": ({}, "sesv2", "list_email_identities", "NotFoundException"),
    "sesv2_get_email_identity": ({"identity": "horey.com"}, "sesv2", "get_email_identity", "NotFoundException"),
    "sesv2_list_configuration_sets": ({}, "sesv2", "list_configuration_sets", "NotFoundException"),
    "sesv2_get_configuration_set": ({"name": "cs-horey"}, "sesv2", "get_configuration_set", "NotFoundException"),
    "sesv2_list_dedicated_ip_pools": ({}, "sesv2", "list_dedicated_ip_pools", "NotFoundException"),
    "sesv2_get_dedicated_ips": ({"pool_name": "pool-horey"}, "sesv2", "get_dedicated_ips", "NotFoundException"),
    "sesv2_get_suppressed_destination_summary": ({}, "sesv2", "list_suppressed_destinations", "NotFoundException"),
    "ses_get_send_statistics": ({}, "ses", "get_send_statistics", "NotFound"),
    "ses_list_receipt_rule_sets": ({}, "ses", "list_receipt_rule_sets", "RuleSetDoesNotExist"),
    "ses_describe_active_receipt_rule_set": ({}, "ses", "describe_active_receipt_rule_set", "RuleSetDoesNotExist"),
    "dynamodb_list_tables": ({}, "dynamodb", "list_tables", "ResourceNotFoundException"),
    "dynamodb_describe_table": ({"table_name": TABLE}, "dynamodb", "describe_table", "ResourceNotFoundException"),
    "dynamodb_describe_continuous_backups": ({"table_name": TABLE}, "dynamodb", "describe_continuous_backups",
                                             "TableNotFoundException"),
    "dynamodb_describe_time_to_live": ({"table_name": TABLE}, "dynamodb", "describe_time_to_live",
                                       "ResourceNotFoundException"),
    "dynamodb_list_backups": ({}, "dynamodb", "list_backups", "ResourceNotFoundException"),
    "dynamodb_describe_limits": ({}, "dynamodb", "describe_limits", "ResourceNotFoundException"),
    "s3_list_buckets": ({}, "s3", "list_buckets", "NoSuchBucket"),
    "s3_get_bucket_config": ({"bucket_name": BUCKET}, "s3", "get_bucket_location", "NoSuchBucket"),
    "route53_list_health_checks": ({}, "route53", "list_health_checks", "NoSuchHealthCheck"),
    "route53_get_health_check_status": ({"health_check_id": "hc-horey"}, "route53", "get_health_check_status",
                                        "NoSuchHealthCheck"),
    "route53_test_dns_answer": ({"hosted_zone_id": "Z0HOREY", "record_name": "mcp.horey.com", "record_type": "a"},
                                "route53", "test_dns_answer", "NoSuchHostedZone"),
    "route53_list_query_logging_configs": ({}, "route53", "list_query_logging_configs", "NoSuchHostedZone"),
    "route53resolver_list_rules": ({}, "route53resolver", "list_resolver_rules", "ResourceNotFoundException"),
    "route53resolver_list_endpoints": ({}, "route53resolver", "list_resolver_endpoints", "ResourceNotFoundException"),
    "cloudwatch_list_metrics": ({}, "cloudwatch", "list_metrics", "ResourceNotFound"),
    "cloudwatch_get_metric_data": ({"namespace": "AWS/ECS", "metric_name": "CPUUtilization"}, "cloudwatch",
                                   "get_metric_data", "ResourceNotFound"),
    "ssm_list_parameter_metadata": ({}, "ssm", "describe_parameters", "ParameterNotFound"),
}

# List tools with a limit: (arguments, service, operation, result key, one AWS item, extra response fields).
LIST_TOOLS = {
    "eks_list_clusters": ({}, "eks", "list_clusters", "clusters", "cluster-horey", {}),
    "sesv2_list_email_identities": ({}, "sesv2", "list_email_identities", "EmailIdentities",
                                    {"IdentityName": "horey.com"}, {}),
    "sesv2_list_configuration_sets": ({}, "sesv2", "list_configuration_sets", "ConfigurationSets", "cs-horey", {}),
    "dynamodb_list_tables": ({}, "dynamodb", "list_tables", "TableNames", TABLE, {}),
    "dynamodb_list_backups": ({}, "dynamodb", "list_backups", "BackupSummaries", {"TableName": TABLE}, {}),
    "s3_list_buckets": ({}, "s3", "list_buckets", "Buckets", {"Name": BUCKET}, {}),
    "route53_list_health_checks": ({}, "route53", "list_health_checks", "HealthChecks",
                                   {"Id": "hc-horey", "CallerReference": "ref-horey",
                                    "HealthCheckConfig": {"Type": "HTTPS"}, "HealthCheckVersion": 1},
                                   {"Marker": "", "IsTruncated": False, "MaxItems": "100"}),
    "route53resolver_list_rules": ({}, "route53resolver", "list_resolver_rules", "ResolverRules", {"Id": "rslvr-rr-1"},
                                   {}),
    "cloudwatch_list_metrics": ({}, "cloudwatch", "list_metrics", "Metrics", {"Namespace": "AWS/ECS"}, {}),
    "ssm_list_parameter_metadata": ({}, "ssm", "describe_parameters", "Parameters", {"Name": "/app-horey/p"}, {}),
}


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
    if "NotFound" in code or code.startswith("NoSuch"):
        assert f"{code} (not_found)" in text


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(LIST_TOOLS))
def test_list_empty(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, key, _, extra = LIST_TOOLS[tool_name]
    aws.add(service_name, operation, {key: [], **extra})
    result = call(mcp_server, tool_name, arguments)
    assert result["items"] == [] and result["count"] == 0 and result["truncated"] is False


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(set(LIST_TOOLS) - {"route53resolver_list_rules"}))
def test_list_truncated(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, key, item, extra = LIST_TOOLS[tool_name]
    aws.add(service_name, operation, {key: [copy.deepcopy(item), copy.deepcopy(item)], **extra})
    result = call(mcp_server, tool_name, {**arguments, "limit": 1})
    assert result["count"] == 1 and result["truncated"] is True


# ---- EKS ----

@pytest.mark.unit
def test_eks_get_cluster_without_certificate(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("eks", "describe_cluster", {"cluster": {
        "name": CLUSTER, "version": "1.31", "status": "ACTIVE", "endpoint": "https://eks.horey.com",
        "certificateAuthority": {"data": "certificate-data-horey"},
        "resourcesVpcConfig": {"subnetIds": ["subnet-horey"], "endpointPublicAccess": False,
                               "endpointPrivateAccess": True},
        "identity": {"oidc": {"issuer": "https://oidc.horey.com"}}, "tags": {"env_name": "development"}}},
            expected_params={"name": CLUSTER})
    result = call(mcp_server, "eks_get_cluster", {"cluster_name": CLUSTER})
    assert result["resources_vpc_config"]["endpoint_public_access"] is False
    assert result["tags"] == {"env_name": "development"}
    assert "certificate-data-horey" not in json.dumps(result)


@pytest.mark.unit
def test_eks_list_nodegroups_and_addons(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("eks", "list_nodegroups", {"nodegroups": ["ng-horey"]}, expected_params={"clusterName": CLUSTER})
    aws.add("eks", "describe_nodegroup", {"nodegroup": {
        "nodegroupName": "ng-horey", "status": "DEGRADED", "instanceTypes": ["t3.large"],
        "scalingConfig": {"minSize": 1, "maxSize": 3, "desiredSize": 2},
        "health": {"issues": [{"code": "AsgInstanceLaunchFailures", "message": "capacity"}]}}},
            expected_params={"clusterName": CLUSTER, "nodegroupName": "ng-horey"})
    item = call(mcp_server, "eks_list_nodegroups", {"cluster_name": CLUSTER})["items"][0]
    assert item["health"]["issues"][0]["code"] == "AsgInstanceLaunchFailures"
    aws.add("eks", "list_addons", {"addons": ["vpc-cni"]})
    aws.add("eks", "describe_addon", {"addon": {"addonName": "vpc-cni", "status": "ACTIVE",
                                                "configurationValues": "{\"env\": {\"TOKEN\": \"token-horey\"}}"}},
            expected_params={"clusterName": CLUSTER, "addonName": "vpc-cni"})
    result = call(mcp_server, "eks_list_addons", {"cluster_name": CLUSTER})
    assert result["items"][0]["status"] == "ACTIVE" and "token-horey" not in json.dumps(result)


@pytest.mark.unit
def test_eks_list_access_entries(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("eks", "list_access_entries", {"accessEntries": [ROLE_ARN]})
    aws.add("eks", "describe_access_entry", {"accessEntry": {"principalArn": ROLE_ARN, "username": "user-horey",
                                                             "kubernetesGroups": ["group-horey"], "type": "STANDARD"}},
            expected_params={"clusterName": CLUSTER, "principalArn": ROLE_ARN})
    item = call(mcp_server, "eks_list_access_entries", {"cluster_name": CLUSTER})["items"][0]
    assert item["kubernetes_groups"] == ["group-horey"]


# ---- SES ----

@pytest.mark.unit
def test_sesv2_get_account_without_contacts(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("sesv2", "get_account", {"ProductionAccessEnabled": False, "SendingEnabled": True,
                                     "EnforcementStatus": "HEALTHY",
                                     "SendQuota": {"Max24HourSend": 200.0, "MaxSendRate": 1.0, "SentLast24Hours": 5.0},
                                     "Details": {"MailType": "TRANSACTIONAL", "WebsiteURL": "https://horey.com",
                                                 "AdditionalContactEmailAddresses": ["user-horey@horey.com"]}})
    result = call(mcp_server, "sesv2_get_account")
    assert result["production_access_enabled"] is False and result["send_quota"]["sent_last24_hours"] == 5.0
    assert "user-horey" not in json.dumps(result)


@pytest.mark.unit
def test_sesv2_identities_masked(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("sesv2", "list_email_identities", {"EmailIdentities": [
        {"IdentityType": "DOMAIN", "IdentityName": "horey.com", "VerificationStatus": "SUCCESS"},
        {"IdentityType": "EMAIL_ADDRESS", "IdentityName": "user-horey@horey.com", "VerificationStatus": "PENDING"}]})
    result = call(mcp_server, "sesv2_list_email_identities")
    assert [item["identity_name"] for item in result["items"]] == ["horey.com", "***@horey.com"]
    aws.add("sesv2", "get_email_identity", {"IdentityType": "EMAIL_ADDRESS", "VerifiedForSendingStatus": True,
                                            "DkimAttributes": {"Status": "SUCCESS", "Tokens": ["t1", "t2", "t3"]},
                                            "Policies": {"policy-horey": "{\"Statement\": []}"}},
            expected_params={"EmailIdentity": "user-horey@horey.com"})
    result = call(mcp_server, "sesv2_get_email_identity", {"identity": "user-horey@horey.com"})
    assert result["identity_name"] == "***@horey.com" and result["policy_names"] == ["policy-horey"]
    assert result["dkim_attributes"] == {"status": "SUCCESS", "token_count": 3}
    assert "user-horey" not in json.dumps(result)


@pytest.mark.unit
def test_sesv2_get_configuration_set(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("sesv2", "get_configuration_set", {"ConfigurationSetName": "cs-horey",
                                               "ReputationOptions": {"ReputationMetricsEnabled": True}},
            expected_params={"ConfigurationSetName": "cs-horey"})
    aws.add("sesv2", "get_configuration_set_event_destinations", {"EventDestinations": [{
        "Name": "sns-horey", "Enabled": True, "MatchingEventTypes": ["BOUNCE", "COMPLAINT"],
        "SnsDestination": {"TopicArn": arn("sns", "topic-horey")}}]})
    result = call(mcp_server, "sesv2_get_configuration_set", {"name": "cs-horey"})
    assert result["event_destinations"][0]["sns_destination"]["topic_arn"] == arn("sns", "topic-horey")


@pytest.mark.unit
def test_sesv2_dedicated_ips(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("sesv2", "list_dedicated_ip_pools", {"DedicatedIpPools": ["pool-horey"]})
    assert call(mcp_server, "sesv2_list_dedicated_ip_pools")["items"] == ["pool-horey"]
    aws.add("sesv2", "get_dedicated_ips", {"DedicatedIps": [{"Ip": "203.0.113.7", "WarmupStatus": "IN_PROGRESS",
                                                             "WarmupPercentage": 40, "PoolName": "pool-horey"}]},
            expected_params={"PoolName": "pool-horey"})
    item = call(mcp_server, "sesv2_get_dedicated_ips", {"pool_name": "pool-horey"})["items"][0]
    assert item["warmup_percentage"] == 40


@pytest.mark.unit
def test_sesv2_suppressed_destination_summary_counts_only(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    summaries = [{"EmailAddress": f"user{index}-horey@horey.com", "Reason": reason, "LastUpdateTime": NOW}
                 for index, reason in enumerate(["BOUNCE", "BOUNCE", "COMPLAINT", "BOUNCE"])]
    aws.add("sesv2", "list_suppressed_destinations", {"SuppressedDestinationSummaries": summaries[:2],
                                                      "NextToken": "token-horey"})
    aws.add("sesv2", "list_suppressed_destinations", {"SuppressedDestinationSummaries": summaries[2:]},
            expected_params={"NextToken": "token-horey"})
    result = call(mcp_server, "sesv2_get_suppressed_destination_summary")
    assert result == {"counts_by_reason": {"BOUNCE": 3, "COMPLAINT": 1}, "scanned": 4, "truncated": False}


@pytest.mark.unit
def test_sesv2_suppressed_destination_summary_truncated(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("sesv2", "list_suppressed_destinations", {"SuppressedDestinationSummaries": [
        {"EmailAddress": "user-horey@horey.com", "Reason": "BOUNCE", "LastUpdateTime": NOW}] * 3})
    result = call(mcp_server, "sesv2_get_suppressed_destination_summary", {"max_scanned": 2})
    assert result == {"counts_by_reason": {"BOUNCE": 2}, "scanned": 2, "truncated": True}


@pytest.mark.unit
def test_ses_get_send_statistics(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ses", "get_send_statistics", {"SendDataPoints": [
        {"Timestamp": NOW, "DeliveryAttempts": 100, "Bounces": 4, "Complaints": 1, "Rejects": 0},
        {"Timestamp": NOW - datetime.timedelta(minutes=15), "DeliveryAttempts": 100, "Bounces": 0, "Complaints": 0,
         "Rejects": 0}]})
    result = call(mcp_server, "ses_get_send_statistics")
    assert result["totals"]["delivery_attempts"] == 200 and result["bounce_rate"] == 0.02
    assert result["items"][0]["timestamp"] < result["items"][1]["timestamp"]


@pytest.mark.unit
def test_ses_receipt_rules_masked(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ses", "list_receipt_rule_sets", {"RuleSets": [{"Name": "rules-horey", "CreatedTimestamp": NOW}]})
    assert call(mcp_server, "ses_list_receipt_rule_sets")["items"][0]["name"] == "rules-horey"
    aws.add("ses", "describe_active_receipt_rule_set", {
        "Metadata": {"Name": "rules-horey"},
        "Rules": [{"Name": "rule-horey", "Enabled": True, "Recipients": ["horey.com", "user-horey@horey.com"],
                   "Actions": [{"S3Action": {"BucketName": BUCKET, "ObjectKeyPrefix": "inbound/"}},
                               {"BounceAction": {"SmtpReplyCode": "550", "Message": "no", "Sender": "bounce-horey@horey.com"}}]}]})
    result = call(mcp_server, "ses_describe_active_receipt_rule_set")
    rule = result["rules"][0]
    assert rule["recipients"] == ["horey.com", "***@horey.com"]
    assert rule["actions"][0]["s3_action"]["bucket_name"] == BUCKET
    assert "user-horey" not in json.dumps(result) and "bounce-horey" not in json.dumps(result)


# ---- DynamoDB ----

@pytest.mark.unit
def test_dynamodb_describe_table(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("dynamodb", "describe_table", {"Table": {
        "TableName": TABLE, "TableStatus": "ACTIVE", "ItemCount": 1200, "TableSizeBytes": 53000,
        "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
        "BillingModeSummary": {"BillingMode": "PAY_PER_REQUEST"},
        "GlobalSecondaryIndexes": [{"IndexName": "gsi-horey", "IndexStatus": "ACTIVE",
                                    "KeySchema": [{"AttributeName": "sk", "KeyType": "HASH"}]}]}},
            expected_params={"TableName": TABLE})
    aws.add("dynamodb", "describe_time_to_live", {"TimeToLiveDescription": {"TimeToLiveStatus": "ENABLED",
                                                                            "AttributeName": "expires_at"}})
    aws.add("dynamodb", "describe_continuous_backups", {"ContinuousBackupsDescription": {
        "ContinuousBackupsStatus": "ENABLED",
        "PointInTimeRecoveryDescription": {"PointInTimeRecoveryStatus": "DISABLED"}}})
    result = call(mcp_server, "dynamodb_describe_table", {"table_name": TABLE})
    assert result["billing_mode_summary"]["billing_mode"] == "PAY_PER_REQUEST" and result["item_count"] == 1200
    assert result["time_to_live"]["attribute_name"] == "expires_at"
    assert result["continuous_backups"]["point_in_time_recovery_description"]["point_in_time_recovery_status"] == \
        "DISABLED"


@pytest.mark.unit
def test_dynamodb_ttl_backups_limits(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("dynamodb", "describe_time_to_live", {"TimeToLiveDescription": {"TimeToLiveStatus": "DISABLED"}})
    assert call(mcp_server, "dynamodb_describe_time_to_live", {"table_name": TABLE}) == {"time_to_live_status": "DISABLED"}
    aws.add("dynamodb", "describe_continuous_backups", {"ContinuousBackupsDescription": {
        "ContinuousBackupsStatus": "ENABLED"}})
    assert call(mcp_server, "dynamodb_describe_continuous_backups",
                {"table_name": TABLE})["continuous_backups_status"] == "ENABLED"
    aws.add("dynamodb", "describe_limits", {"AccountMaxReadCapacityUnits": 80000, "TableMaxReadCapacityUnits": 40000})
    assert call(mcp_server, "dynamodb_describe_limits")["account_max_read_capacity_units"] == 80000


# ---- S3 ----

@pytest.mark.unit
def test_s3_list_buckets(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("s3", "list_buckets", {"Buckets": [{"Name": BUCKET, "CreationDate": NOW, "BucketRegion": "eu-west-1"},
                                               {"Name": "other"}]})
    result = call(mcp_server, "s3_list_buckets", {"name_contains": "HOREY"})
    assert result["items"] == [{"name": BUCKET, "creation_date": "2026-12-16T10:00:00Z", "region": "eu-west-1"}]


@pytest.mark.unit
def test_s3_get_bucket_config(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    policy = {"Version": "2012-10-17", "Statement": [{"Effect": "Deny", "Principal": "*", "Action": "s3:*",
                                                      "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]}
    aws.add("s3", "get_bucket_location", {"LocationConstraint": "EU"}, expected_params={"Bucket": BUCKET})
    aws.add("s3", "get_bucket_policy", {"Policy": json.dumps(policy)}, expected_params={"Bucket": BUCKET})
    aws.error("s3", "get_bucket_lifecycle_configuration", "NoSuchLifecycleConfiguration", "none", 404)
    aws.add("s3", "get_bucket_acl", {"Grants": [
        {"Grantee": {"Type": "CanonicalUser", "ID": "id-horey", "DisplayName": "user-horey"}, "Permission": "FULL_CONTROL"},
        {"Grantee": {"Type": "Group", "URI": "http://acs.amazonaws.com/groups/global/AllUsers"}, "Permission": "READ"}]})
    aws.add("s3", "get_bucket_tagging", {"TagSet": [{"Key": "env_name", "Value": "development"}]})
    result = call(mcp_server, "s3_get_bucket_config", {"bucket_name": BUCKET,
                                                       "sections": ["location", "policy", "lifecycle_rules",
                                                                    "acl_grants", "tagging"]})
    assert result["location"] == "eu-west-1"
    assert result["policy"]["Statement"][0]["Effect"] == "Deny"
    assert result["lifecycle_rules"] == "not_configured"
    assert result["acl_grants"] == [{"grantee_type": "CanonicalUser", "grantee_uri": None, "permission": "FULL_CONTROL"},
                                    {"grantee_type": "Group",
                                     "grantee_uri": "http://acs.amazonaws.com/groups/global/AllUsers",
                                     "permission": "READ"}]
    assert result["tagging"] == {"env_name": "development"}
    assert "id-horey" not in json.dumps(result)
    assert ("s3", "eu-west-1") in aws.regions


@pytest.mark.unit
def test_s3_get_bucket_config_location_only_and_unknown_section(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("s3", "get_bucket_location", {})
    assert call(mcp_server, "s3_get_bucket_config", {"bucket_name": BUCKET, "sections": ["location"]}) == {
        "bucket_name": BUCKET, "location": "us-east-1"}
    assert "Unknown sections ['objects']" in call_error(mcp_server, "s3_get_bucket_config",
                                                        {"bucket_name": BUCKET, "sections": ["objects"]})


@pytest.mark.unit
def test_s3_get_bucket_config_section_access_denied_raises(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("s3", "get_bucket_location", {"LocationConstraint": "us-west-2"})
    aws.error("s3", "get_bucket_policy", "AccessDenied", "denied", 403)
    assert "AccessDenied (access_denied)" in call_error(mcp_server, "s3_get_bucket_config",
                                                        {"bucket_name": BUCKET, "sections": ["policy"]})


# ---- Route 53 extras ----

@pytest.mark.unit
def test_route53_get_health_check_status(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "get_health_check_status", {"HealthCheckObservations": [
        {"Region": "us-east-1", "IPAddress": "15.177.0.1",
         "StatusReport": {"Status": "Success: HTTP Status Code 200", "CheckedTime": NOW}},
        {"Region": "eu-west-1", "IPAddress": "15.177.0.2",
         "StatusReport": {"Status": "Failure: Connection timed out", "CheckedTime": NOW}}]},
            expected_params={"HealthCheckId": "hc-horey"})
    result = call(mcp_server, "route53_get_health_check_status", {"health_check_id": "hc-horey"})
    assert result["healthy_count"] == 1 and result["items"][1]["status"] == "Failure: Connection timed out"


@pytest.mark.unit
def test_route53_test_dns_answer(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "test_dns_answer", {"Nameserver": "ns-1.horey.com", "RecordName": "mcp.horey.com",
                                           "RecordType": "A", "RecordData": ["10.0.1.10"], "ResponseCode": "NOERROR",
                                           "Protocol": "UDP"},
            expected_params={"HostedZoneId": "Z0HOREY", "RecordName": "mcp.horey.com", "RecordType": "A"})
    result = call(mcp_server, "route53_test_dns_answer", {"hosted_zone_id": "/hostedzone/Z0HOREY",
                                                          "record_name": "mcp.horey.com", "record_type": "a"})
    assert result["record_data"] == ["10.0.1.10"] and result["response_code"] == "NOERROR"


@pytest.mark.unit
def test_route53_list_query_logging_configs(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53", "list_query_logging_configs", {"QueryLoggingConfigs": [
        {"Id": "qlc-horey", "HostedZoneId": "Z0HOREY", "CloudWatchLogsLogGroupArn": arn("logs", "log-group:/dns")}]},
            expected_params={"HostedZoneId": "Z0HOREY"})
    item = call(mcp_server, "route53_list_query_logging_configs", {"hosted_zone_id": "Z0HOREY"})["items"][0]
    assert item["cloud_watch_logs_log_group_arn"] == arn("logs", "log-group:/dns")


@pytest.mark.unit
def test_route53resolver_rules_with_associations(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53resolver", "list_resolver_rules", {"ResolverRules": [
        {"Id": "rslvr-rr-1", "DomainName": "corp.horey.com.", "RuleType": "FORWARD",
         "TargetIps": [{"Ip": "10.1.0.2", "Port": 53}]},
        {"Id": "rslvr-rr-2", "DomainName": "other.com."}]})
    aws.add("route53resolver", "list_resolver_rule_associations", {"ResolverRuleAssociations": [
        {"ResolverRuleId": "rslvr-rr-1", "VPCId": "vpc-horey", "Status": "COMPLETE"},
        {"ResolverRuleId": "rslvr-rr-2", "VPCId": "vpc-other"}]})
    result = call(mcp_server, "route53resolver_list_rules", {"domain_contains": "horey", "limit": 1})
    assert result["count"] == 1 and result["truncated"] is False
    assert result["items"][0]["associations"] == [{"resolver_rule_id": "rslvr-rr-1", "vpc_id": "vpc-horey",
                                                   "status": "COMPLETE"}]


@pytest.mark.unit
def test_route53resolver_list_endpoints(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("route53resolver", "list_resolver_endpoints", {"ResolverEndpoints": [
        {"Id": "rslvr-in-1", "Direction": "INBOUND", "Status": "OPERATIONAL"}]})
    aws.add("route53resolver", "list_resolver_endpoint_ip_addresses", {"IpAddresses": [
        {"Ip": "10.0.1.53", "SubnetId": "subnet-horey", "Status": "ATTACHED"}]},
            expected_params={"ResolverEndpointId": "rslvr-in-1"})
    item = call(mcp_server, "route53resolver_list_endpoints")["items"][0]
    assert item["ip_addresses"][0]["ip"] == "10.0.1.53"


# ---- CloudWatch / SSM ----

@pytest.mark.unit
def test_cloudwatch_list_metrics(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudwatch", "list_metrics", {"Metrics": [{"Namespace": "AWS/ECS", "MetricName": "CPUUtilization",
                                                        "Dimensions": [{"Name": "ClusterName", "Value": CLUSTER}]}]},
            expected_params={"Namespace": "AWS/ECS", "Dimensions": [{"Name": "ClusterName", "Value": CLUSTER},
                                                                    {"Name": "ServiceName"}]})
    result = call(mcp_server, "cloudwatch_list_metrics", {"namespace": "AWS/ECS",
                                                          "dimensions": {"ClusterName": CLUSTER, "ServiceName": ""}})
    assert result["items"][0]["dimensions"] == {"ClusterName": CLUSTER}


@pytest.mark.unit
def test_cloudwatch_get_metric_data(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    start = datetime.datetime(2026, 12, 16, 8, tzinfo=datetime.timezone.utc)
    end = datetime.datetime(2026, 12, 16, 9, tzinfo=datetime.timezone.utc)
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": [{
        "Id": "m1", "Label": "CPUUtilization", "StatusCode": "Complete",
        "Timestamps": [start, end], "Values": [12.5, 80.0]}], "NextToken": "more-horey"},
            expected_params={"MetricDataQueries": [{"Id": "m1", "ReturnData": True, "MetricStat": {
                "Metric": {"Namespace": "AWS/ECS", "MetricName": "CPUUtilization",
                           "Dimensions": [{"Name": "ClusterName", "Value": CLUSTER}]},
                "Period": 60, "Stat": "Maximum"}}], "StartTime": start, "EndTime": end,
                "ScanBy": "TimestampAscending", "MaxDatapoints": 1440})
    result = call(mcp_server, "cloudwatch_get_metric_data", {
        "namespace": "AWS/ECS", "metric_name": "CPUUtilization", "dimensions": {"ClusterName": CLUSTER},
        "stat": "Maximum", "period": 60, "start_time": "2026-12-16T08:00:00Z", "end_time": "2026-12-16T09:00:00Z"})
    assert result["datapoints"] == [{"timestamp": "2026-12-16T08:00:00Z", "value": 12.5},
                                    {"timestamp": "2026-12-16T09:00:00Z", "value": 80.0}]
    assert result["truncated"] is True and result["status_code"] == "Complete"


@pytest.mark.unit
def test_ssm_list_parameter_metadata_never_values(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("ssm", "describe_parameters", {"Parameters": [{"Name": "/app-horey/db_password", "Type": "SecureString",
                                                           "Version": 3, "LastModifiedDate": NOW,
                                                           "LastModifiedUser": "user-horey"}]},
            expected_params={"ParameterFilters": [{"Key": "Name", "Option": "BeginsWith", "Values": ["/app-horey/"]}]})
    item = call(mcp_server, "ssm_list_parameter_metadata", {"name_prefix": "/app-horey/"})["items"][0]
    assert item["type"] == "SecureString" and item["version"] == 3 and "value" not in item
