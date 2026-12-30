"""
The OpenSearch AWS snapshot provider without the engine: the contract's conformance checks, the options, the preflight
checks (gate and aws lane) and the capture on stubbed AWS (botocore Stubber): the stored files, the summarized access
policy, no secret stored, metrics windows ending at the anchor, warnings for metrics without datapoints, budget stops
and resumed calls. Offline.
"""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from inspection_stubs import StubbedAWS, fixture_aws  # pylint: disable= unused-import
from opensearch_aws_snapshot_support import (ACCOUNT_ID, ADDRESSES, ANCHOR, DOMAIN, DOMAIN_ARN, ENDPOINT, REGION, add_domain_reads, capture,
                                             domain_config, domain_status, make_provider, metric_results, policy)

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.infrastructure_api.opensearch_aws_snapshot.capture import OpenSearchAWSCapture
from horey.infrastructure_api.opensearch_aws_snapshot.client import AWSDeadlineError
from horey.infrastructure_api.opensearch_aws_snapshot.descriptor import OPENSEARCH_AWS_DESCRIPTOR
from horey.infrastructure_api.opensearch_aws_snapshot.provider import LANE_READS, OpenSearchAWSSnapshotOptions
from horey.snapshot_contract.model import PreflightResult
from horey.snapshot_contract.testing import FakeCaptureContext, FakeClock
from horey.snapshot_contract.testing.conformance import ProviderConformanceTests

# pylint: disable= missing-function-docstring

CONFIGURATION_TEXT = "configuration infrastructure_api_configuration_horey.json"


class TestOpenSearchAWSConformance(ProviderConformanceTests):
    """
    The contract's checks.
    """

    pytestmark = pytest.mark.unit
    step_fields = {"domain": DOMAIN, "region": REGION, "metric_spec": "Nodes:Minimum", "window": "60m", "end_time": "2026-12-20T02:05:00Z",
                   "period": 300, "snapshot_id": "20261220T030700Z-horey-000001", "path": "domain/status.json"}

    def make_provider(self) -> Any:
        return make_provider()

    def make_descriptor(self) -> Any:
        return OPENSEARCH_AWS_DESCRIPTOR


def preflight_context(provider: Any, **results: PreflightResult) -> SimpleNamespace:
    return SimpleNamespace(options=provider.make_options(), clock=FakeClock(ANCHOR), baseline=None, results=results)


def run_check(provider: Any, check_id: str, **results: PreflightResult) -> PreflightResult:
    checks = {check.id: check for check in provider.preflight_checks(provider.make_options())}
    return checks[check_id].run(preflight_context(provider, **results))


@pytest.mark.unit
def test_preflight_checks_cover_every_read_of_the_capture() -> None:
    checks = make_provider().preflight_checks(OpenSearchAWSSnapshotOptions())
    assert [check.id for check in checks if check.stage == "gate"] == ["aws.identity", "aws.domain"]
    lanes = [check for check in checks if check.stage == "lanes"]
    assert {check.lane for check in lanes} == {"aws"} and len(lanes) == len(LANE_READS) + 1
    assert all(check.permission and CONFIGURATION_TEXT in check.fix for check in checks if check.id != "aws.identity")


@pytest.mark.unit
def test_gate_identity(aws: StubbedAWS) -> None:
    provider = make_provider()
    aws.add("sts", "get_caller_identity", {"Account": ACCOUNT_ID, "Arn": f"arn:aws:sts::{ACCOUNT_ID}:assumed-role/role-horey/session-horey",
                                           "UserId": "user-id-horey"})
    result = run_check(provider, "aws.identity")
    assert result.outcome == "passed" and result.data["account_id"] == ACCOUNT_ID and "session-horey" not in json.dumps(result.data)
    aws.error("sts", "get_caller_identity", "ExpiredToken", "The security token included in the request is expired", 403)
    result = run_check(provider, "aws.identity")
    assert result.outcome == "failed" and "rejected the credentials of " + CONFIGURATION_TEXT in result.message


@pytest.mark.unit
def test_gate_domain(aws: StubbedAWS) -> None:
    provider = make_provider()
    aws.add("opensearch", "describe_domain", {"DomainStatus": domain_status()}, {"DomainName": DOMAIN})
    result = run_check(provider, "aws.domain")
    assert result.outcome == "passed"
    assert {key: result.data[key] for key in ("account_id", "engine_version", "endpoint", "arn")} == {
        "account_id": ACCOUNT_ID, "engine_version": "OpenSearch_3.7", "endpoint": ENDPOINT, "arn": DOMAIN_ARN}
    aws.add("opensearch", "describe_domain", {"DomainStatus": domain_status(DomainProcessingStatus="UpgradingEngineVersion", UpgradeProcessing=True)})
    result = run_check(provider, "aws.domain")
    assert result.outcome == "failed" and "is UpgradingEngineVersion: a change is being applied" in result.message
    aws.error("opensearch", "describe_domain", "ResourceNotFoundException", "Domain not found: domain-horey", 409)
    assert "was not found in eu-west-1: check providers.aws.domain_name" in run_check(provider, "aws.domain").message
    aws.error("opensearch", "describe_domain", "AccessDeniedException", "User: role-horey is not authorized", 403)
    result = run_check(provider, "aws.domain")
    assert result.outcome == "failed" and "may not call es:DescribeDomain (AccessDeniedException)" in result.message
    assert [region for service, region in aws.regions if service == "opensearch"] == [REGION] * 4


@pytest.mark.unit
def test_lane_checks(aws: StubbedAWS) -> None:
    provider = make_provider()
    aws.error("opensearch", "describe_domain_config", "AccessDeniedException", "User: role-horey is not authorized", 403)
    result = run_check(provider, "aws.domain_config")
    assert result.outcome == "failed" and "may not call es:DescribeDomainConfig" in result.message and result.request
    aws.error("opensearch", "describe_dry_run_progress", "ResourceNotFoundException", "No dry run found", 409)
    assert run_check(provider, "aws.dry_run").outcome == "passed", "a domain without a dry run is fine"
    aws.add("opensearch", "list_packages_for_domain", {"DomainPackageDetailsList": []}, {"DomainName": DOMAIN})
    assert run_check(provider, "aws.packages").outcome == "passed"


@pytest.mark.unit
def test_metrics_check(aws: StubbedAWS) -> None:
    provider = make_provider()
    gate = PreflightResult.passed({"account_id": ACCOUNT_ID})
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": [{"Id": "m0", "Label": "Nodes", "StatusCode": "Complete",
                                                                     "Timestamps": [ANCHOR], "Values": [3.0]}]})
    assert run_check(provider, "aws.metrics", **{"aws.domain": gate}).outcome == "passed"
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": []})
    result = run_check(provider, "aws.metrics", **{"aws.domain": gate})
    assert result.outcome == "warning" and "no datapoints" in result.message
    aws.error("cloudwatch", "get_metric_data", "AccessDenied", "User: role-horey is not authorized", 403)
    assert "may not call cloudwatch:GetMetricData" in run_check(provider, "aws.metrics", **{"aws.domain": gate}).message


@pytest.mark.unit
def test_capture_writes_every_item(aws: StubbedAWS) -> None:
    provider = make_provider()
    ctx = capture(aws, provider)
    assert sorted(ctx.files) == sorted([f"domain/{name}.json" for name in ("status", "config", "health", "nodes", "upgrade_history",
                                                                           "change_progress", "scheduled_actions", "compatible_versions",
                                                                           "packages", "dry_run")] +
                                       ["cloudwatch/window_60m.json", "cloudwatch/window_1440m.json"])
    assert ctx.manifest["progress"]["domain"] == {"done": 10, "total": 10, "errors": 0}
    assert ctx.manifest["progress"]["cloudwatch"] == {"done": 2, "total": 2, "errors": 0}
    assert ctx.files["domain/dry_run.json"]["not_available"] is True
    assert ctx.manifest["aws"]["engine_version"] == "OpenSearch_3.7" and ctx.manifest["aws"]["capture_errors"] == []
    assert [region for _, region in aws.regions] == [REGION] * len(aws.regions)
    window = ctx.files["cloudwatch/window_60m.json"]["Window"]
    assert window == {"StartTime": "2026-12-20T01:05:00Z", "EndTime": "2026-12-20T02:05:00Z", "PeriodSeconds": 300}
    assert ctx.files["domain/status.json"]["Created"] is True and ctx.files["domain/change_progress.json"]["StartTime"].endswith("Z")


@pytest.mark.unit
def test_access_policy_stored_summarized_and_no_secret_stored(aws: StubbedAWS) -> None:
    provider = make_provider()
    status = domain_status(AdvancedOptions={"plugins.horey.password": "password-horey"},
                           ModifyingProperties=[{"Name": "AccessPolicies", "ActiveValue": policy(ADDRESSES),
                                                 "PendingValue": policy(ADDRESSES + ["203.0.113.0/24"]), "ValueType": "STRINGIFIED_JSON"}])
    ctx = capture(aws, provider, status=status, config=domain_config(AdvancedOptions={"plugins.horey.password": "password-horey"}))
    stored = json.dumps(ctx.files)
    assert "password-horey" not in stored and '"Statement"' not in stored, "no secret and no raw policy text"
    summary = ctx.files["domain/config.json"]["DomainConfig"]["AccessPolicies"]["Options"]
    assert summary["IpAllowList"] == ADDRESSES and summary["IpAllowListTruncated"] is False and summary["StatementCount"] == 2
    pending = ctx.files["domain/status.json"]["ModifyingProperties"][0]["PendingValue"]
    assert pending["IpAllowListCount"] == 3 and ctx.files["domain/status.json"]["AccessPolicies"]["Sha256"] == summary["Sha256"]


@pytest.mark.unit
def test_metrics_without_datapoints_give_warnings(aws: StubbedAWS) -> None:
    provider = make_provider()
    options = OpenSearchAWSSnapshotOptions(metrics_windows_minutes=[60], metrics_presets=["health"], metrics_extra=["ReadThroughput:Average"])
    ctx = capture(aws, provider, options, metrics={60: {"Nodes": [3.0, 3.0], "ClusterStatus.green": [1.0, 1.0]}})
    document = ctx.files["cloudwatch/window_60m.json"]
    assert "ReadThroughput" in document["NoData"] and "Nodes" not in document["NoData"]
    assert [warning for warning in ctx.manifest["warnings"] if warning.startswith("CloudWatch: no datapoints for")] == [
        f"CloudWatch: no datapoints for {', '.join(document['NoData'])} in the 60-minute window: not compared"]
    provider.finish_capture(ctx)
    assert len([warning for warning in ctx.manifest["warnings"] if warning.startswith("CloudWatch")]) == 1, "not repeated"


@pytest.mark.unit
def test_budget_stop_and_resume(aws: StubbedAWS) -> None:
    provider = make_provider()
    options = OpenSearchAWSSnapshotOptions(metrics_windows_minutes=[60])
    manifest = {"snapshot_id": "20261220T030700Z-horey-000001", "anchor_ms": int(ANCHOR.timestamp() * 1000), "progress": {}, "plan": {},
                "options": options.to_dict()}
    ctx = FakeCaptureContext(options, manifest, provider.configure_client(30, None, FakeClock()), provider, budget_items=3)
    add_domain_reads(aws)
    phases = provider.capture_phases(ctx)
    assert phases[0].run(ctx) is False and len(ctx.files) == 3, "the budget stopped the domain phase after 3 items"
    ctx.budget_items = None
    assert phases[0].run(ctx) is True and len(ctx.files) == 10, "the resumed call skips the written items"
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": metric_results(options, 60, {"Nodes": [3.0]})})
    assert phases[1].run(ctx) is True


@pytest.mark.unit
def test_deadline_is_a_budget_stop(aws: StubbedAWS) -> None:
    del aws
    provider = make_provider()
    clock = FakeClock()
    client = provider.configure_client(30, clock.monotonic() + 0.5, clock)
    with pytest.raises(AWSDeadlineError):
        client.describe_domain()
    assert provider.error_classifier().is_budget_stop(AWSDeadlineError("no time left")) and client.calls == 0


@pytest.mark.unit
def test_capture_errors_are_recorded_in_the_item_file(aws: StubbedAWS) -> None:
    provider = make_provider()
    options = OpenSearchAWSSnapshotOptions(metrics_windows_minutes=[60])
    manifest = {"snapshot_id": "20261220T030700Z-horey-000001", "anchor_ms": int(ANCHOR.timestamp() * 1000), "progress": {}, "plan": {},
                "options": options.to_dict()}
    ctx = FakeCaptureContext(options, manifest, provider.configure_client(30, None, FakeClock()), provider)
    aws.error("opensearch", "describe_domain", "AccessDeniedException", "User: role-horey is not authorized", 403)
    assert ctx.file_item("domain/status.json", "domain", OpenSearchAWSCapture(ctx).producers()["status"])
    error = ctx.files["domain/status.json"]["capture_error"]
    assert error["type"] == "access_denied" and error["code"] == "AccessDeniedException" and "role-horey" in error["message"]
    assert ctx.manifest["progress"]["domain"]["errors"] == 1
    classifier = provider.error_classifier()
    for code, retryable in (("ThrottlingException", True), ("InternalFailure", True), ("AccessDeniedException", False),
                            ("ResourceNotFoundException", False)):
        assert classifier.is_retryable(AWSAPIError("opensearch", "describe_domain", code, "message-horey")) is retryable, code
