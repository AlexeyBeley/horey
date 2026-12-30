"""
Inspection tools, P4 additions for the snapshot feature: opensearch_describe_domain_config summaries (the access policy
as statement count, principals, IP allow-list and hashes), opensearch_list_domain_packages and
opensearch_get_domain_metrics (CloudWatch AWS/ES presets over fixed windows, summary statistics). AWS stubbed with
botocore Stubber; the not-found, access-denied and paging cases of the new tools are in test_inspection_p4.py.
"""

import datetime
import json
from typing import Any

import pytest
from inspection_stubs import NOW, StubbedAWS, call, call_error, fixture_aws, fixture_mcp_server  # pylint: disable= unused-import
from test_inspection_p4 import ACCOUNT_ID, DOMAIN, DOMAIN_ARN, OTHER_REGION, domain_status, iso, package
from mcp.server.mcpserver import MCPServer

from horey.infrastructure_api import opensearch_inspection_summaries as summaries
from horey.infrastructure_api.opensearch_inspection_api import OpenSearchInspectionAPI

# pylint: disable= missing-function-docstring


def ip_policy(addresses: list[str]) -> dict[str, Any]:
    """
    An access policy: an IP allow-list for everyone, a role without IP condition, a denied address. Documentation
    address ranges only (RFC 5737).
    """

    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "es:ESHttp*", "Resource": f"{DOMAIN_ARN}/*",
         "Condition": {"IpAddress": {"aws:SourceIp": addresses}}},
        {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT_ID}:role/role-horey"}, "Action": "es:ESHttp*",
         "Resource": f"{DOMAIN_ARN}/*"},
        {"Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "es:ESHttpDelete", "Resource": f"{DOMAIN_ARN}/*",
         "Condition": {"IpAddress": {"aws:SourceIp": "203.0.113.9"}}}]}


@pytest.mark.unit
def test_describe_domain_config_summarizes_the_access_policy_by_default(aws: StubbedAWS,
                                                                        mcp_server: MCPServer) -> None:
    addresses = [f"198.51.100.{index}" for index in range(200, 0, -1)] + ["192.0.2.0/24"]
    text = json.dumps(ip_policy(addresses), indent=2)
    pending = json.dumps(ip_policy(addresses + ["192.0.2.128/25"]))
    status = {"CreationDate": NOW, "UpdateDate": NOW, "UpdateVersion": 3, "State": "Processing", "PendingDeletion": False}
    config = {"AccessPolicies": {"Options": text, "Status": status},
              "ModifyingProperties": [{"Name": "AccessPolicies", "ActiveValue": text, "PendingValue": pending,
                                       "ValueType": "STRINGIFIED_JSON"},
                                      {"Name": "ClusterConfig.InstanceCount", "ActiveValue": "3", "PendingValue": "4",
                                       "ValueType": "PLAIN_TEXT"}]}
    aws.add("opensearch", "describe_domain_config", {"DomainConfig": config}, expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_describe_domain_config", {"domain_name": DOMAIN})
    summary = result["domain_config"]["access_policies"]["options"]
    assert summary["statement_count"] == 3 and summary["ip_allow_list_count"] == 201
    assert summary["ip_allow_list"][:3] == ["192.0.2.0/24", "198.51.100.1", "198.51.100.10"]
    assert len(summary["ip_allow_list"]) == OpenSearchInspectionAPI.SUMMARY_MAX_IPS and summary["ip_allow_list_truncated"]
    full = summaries.access_policy_summary(json.dumps(ip_policy(addresses)))
    assert "203.0.113.9" not in full["IpAllowList"] and len(full["IpAllowList"]) == 201, "a Deny statement's address is not allowed"
    assert summary["principals"] == ["AWS:*", f"AWS:arn:aws:iam::{ACCOUNT_ID}:role/role-horey"]
    assert (summary["sha256"], summary["ip_allow_list_sha256"]) == (full["Sha256"], full["IpAllowListSha256"]), \
        "the hashes do not depend on the formatting nor on the listed addresses"
    active, other = result["domain_config"]["modifying_properties"]
    assert active["active_value"]["sha256"] == summary["sha256"] and active["pending_value"]["ip_allow_list_count"] == 202
    assert other["pending_value"] == "4"
    assert result["recently_updated"][0]["option"] == "access_policies"
    aws.add("opensearch", "describe_domain_config", {"DomainConfig": config}, expected_params={"DomainName": DOMAIN})
    raw = call(mcp_server, "opensearch_describe_domain_config", {"domain_name": DOMAIN, "summary": False})
    assert raw["domain_config"]["access_policies"]["options"] == text
    assert len(json.dumps(result)) * 2 < len(json.dumps(raw))


@pytest.mark.unit
def test_access_policy_summary_edge_cases() -> None:
    assert summaries.access_policy_summary("") == {
        "StatementCount": 0, "Principals": [], "IpAllowList": [], "IpAllowListCount": 0, "IpAllowListTruncated": False,
        "IpAllowListSha256": None, "Sha256": None}
    broken = summaries.access_policy_summary("{not json")
    assert broken["Error"] == "the access policy is not JSON" and len(broken["Sha256"]) == 64
    single = summaries.access_policy_summary(json.dumps({"Statement": {
        "Effect": "Allow", "Principal": "*", "Condition": {"IpAddressIfExists": {"AWS:SourceIp": "192.0.2.1"}}}}))
    assert (single["StatementCount"], single["Principals"], single["IpAllowList"]) == (1, ["*"], ["192.0.2.1"])


@pytest.mark.unit
def test_list_domain_packages(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    failed = {**package(2), "DomainPackageStatus": "ASSOCIATION_FAILED", "PackageType": "ZIP-PLUGIN",
              "ErrorDetails": {"ErrorType": "error-type-horey", "ErrorMessage": "message-horey"}}
    aws.add("opensearch", "list_packages_for_domain", {"DomainPackageDetailsList": [package(1), failed]},
            expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_list_domain_packages", {"domain_name": DOMAIN, "region": OTHER_REGION})
    assert [item["package_name"] for item in result["items"]] == ["package-horey-1", "package-horey-2"]
    assert result["items"][1]["domain_package_status"] == "ASSOCIATION_FAILED"
    assert result["items"][1]["error_details"]["error_message"] == "message-horey"
    assert [region for service, region in aws.regions if service == "opensearch"] == [OTHER_REGION]


def metric_queries(specs: list[tuple[str, str]], period: int = 300) -> list[dict[str, Any]]:
    return [{"Id": f"m{index}", "ReturnData": True, "MetricStat": {
        "Metric": {"Namespace": "AWS/ES", "MetricName": metric_name,
                   "Dimensions": [{"Name": "DomainName", "Value": DOMAIN}, {"Name": "ClientId", "Value": ACCOUNT_ID}]},
        "Period": period, "Stat": stat}} for index, (metric_name, stat) in enumerate(specs)]


@pytest.mark.unit
def test_get_domain_metrics_fixed_window_and_summaries(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    end = NOW + datetime.timedelta(minutes=5)
    start = end - datetime.timedelta(hours=1)
    health = list(summaries.METRIC_PRESETS["health"])
    nodes = next(index for index, (metric_name, _) in enumerate(health) if metric_name == "Nodes")
    aws.add("opensearch", "describe_domain", {"DomainStatus": domain_status()}, expected_params={"DomainName": DOMAIN})
    request = {"MetricDataQueries": metric_queries(health), "StartTime": start, "EndTime": end,
               "ScanBy": "TimestampAscending"}
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": [
        {"Id": "m0", "Label": "ClusterStatus.green", "StatusCode": "Complete",
         "Timestamps": [start, start + datetime.timedelta(minutes=5)], "Values": [1.0, 0.0]},
        {"Id": f"m{nodes}", "Label": "Nodes", "StatusCode": "PartialData",
         "Timestamps": [start, start + datetime.timedelta(minutes=5)], "Values": [3.0, 2.0]}],
        "NextToken": "token-horey"}, expected_params=request)
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": [
        {"Id": f"m{nodes}", "Label": "Nodes", "StatusCode": "Complete",
         "Timestamps": [start + datetime.timedelta(minutes=10)], "Values": [3.0]}]},
            expected_params={**request, "NextToken": "token-horey"})
    result = call(mcp_server, "opensearch_get_domain_metrics", {
        "domain_name": DOMAIN, "window": "1h", "end_time": iso(end + datetime.timedelta(minutes=4, seconds=13)),
        "region": OTHER_REGION})
    assert result["client_id"] == ACCOUNT_ID and result["namespace"] == "AWS/ES"
    assert result["window"] == {"start_time": iso(start), "end_time": iso(end), "period_seconds": 300}, \
        "aligned down to the period"
    rows = {row["metric_name"]: row for row in result["metrics"]}
    assert [row["metric_name"] for row in result["metrics"]] == [metric_name for metric_name, _ in health]
    assert rows["Nodes"] == {"preset": "health", "metric_name": "Nodes", "stat": "Minimum", "status_code": "Complete",
                             "datapoints": 3, "minimum": 2.0, "maximum": 3.0, "average": 8.0 / 3, "last": 3.0,
                             "first_timestamp": iso(start), "last_timestamp": iso(start + datetime.timedelta(minutes=10))}
    assert rows["ClusterStatus.green"]["last"] == 0.0 and rows["ClusterStatus.green"]["minimum"] == 0.0
    assert result["no_data"] == [metric_name for metric_name, _ in health if metric_name not in ("ClusterStatus.green", "Nodes")]
    assert result["truncated"] is False
    assert {region for service, region in aws.regions if service in ("opensearch", "cloudwatch")} == {OTHER_REGION}


@pytest.mark.unit
def test_get_domain_metrics_presets_extra_metrics_and_datapoints(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    end = NOW
    specs = [*summaries.METRIC_PRESETS["alerting"], ("SearchLatency", "p99")]
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": [
        {"Id": "m0", "Label": "AlertingDegraded", "StatusCode": "Complete", "Timestamps": [end - datetime.timedelta(minutes=1)],
         "Values": [0.0]}]},
            expected_params={"MetricDataQueries": metric_queries(specs, 60), "StartTime": end - datetime.timedelta(hours=24),
                             "EndTime": end, "ScanBy": "TimestampAscending"})
    result = call(mcp_server, "opensearch_get_domain_metrics", {
        "domain_name": DOMAIN, "presets": ["Alerting"], "metrics": ["AlertingDegraded:maximum", "SearchLatency:P99"],
        "window": "24h", "end_time": iso(end), "period": 60, "include_datapoints": True, "client_id": ACCOUNT_ID})
    assert [(row["preset"], row["metric_name"], row["stat"]) for row in result["metrics"]][-1] == ("custom", "SearchLatency", "p99")
    assert len(result["metrics"]) == len(specs), "AlertingDegraded:Maximum is already in the preset"
    assert result["metrics"][0]["timestamps"] == [iso(end - datetime.timedelta(minutes=1))] and result["metrics"][0]["values"] == [0.0]


@pytest.mark.unit
@pytest.mark.parametrize("arguments, message", [
    ({"presets": ["bogus-horey"]}, "preset must be one of health, resources, traffic, alerting"),
    ({"metrics": ["CPUUtilization:median"]}, "statistic (or a percentile: p99) must be one of"),
    ({"period": 90}, "period must be a positive multiple of 60 seconds"),
    ({"window": "1m"}, "The window must hold at least one period"),
    ({"presets": []}, "Between 1 and 100 metrics expected"),
])
def test_get_domain_metrics_invalid_arguments(mcp_server: MCPServer, arguments: dict[str, Any], message: str) -> None:
    assert message in call_error(mcp_server, "opensearch_get_domain_metrics",
                                 {"domain_name": DOMAIN, "client_id": ACCOUNT_ID, **arguments})


@pytest.mark.unit
def test_fixed_windows_cover_whole_periods_of_equal_length() -> None:
    assert summaries.align_window(NOW - datetime.timedelta(minutes=59, seconds=30), NOW + datetime.timedelta(seconds=30),
                                  300) == (NOW - datetime.timedelta(hours=1), NOW)
    assert summaries.align_window(NOW - datetime.timedelta(minutes=59), NOW + datetime.timedelta(minutes=2),
                                  300) == (NOW - datetime.timedelta(hours=1), NOW), "61 minutes hold 12 periods"
    start, end = summaries.align_window(NOW + datetime.timedelta(days=1, minutes=3, seconds=7),
                                        NOW + datetime.timedelta(days=1, hours=1, minutes=3, seconds=7), 300)
    assert end - start == datetime.timedelta(hours=1) and (end.minute, end.second) == (0, 0)
    assert summaries.metric_specs(["traffic"], ["SearchLatency:p99.9", "Nodes"])[-2:] == [
        ("custom", "SearchLatency", "p99.9"), ("custom", "Nodes", "Average")]
