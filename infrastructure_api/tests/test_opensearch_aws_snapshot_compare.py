"""
The OpenSearch AWS snapshot provider's comparison and health checks without the engine: both sides captured on stubbed
AWS (botocore Stubber), compared with horey.snapshot_contract's FakeCompareContext - identical snapshots, an engine
upgrade (expected or not), configuration, access policy, packages and node changes, metric regressions (status
metrics, cold caches, thresholds, windows that do not match) - and health checks of one snapshot. Offline.
"""

import datetime
import json
from typing import Any

import pytest
from inspection_stubs import StubbedAWS, fixture_aws  # pylint: disable= unused-import
from opensearch_aws_snapshot_support import (ACCOUNT_ID, ADDRESSES, ANCHOR, DOMAIN, HEALTHY_METRICS, capture, domain_config, domain_status,
                                             make_provider, nodes, policy)

from horey.infrastructure_api.opensearch_aws_snapshot.descriptor import OPENSEARCH_AWS_DESCRIPTOR
from horey.infrastructure_api.opensearch_aws_snapshot.provider import OpenSearchAWSSnapshotOptions
from horey.snapshot_contract.findings import Finding
from horey.snapshot_contract.testing import FakeCompareContext, FakeHealthContext, FakeSnapshotView

# pylint: disable= missing-function-docstring

UPGRADE = OpenSearchAWSSnapshotOptions(target_version="3.9", kind="engine_upgrade")
UPGRADED_SOFTWARE = {"CurrentVersion": "OpenSearch_3_9_R20261201", "NewVersion": "", "UpdateAvailable": False, "UpdateStatus": "COMPLETED",
                     "OptionalDeployment": True}


def view(aws: StubbedAWS, snapshot_id: str, options: OpenSearchAWSSnapshotOptions | None = None, **answers: Any) -> FakeSnapshotView:
    ctx = capture(aws, make_provider(), options, snapshot_id=snapshot_id, **answers)
    return FakeSnapshotView(snapshot_id, ctx.manifest, ctx.files)


def compare(aws: StubbedAWS, before: dict[str, Any] | None = None, after: dict[str, Any] | None = None, **compare_options: Any) -> FakeCompareContext:
    before_view = view(aws, "20261220T030700Z-horey-000001", **(before or {}))
    after_view = view(aws, "20261221T030700Z-horey-000002", **(after or {}))
    after_view.manifest["baseline_snapshot_id"] = before_view.id
    ctx = FakeCompareContext(OPENSEARCH_AWS_DESCRIPTOR, before_view, after_view, OPENSEARCH_AWS_DESCRIPTOR.make_compare_options(**compare_options))
    ctx.run_areas()
    return ctx


def by_key(findings: list[Finding]) -> dict[str, Finding]:
    return {f"{finding.category}:{finding.location.get('key')}": finding for finding in findings}


@pytest.mark.unit
def test_identical_snapshots_compare_clean(aws: StubbedAWS) -> None:
    ctx = compare(aws)
    assert not ctx.findings and not ctx.warnings


@pytest.mark.unit
def test_engine_upgrade_to_the_target_is_expected(aws: StubbedAWS) -> None:
    upgraded = {"status": domain_status(EngineVersion="OpenSearch_3.9", ServiceSoftwareOptions=UPGRADED_SOFTWARE),
                "config": domain_config(EngineVersion="OpenSearch_3.9")}
    findings = by_key(compare(aws, after={"options": UPGRADE, **upgraded}).findings)
    assert set(findings) == {"domain_engine_version_changed:EngineVersion", "domain_config_changed:ServiceSoftwareOptions.CurrentVersion"}
    version = findings["domain_engine_version_changed:EngineVersion"]
    assert (version.severity, version.classification, version.before, version.after) == ("info", "expected_upgrade_change", "OpenSearch_3.7",
                                                                                          "OpenSearch_3.9")
    assert version.title == f"Domain {DOMAIN}: engine version OpenSearch_3.7 -> OpenSearch_3.9"
    assert version.next_steps[0] == f"infrastructure_api_opensearch_get_upgrade_history(domain_name='{DOMAIN}', region='eu-west-1')"
    software = findings["domain_config_changed:ServiceSoftwareOptions.CurrentVersion"]
    assert (software.severity, software.classification) == ("info", "expected_upgrade_change")


@pytest.mark.unit
@pytest.mark.parametrize("options, conditions", [
    (OpenSearchAWSSnapshotOptions(kind="configuration_change"), "unexpected kind"),
    (OpenSearchAWSSnapshotOptions(target_version="OpenSearch_3.11", kind="engine_upgrade"), "another version than the target"),
])
def test_engine_version_change_not_expected(aws: StubbedAWS, options: OpenSearchAWSSnapshotOptions, conditions: str) -> None:
    findings = by_key(compare(aws, after={"options": options, "status": domain_status(EngineVersion="OpenSearch_3.9")}).findings)
    version = findings["domain_engine_version_changed:EngineVersion"]
    assert (version.severity, version.classification) == ("major", "unknown"), conditions


@pytest.mark.unit
def test_configuration_changes_per_key(aws: StubbedAWS) -> None:
    after_config = domain_config(ClusterConfig={"InstanceType": "r6g.xlarge.search", "InstanceCount": 3},
                                 AdvancedOptions={"rest.action.multi.allow_explicit_index": "true", "indices.query.bool.max_clause_count": "2048"})
    findings = by_key(compare(aws, after={"config": after_config}).findings)
    assert set(findings) == {"domain_config_changed:ClusterConfig.InstanceType", "domain_config_changed:AdvancedOptions.indices.query.bool.max_clause_count"}
    instance = findings["domain_config_changed:ClusterConfig.InstanceType"]
    assert (instance.severity, instance.classification, instance.before, instance.after) == ("major", "unknown", "r6g.large.search", "r6g.xlarge.search")
    assert instance.evidence[1]["path"] == "domain/config.json" and instance.evidence[1]["pointer"] == "/ClusterConfig/InstanceType"
    assert findings["domain_config_changed:AdvancedOptions.indices.query.bool.max_clause_count"].message.endswith("added")


@pytest.mark.unit
def test_access_policy_changes(aws: StubbedAWS) -> None:
    changed = policy(["192.0.2.0/24", "203.0.113.9"], role="role-other-horey")
    findings = by_key(compare(aws, after={"config": domain_config(AccessPolicies=changed)}).findings)
    access = findings["access_policy_changed:AccessPolicies"]
    assert (access.severity, access.classification) == ("critical", "unknown")
    assert access.message == "addresses +1 -1, principals +1 -1"
    assert access.details["addresses_removed"] == ["198.51.100.7"] and access.details["addresses_added"] == ["203.0.113.9"]
    assert access.details["principals_removed"] == [f"AWS:arn:aws:iam::{ACCOUNT_ID}:role/role-horey"]
    pretty = json.dumps(json.loads(policy(ADDRESSES)), indent=4)
    assert not compare(aws, after={"config": domain_config(AccessPolicies=pretty)}).findings, "the formatting is not a change"


@pytest.mark.unit
def test_packages_and_nodes(aws: StubbedAWS) -> None:
    package = {"PackageID": "F00000000001", "PackageName": "package-horey", "PackageType": "ZIP-PLUGIN", "DomainPackageStatus": "ACTIVE",
               "PackageVersion": "v1", "DomainName": DOMAIN}
    other = {**package, "PackageID": "F00000000002", "PackageName": "package-other-horey"}
    ctx = compare(aws, before={"packages": [package, other]},
                  after={"packages": [{**package, "PackageVersion": "v2"}], "nodes": nodes(4, "r6g.xlarge.search")})
    findings = by_key(ctx.findings)
    assert findings["domain_config_changed:Packages.package-horey.PackageVersion"].after == "v2"
    assert findings["domain_config_changed:Packages.package-other-horey"].message == "Packages.package-other-horey removed"
    assert (findings["domain_config_changed:Nodes.Total"].before, findings["domain_config_changed:Nodes.Total"].after) == (3, 4)
    assert findings["domain_config_changed:Nodes.InstanceType.r6g.large.search"].after == 0
    assert findings["domain_config_changed:Nodes.InstanceType.r6g.xlarge.search"].after == 4


def metrics(**changes: list[float]) -> dict[int, dict[str, list[float]]]:
    return {60: {**HEALTHY_METRICS, **changes}, 1440: HEALTHY_METRICS}


@pytest.mark.unit
def test_metric_regressions(aws: StubbedAWS) -> None:
    ctx = compare(aws, after={"metrics": metrics(**{"ClusterStatus.red": [0.0, 1.0], "SearchLatency": [50.0, 70.0], "CPUUtilization": [30.0, 35.0],
                                                    "IndexingRate": [100.0, 120.0]})})
    findings = {finding.location["item"]: finding for finding in ctx.findings}
    assert set(findings) == {"ClusterStatus.red", "SearchLatency", "IndexingRate"}, "CPU 25 -> 35 is within its thresholds"
    red = findings["ClusterStatus.red"]
    assert (red.severity, red.classification, red.location["key"], red.before, red.after) == ("critical", "regression", "60m Maximum", 0.0, 1.0)
    assert red.next_steps == [f"infrastructure_api_opensearch_get_domain_metrics(domain_name='{DOMAIN}', metrics=['ClusterStatus.red:Maximum'], "
                              f"window='60m', end_time='2026-12-20T02:05:00Z', period=300, include_datapoints=True, region='eu-west-1')"]
    latency = findings["SearchLatency"]
    assert (latency.severity, latency.classification, latency.before, latency.after) == ("major", "unknown", 21.0, 60.0)
    assert (findings["IndexingRate"].before, findings["IndexingRate"].after) == (510.0, 110.0)


@pytest.mark.unit
def test_cold_caches_and_thresholds(aws: StubbedAWS) -> None:
    recent = {"ChangeId": "change-id-horey-00000000000000000002", "Status": "COMPLETED", "StartTime": ANCHOR - datetime.timedelta(hours=3),
              "LastUpdatedTime": ANCHOR - datetime.timedelta(hours=1)}
    after = {"metrics": metrics(SearchLatency=[50.0, 70.0], CPUUtilization=[90.0, 95.0]), "progress": recent}
    findings = {finding.location["item"]: finding for finding in compare(aws, after=after).findings}
    for name in ("SearchLatency", "CPUUtilization"):
        assert (findings[name].severity, findings[name].classification) == ("minor", "environment_change"), name
    findings = {finding.location["item"]: finding for finding in compare(aws, after=after, cold_cache_hours=0.5,
                                                                         metric_thresholds={"SearchLatency": {"relative": 5}}).findings}
    assert set(findings) == {"CPUUtilization"} and findings["CPUUtilization"].classification == "unknown"


@pytest.mark.unit
def test_windows_that_do_not_match_are_not_compared(aws: StubbedAWS) -> None:
    before = {"options": OpenSearchAWSSnapshotOptions(metrics_windows_minutes=[60], metrics_period_seconds=60)}
    after = {"options": OpenSearchAWSSnapshotOptions(metrics_windows_minutes=[60]), "metrics": {60: {**HEALTHY_METRICS, "ClusterStatus.red": [1.0]}}}
    ctx = compare(aws, before=before, after=after)
    assert not ctx.findings and ctx.warnings == ["CloudWatch window_60m.json: the windows differ in length or period: not compared"]
    partial = {name: values for name, values in HEALTHY_METRICS.items() if name != "SearchLatency"}
    ctx = compare(aws, after={"metrics": {60: partial, 1440: HEALTHY_METRICS}})
    assert not ctx.findings and ctx.warnings == ["CloudWatch window_60m.json: no datapoints on one side for SearchLatency: not compared"]


def health(aws: StubbedAWS, target_version: str | None = None, **answers: Any) -> dict[str, Finding]:
    snapshot = view(aws, "20261220T030700Z-horey-000001", **answers)
    ctx = FakeHealthContext(OPENSEARCH_AWS_DESCRIPTOR, snapshot, target_version)
    OPENSEARCH_AWS_DESCRIPTOR.health_checks(ctx)
    return {finding.category: finding for finding in ctx.findings}


@pytest.mark.unit
def test_health_of_a_healthy_domain(aws: StubbedAWS) -> None:
    assert not health(aws, "3.9")
    snapshot = view(aws, "20261220T030700Z-horey-000002")
    assert OPENSEARCH_AWS_DESCRIPTOR.version_of(snapshot.manifest) == (3, 7, 0)
    assert OPENSEARCH_AWS_DESCRIPTOR.compare_summary(snapshot) == {"engine_version": "OpenSearch_3.7", "service_software_version": "OpenSearch_3_7_R20261101"}


@pytest.mark.unit
def test_health_findings(aws: StubbedAWS) -> None:
    software = {"CurrentVersion": "OpenSearch_3_7_R20261101", "NewVersion": "OpenSearch_3_7_R20261201", "UpdateAvailable": True,
                "UpdateStatus": "ELIGIBLE", "OptionalDeployment": False, "AutomatedUpdateDate": ANCHOR + datetime.timedelta(days=3)}
    dry_run = {"DryRunProgressStatus": {"DryRunId": "dry-run-id-horey-0000000000000000001", "DryRunStatus": "succeeded",
                                        "CreationDate": "2026-12-19T00:00:00Z", "UpdateDate": "2026-12-19T00:00:00Z",
                                        "ValidationFailures": [{"Code": "code-horey", "Message": "message-horey"}]},
               "DryRunResults": {"DeploymentType": "Blue/Green", "Message": "message-horey"}}
    findings = health(aws, "OpenSearch_3.11", status=domain_status(ModifyingProperties=[{"Name": "ClusterConfig.InstanceCount", "ActiveValue": "3",
                                                                                         "PendingValue": "4", "ValueType": "PLAIN_TEXT"}],
                                                                   ServiceSoftwareOptions=software),
                      health={"ClusterHealth": "Yellow", "TotalShards": "10", "TotalUnAssignedShards": "2"},
                      upgrade_status={"UpgradeStep": "PRE_UPGRADE_CHECK", "StepStatus": "FAILED", "UpgradeName": "upgrade-horey"},
                      dry_run=dry_run, metrics={60: {**HEALTHY_METRICS, "ClusterStatus.red": [0.0, 1.0], "FreeStorageSpace": [9000.0, 9500.0]},
                                                1440: HEALTHY_METRICS})
    assert set(findings) == {"domain_change_in_progress", "domain_health_not_green", "domain_upgrade_not_eligible", "domain_upgrade_failed",
                             "domain_dry_run_validation_failed", "domain_change_needs_blue_green", "domain_service_software_update", "metrics_problem"}
    assert findings["domain_change_in_progress"].message == "1 properties changing"
    assert findings["domain_health_not_green"].severity == "major" and findings["domain_health_not_green"].message == "2 unassigned shards of 10"
    eligibility = findings["domain_upgrade_not_eligible"]
    assert (eligibility.severity, eligibility.before, eligibility.after) == ("critical", "OpenSearch_3.7", "OpenSearch_3.11")
    assert eligibility.details["compatible_targets"] == ["OpenSearch_3.9"]
    assert findings["domain_upgrade_failed"].location["key"] == "PRE_UPGRADE_CHECK"
    assert findings["domain_service_software_update"].severity == "major", "a required update"
    assert findings["domain_dry_run_validation_failed"].message == "1: message-horey"


@pytest.mark.unit
def test_metric_problems_in_the_shortest_window(aws: StubbedAWS) -> None:
    options = OpenSearchAWSSnapshotOptions(metrics_windows_minutes=[1440, 60])
    snapshot = view(aws, "20261220T030700Z-horey-000001", options, metrics={60: {**HEALTHY_METRICS, "ClusterStatus.red": [0.0, 1.0],
                                                                                   "FreeStorageSpace": [9000.0, 9500.0]},
                                                                               1440: {**HEALTHY_METRICS, "AlertingDegraded": [1.0, 0.0]}})
    ctx = FakeHealthContext(OPENSEARCH_AWS_DESCRIPTOR, snapshot, None)
    OPENSEARCH_AWS_DESCRIPTOR.health_checks(ctx)
    problems = {finding.location["item"]: finding for finding in ctx.findings if finding.category == "metrics_problem"}
    assert set(problems) == {"ClusterStatus.red", "FreeStorageSpace"}, "the 24-hour window is not judged"
    assert problems["ClusterStatus.red"].severity == "critical" and problems["FreeStorageSpace"].severity == "major"
    assert problems["FreeStorageSpace"].title == "CloudWatch FreeStorageSpace (60m Minimum): 9000.0 (Minimum, below 20480)"
