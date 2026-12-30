"""
Helpers of the OpenSearch AWS snapshot provider tests: the provider on stubbed AWS (botocore Stubber, see
inspection_stubs), domain answers with placeholders, and a capture into horey.snapshot_contract's FakeCaptureContext.
"""

import datetime
import json
from types import SimpleNamespace
from typing import Any

from inspection_stubs import StubbedAWS

from horey.aws_api.aws_api import AWSAPI
from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.opensearch_aws_snapshot.provider import OpenSearchAWSSnapshotOptions, OpenSearchAWSSnapshotProvider
from horey.infrastructure_api.opensearch_inspection_summaries import metric_specs
from horey.snapshot_contract.model import PreflightResult
from horey.snapshot_contract.testing import FakeCaptureContext, FakeClock

DOMAIN = "domain-horey"
REGION = "eu-west-1"
ACCOUNT_ID = "123456789012"
DOMAIN_ARN = f"arn:aws:es:{REGION}:{ACCOUNT_ID}:domain/{DOMAIN}"
CONFIGURATION = "infrastructure_api_configuration_horey.json"
ENDPOINT = f"search-{DOMAIN}.{REGION}.es.amazonaws.com"
# FakeCaptureContext's default anchor.
ANCHOR_MS = 1797732300000
ANCHOR = datetime.datetime.fromtimestamp(ANCHOR_MS / 1000, datetime.timezone.utc)


def make_provider() -> OpenSearchAWSSnapshotProvider:
    """
    The provider of the domain, its environment in another region than the domain.
    """

    return OpenSearchAWSSnapshotProvider(SimpleNamespace(aws_api=AWSAPI(), region=Region.get_region("us-east-1")), DOMAIN, REGION,
                                         CONFIGURATION)


def policy(addresses: list[str], role: str = "role-horey") -> str:
    """
    An access policy text: an IP allow-list (documentation ranges, RFC 5737) and a role.
    """

    return json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "es:ESHttp*", "Resource": f"{DOMAIN_ARN}/*",
         "Condition": {"IpAddress": {"aws:SourceIp": addresses}}},
        {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT_ID}:role/{role}"}, "Action": "es:ESHttp*", "Resource": f"{DOMAIN_ARN}/*"}]})


ADDRESSES = ["192.0.2.0/24", "198.51.100.7"]


def domain_status(**values: Any) -> dict[str, Any]:
    """
    A DescribeDomain DomainStatus.
    """

    status = {"DomainId": f"{ACCOUNT_ID}/{DOMAIN}", "DomainName": DOMAIN, "ARN": DOMAIN_ARN, "Created": True, "Deleted": False,
              "Processing": False, "UpgradeProcessing": False, "EngineVersion": "OpenSearch_3.7", "Endpoint": ENDPOINT,
              "DomainProcessingStatus": "Active", "ClusterConfig": {"InstanceType": "r6g.large.search", "InstanceCount": 3},
              "AccessPolicies": policy(ADDRESSES), "AdvancedOptions": {"rest.action.multi.allow_explicit_index": "true"},
              "ServiceSoftwareOptions": {"CurrentVersion": "OpenSearch_3_7_R20261101", "NewVersion": "", "UpdateAvailable": False,
                                         "UpdateStatus": "COMPLETED", "OptionalDeployment": True}}
    status.update(values)
    return status


def option(options: Any, days: int = 30) -> dict[str, Any]:
    """
    A DescribeDomainConfig option with its status.
    """

    when = ANCHOR - datetime.timedelta(days=days)
    return {"Options": options, "Status": {"CreationDate": when, "UpdateDate": when, "UpdateVersion": 3, "State": "Active", "PendingDeletion": False}}


def domain_config(**options: Any) -> dict[str, Any]:
    """
    A DescribeDomainConfig DomainConfig; keyword arguments replace an option's Options.
    """

    config = {"EngineVersion": option("OpenSearch_3.7"), "ClusterConfig": option({"InstanceType": "r6g.large.search", "InstanceCount": 3}),
              "AccessPolicies": option(policy(ADDRESSES)), "AdvancedOptions": option({"rest.action.multi.allow_explicit_index": "true"}),
              "EBSOptions": option({"EBSEnabled": True, "VolumeType": "gp3", "VolumeSize": 100})}
    config.update({name: option(value) for name, value in options.items()})
    return config


def nodes(count: int = 3, instance_type: str = "r6g.large.search") -> list[dict[str, Any]]:
    """
    DescribeDomainNodes nodes.
    """

    return [{"NodeId": f"node-id-horey-{index}", "NodeType": "Data", "AvailabilityZone": f"{REGION}{'abc'[index % 3]}",
             "InstanceType": instance_type, "NodeStatus": "Active", "StorageType": "ebs", "StorageVolumeType": "gp3", "StorageSize": "100"}
            for index in range(count)]


def add_domain_reads(aws: StubbedAWS, **answers: Any) -> None:  # pylint: disable= too-many-locals
    """
    The domain phase's AWS calls in order; keyword arguments replace an answer (status, config, health, nodes, upgrades,
    upgrade_status, progress, actions, compatible, packages, dry_run - an AWS error code for an error).
    """

    request = {"DomainName": DOMAIN}
    aws.add("opensearch", "describe_domain", {"DomainStatus": answers.get("status") or domain_status()}, request)
    aws.add("opensearch", "describe_domain_config", {"DomainConfig": answers.get("config") or domain_config()}, request)
    aws.add("opensearch", "describe_domain_health", answers.get("health") or {"ClusterHealth": "Green", "DomainState": "Active",
                                                                              "TotalShards": "10", "TotalUnAssignedShards": "0"}, request)
    aws.add("opensearch", "describe_domain_nodes", {"DomainNodesStatusList": answers.get("nodes") or nodes()}, request)
    aws.add("opensearch", "get_upgrade_history", {"UpgradeHistories": answers.get("upgrades") or []}, request)
    aws.add("opensearch", "get_upgrade_status", answers.get("upgrade_status") or {}, request)
    aws.add("opensearch", "describe_domain_change_progress", {"ChangeProgressStatus": answers.get("progress") or {
        "ChangeId": "change-id-horey-00000000000000000001", "Status": "COMPLETED", "StartTime": ANCHOR - datetime.timedelta(days=9),
        "LastUpdatedTime": ANCHOR - datetime.timedelta(days=9) + datetime.timedelta(hours=1)}}, request)
    aws.add("opensearch", "list_scheduled_actions", {"ScheduledActions": answers.get("actions") or []}, request)
    aws.add("opensearch", "get_compatible_versions", {"CompatibleVersions": answers.get("compatible") or [
        {"SourceVersion": "OpenSearch_3.7", "TargetVersions": ["OpenSearch_3.9"]}]}, request)
    aws.add("opensearch", "list_packages_for_domain", {"DomainPackageDetailsList": answers.get("packages") or []}, request)
    dry_run = answers.get("dry_run", "ResourceNotFoundException")
    if isinstance(dry_run, str):
        aws.error("opensearch", "describe_dry_run_progress", dry_run, "No dry run found for domain-horey", 409)
    else:
        aws.add("opensearch", "describe_dry_run_progress", dry_run, request)


def metric_results(options: OpenSearchAWSSnapshotOptions, minutes: int, values: dict[str, list[float]]) -> list[dict[str, Any]]:
    """
    GetMetricData MetricDataResults of a window: the given values per metric name, one per period from the window start.
    """

    start = ANCHOR - datetime.timedelta(minutes=minutes)
    period = datetime.timedelta(seconds=options.metrics_period_seconds)
    return [{"Id": f"m{index}", "Label": metric_name, "StatusCode": "Complete",
             "Timestamps": [start + period * position for position in range(len(values[metric_name]))], "Values": values[metric_name]}
            for index, (_, metric_name, _) in enumerate(metric_specs(options.metrics_presets, options.metrics_extra)) if metric_name in values]


HEALTHY_METRICS = {"ClusterStatus.green": [1.0, 1.0], "ClusterStatus.yellow": [0.0, 0.0], "ClusterStatus.red": [0.0, 0.0], "Nodes": [3.0, 3.0],
                   "Shards.unassigned": [0.0, 0.0], "ClusterIndexWritesBlocked": [0.0, 0.0], "AutomatedSnapshotFailure": [0.0, 0.0],
                   "CPUUtilization": [20.0, 25.0], "JVMMemoryPressure": [50.0, 60.0], "OldGenJVMMemoryPressure": [20.0, 30.0],
                   "SysMemoryUtilization": [70.0, 71.0], "FreeStorageSpace": [80000.0, 79000.0], "SearchRate": [100.0, 120.0],
                   "IndexingRate": [500.0, 520.0], "SearchLatency": [20.0, 22.0], "IndexingLatency": [1.0, 1.2],
                   "ThreadpoolSearchRejected": [0.0, 0.0], "ThreadpoolWriteRejected": [0.0, 0.0], "4xx": [1.0, 2.0], "5xx": [0.0, 0.0],
                   "AlertingDegraded": [0.0, 0.0], "AlertingNodesNotOnSchedule": [0.0, 0.0], "AlertingScheduledJobEnabled": [1.0, 1.0]}


def add_metrics(aws: StubbedAWS, options: OpenSearchAWSSnapshotOptions, windows: dict[int, dict[str, list[float]]] | None = None) -> None:
    """
    The cloudwatch phase's GetMetricData calls, one per window (default: HEALTHY_METRICS in every window).
    """

    for minutes in options.metrics_windows_minutes:
        values = (windows or {}).get(minutes, HEALTHY_METRICS)
        aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": metric_results(options, minutes, values)})


def preflight_record(provider: OpenSearchAWSSnapshotProvider) -> dict[str, Any]:
    """
    What a passed preflight leaves for manifest_fields.
    """

    domain = {"domain_name": DOMAIN, "region": REGION, "arn": DOMAIN_ARN, "account_id": ACCOUNT_ID, "engine_version": "OpenSearch_3.7",
              "service_software_version": "OpenSearch_3_7_R20261101", "endpoint": ENDPOINT}
    report = SimpleNamespace(results={"aws.identity": PreflightResult.passed({"identity": "r***-horey"}), "aws.domain": PreflightResult.passed(domain)})
    return provider.preflight_record(report)


def capture(aws: StubbedAWS, provider: OpenSearchAWSSnapshotProvider, options: OpenSearchAWSSnapshotOptions | None = None,
            snapshot_id: str = "20261220T030700Z-horey-000001", metrics: dict[int, dict[str, list[float]]] | None = None,
            **answers: Any) -> FakeCaptureContext:
    """
    A whole capture on stubbed AWS: the manifest as the engine starts it, both phases, the progress and the finish.
    """

    options = options or provider.make_options()
    manifest = {"snapshot_id": snapshot_id, "anchor_ms": ANCHOR_MS, "progress": {}, "plan": {}, "status": "complete",
                "options": options.to_dict(), **provider.manifest_fields(options, None, preflight_record(provider))}
    ctx = FakeCaptureContext(options, manifest, provider.configure_client(30, None, FakeClock()), provider)
    add_domain_reads(aws, **answers)
    add_metrics(aws, options, metrics)
    provider.capture_progress(ctx)
    for phase in provider.capture_phases(ctx):
        assert phase.run(ctx), phase.name
    provider.finish_capture(ctx)
    return ctx
