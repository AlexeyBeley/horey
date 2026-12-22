"""
The OpenSearch composite of horey.snapshot_api with two fake providers (no network): delegation (each provider's phases
see their own client), disjoint sections and categories, the cross-provider gate check, the reclassification of REST
findings by the AWS upgrade history, the merge of the preflight lanes, records and manifests; the contract's
conformance; the OpenSearch target validation. Offline.
"""

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from horey.infrastructure_api.opensearch_aws_snapshot.descriptor import OpenSearchAWSSnapshotDescriptor
from horey.opensearch_api.snapshot_provider import OpenSearchSnapshotDescriptor
from horey.snapshot_api.config import TargetConfiguration, TargetConfigurationError
from horey.snapshot_api.opensearch_composite import (CROSS_CHECK, OpenSearchCompositeDescriptor, OpenSearchCompositeProvider, composite_descriptor,
                                                     cross_check, reclassify)
from horey.snapshot_api.opensearch_product import OpenSearchProduct
from horey.snapshot_contract.model import FindingCategory, Identity, Phase, PreflightCheck, PreflightResult, SnapshotError
from horey.snapshot_contract.testing import FakeCaptureContext, FakeClock, FakeCompareContext, FakeSnapshotView
from horey.snapshot_contract.testing.conformance import ProviderConformanceTests

# pylint: disable= missing-function-docstring

ENDPOINT = "search-domain-horey.eu-west-1.es.amazonaws.com"


def passed_check(check_id: str, lane: str, stage: str, data: dict[str, Any] | None = None) -> PreflightCheck:
    return PreflightCheck(check_id, area="access", lane=lane, stage=stage, title=check_id, run=lambda ctx: PreflightResult.passed(data or {}))


def writing_phase(name: str, path: str, ctx: Any) -> Phase:
    def run(_ctx: Any) -> bool:
        ctx.write(path, {"client": ctx.client.name})
        return True

    return Phase(name, run)


class FakeRest(OpenSearchSnapshotDescriptor):
    """
    The REST provider's live hooks, faked.
    """

    phase_names = ("cluster",)

    @staticmethod
    def identity() -> Identity:
        return Identity.from_address(f"https://{ENDPOINT}")

    @staticmethod
    def error_classifier() -> Any:
        from horey.opensearch_api.snapshot_provider import OpenSearchErrorClassifier  # pylint: disable= import-outside-toplevel
        return OpenSearchErrorClassifier()

    @staticmethod
    def configure_client(timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> Any:
        del timeout, deadline, clock, budget
        return SimpleNamespace(name="rest")

    @staticmethod
    def make_options(**raw: Any) -> Any:
        del raw
        raise AssertionError("the composite makes the options")

    @staticmethod
    def preflight_checks(options: Any) -> list[PreflightCheck]:
        del options
        return [passed_check("opensearch.access", "gate", "gate", {"endpoint": ENDPOINT, "cluster": {"version": "3.7.0"}}),
                passed_check("opensearch.cluster.health", "rest", "lanes")]

    @staticmethod
    def preflight_record(report: Any) -> dict[str, Any]:
        del report
        return {"cluster": {"version": "3.7.0"}, "outcomes": {"opensearch.access": "passed"}, "warnings": ["warning horey"]}

    @staticmethod
    def manifest_fields(options: Any, baseline: Any, preflight: dict[str, Any]) -> dict[str, Any]:
        del options, baseline
        return {"opensearch": {"version": (preflight.get("cluster") or {}).get("version")}, "plan": {}, "warnings": list(preflight.get("warnings") or [])}

    def capture_phases(self, ctx: Any) -> list[Phase]:
        return [writing_phase(name, f"{name}/info.json", ctx) for name in self.phase_names]

    @staticmethod
    def capture_progress(ctx: Any) -> None:
        ctx.manifest.setdefault("progress", {})["cluster"] = {"done": 0, "total": 1, "errors": 0}

    @staticmethod
    def finish_capture(ctx: Any) -> None:
        ctx.manifest.setdefault("finished", []).append("rest")


class FakeAWS(OpenSearchAWSSnapshotDescriptor):
    """
    The AWS provider's live hooks, faked.
    """

    domain: dict[str, Any] = {"domain_name": "domain-horey", "region": "eu-west-1", "endpoint": ENDPOINT, "engine_version": "OpenSearch_3.7",
                              "processing": False, "upgrade_processing": False}

    @staticmethod
    def identity() -> Identity:
        return Identity("aws-opensearch://eu-west-1/domain-horey", "domain-horey (eu-west-1)", "")

    @staticmethod
    def error_classifier() -> Any:
        from horey.infrastructure_api.opensearch_aws_snapshot.provider import OpenSearchAWSErrorClassifier  # pylint: disable= import-outside-toplevel
        return OpenSearchAWSErrorClassifier()

    @staticmethod
    def configure_client(timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> Any:
        del timeout, deadline, clock, budget
        return SimpleNamespace(name="aws")

    def preflight_checks(self, options: Any) -> list[PreflightCheck]:
        del options
        return [passed_check("aws.identity", "gate", "gate"), passed_check("aws.domain", "gate", "gate", dict(self.domain)),
                passed_check("aws.domain_config", "aws", "lanes")]

    @staticmethod
    def preflight_record(report: Any) -> dict[str, Any]:
        del report
        return {"identity": "user:horey", "domain": {"domain_name": "domain-horey"}, "outcomes": {"aws.domain": "passed"}, "warnings": ["warning horey"]}

    @staticmethod
    def manifest_fields(options: Any, baseline: Any, preflight: dict[str, Any]) -> dict[str, Any]:
        del options, baseline
        return {"aws": {"domain_name": "domain-horey", "region": "eu-west-1", "engine_version": "OpenSearch_3.7"},
                "warnings": list(preflight.get("warnings") or []) + ["aws warning horey"]}

    @staticmethod
    def capture_phases(ctx: Any) -> list[Phase]:
        return [writing_phase("domain", "domain/status.json", ctx), writing_phase("cloudwatch", "cloudwatch/window_60m.json", ctx)]

    @staticmethod
    def capture_progress(ctx: Any) -> None:
        ctx.manifest.setdefault("progress", {})["domain"] = {"done": 0, "total": 1, "errors": 0}

    @staticmethod
    def finish_capture(ctx: Any) -> None:
        ctx.manifest.setdefault("finished", []).append("aws")


def composite(rest: Any = None) -> OpenSearchCompositeProvider:
    return OpenSearchCompositeProvider(rest or FakeRest(), FakeAWS())


class TestOpenSearchCompositeConformance(ProviderConformanceTests):
    """
    The contract's checks of the composite.
    """

    pytestmark = pytest.mark.unit
    step_fields = {"domain": "domain-horey", "region": "eu-west-1", "metric_spec": "Nodes:Minimum", "window": "60m", "end_time": "2026-12-20T02:05:00Z",
                   "period": 300, "snapshot_id": "20261220T030700Z-horey-000001", "path": "cluster/health.json", "period_end": 1797732300000,
                   "time_from": "1797638400000", "time_to": "1797724800000", "time_field": "timestamp_horey", "object_type": "dashboard",
                   "tenant": "global_tenant", "repository": "cs-automated-horey"}

    def make_provider(self) -> Any:
        return composite()

    def make_descriptor(self) -> Any:
        return composite_descriptor()


@pytest.mark.unit
def test_capture_delegation() -> None:
    provider = composite()
    options = provider.make_options()
    ctx = FakeCaptureContext(options, {"snapshot_id": "20261220T030700Z-horey-000001", "anchor_ms": 1797732300000, "plan": {}, "progress": {}},
                             provider.configure_client(30, None, FakeClock()), provider)
    phases = provider.capture_phases(ctx)
    assert [phase.name for phase in phases] == ["domain", "cloudwatch", "cluster"], "the AWS phases first"
    provider.capture_progress(ctx)
    for phase in phases:
        assert phase.run(ctx)
    provider.finish_capture(ctx)
    assert ctx.files["domain/status.json"] == {"client": "aws"} and ctx.files["cluster/info.json"] == {"client": "rest"}, "each its own client"
    assert set(ctx.manifest["progress"]) == {"domain", "cluster"} and ctx.manifest["finished"] == ["aws", "rest"]
    assert (options.concurrency, options.metrics_period_seconds, options.data_window_days) == (2, 300, 7), "the REST defaults win"


@pytest.mark.unit
def test_sections_and_categories_are_disjoint() -> None:
    rest = FakeRest()
    rest.phase_names = ("cluster", "domain")
    provider = composite(rest)
    ctx = FakeCaptureContext(provider.make_options(), None, provider.configure_client(30, None, FakeClock()), provider)
    with pytest.raises(SnapshotError, match=r"write the same sections: \['domain'\]"):
        provider.capture_phases(ctx)
    clashing = FakeRest()
    clashing.categories = {**clashing.categories, "metrics_problem": FindingCategory("major", "current_state", "horey")}
    with pytest.raises(ValueError, match=r"share categories: \['metrics_problem'\]"):
        OpenSearchCompositeDescriptor(clashing, FakeAWS())


@pytest.mark.unit
def test_preflight_lanes_are_merged() -> None:
    checks = composite().preflight_checks(None)
    assert [(check.id, check.stage, check.lane) for check in checks] == [
        ("opensearch.access", "gate", "gate"), ("aws.identity", "gate", "gate"), ("aws.domain", "gate", "gate"), (CROSS_CHECK, "gate", "gate"),
        ("opensearch.cluster.health", "lanes", "rest"), ("aws.domain_config", "lanes", "aws")]


def run_cross(domain_changes: dict[str, Any], rest_version: str = "3.7.0", endpoint: str = ENDPOINT) -> PreflightResult:
    results = {"opensearch.access": PreflightResult.passed({"endpoint": endpoint, "cluster": {"version": rest_version}}),
               "aws.domain": PreflightResult.passed({**FakeAWS.domain, **domain_changes})}
    return cross_check(SimpleNamespace(results=results))


@pytest.mark.unit
def test_cross_provider_check() -> None:
    assert run_cross({}).outcome == "passed"
    assert run_cross({"endpoint": None, "endpoints": {"vpc": ENDPOINT}}).outcome == "passed", "a VPC endpoint"
    assert run_cross({"custom_endpoint": "search.horey.com"}, endpoint="search.horey.com").outcome == "passed", "a custom endpoint"
    failed = run_cross({"engine_version": "OpenSearch_3.9", "upgrade_processing": True}, endpoint="search-other-horey.eu-west-1.es.amazonaws.com")
    assert failed.outcome == "failed"
    assert "the REST endpoint search-other-horey.eu-west-1.es.amazonaws.com is not an endpoint of domain domain-horey in eu-west-1" in failed.message
    assert "OpenSearch answers 3.7.0 but the domain's engine version is OpenSearch_3.9" in failed.message and "a domain change is in progress" in failed.message


@pytest.mark.unit
def test_records_and_manifest_are_merged() -> None:
    provider = composite()
    record = provider.preflight_record(None)
    assert record["outcomes"] == {"aws.domain": "passed", "opensearch.access": "passed"} and record["warnings"] == ["warning horey"]
    fields = provider.manifest_fields(provider.make_options(), None, record)
    assert fields["product"] == "opensearch" and fields["opensearch"]["version"] == "3.7.0" and fields["aws"]["domain_name"] == "domain-horey"
    assert fields["warnings"] == ["warning horey", "aws warning horey"]


def comparison(upgrade_start: str) -> FakeCompareContext:
    before = FakeSnapshotView("20261220T030700Z-horey-000001", {"snapshot_id": "20261220T030700Z-horey-000001", "created": "2026-12-20T03:07:00Z"})
    after = FakeSnapshotView("20261221T030700Z-horey-000002", {"snapshot_id": "20261221T030700Z-horey-000002", "created": "2026-12-21T03:07:00Z"},
                             {"domain/upgrade_history.json": {"UpgradeHistories": [{"UpgradeStatus": "SUCCEEDED", "StartTimestamp": upgrade_start}]}})
    ctx = FakeCompareContext(composite_descriptor(), before, after)
    for category, conditions, key in (("plugin_version_changed", ["no_upgrade"], ""), ("query_latency_regression", [], ""),
                                      ("cluster_setting_changed", [], "defaults"), ("cluster_setting_changed", [], "persistent"),
                                      ("monitor_missing", [], "")):
        ctx.add(ctx.new_finding(category, {"section": "cluster", "item": f"item-{category}", "key": key}, conditions))
    return ctx


@pytest.mark.unit
def test_reclassification_by_the_aws_upgrade_history() -> None:
    ctx = comparison("2026-12-20T20:00:00Z")
    reclassify(ctx)
    classes = [(finding.category, finding.location.get("key", ""), finding.classification, finding.severity) for finding in ctx.findings]
    assert classes == [("plugin_version_changed", "", "expected_upgrade_change", "info"), ("query_latency_regression", "", "environment_change", "minor"),
                       ("cluster_setting_changed", "defaults", "expected_upgrade_change", "info"), ("cluster_setting_changed", "persistent", "unknown", "major"),
                       ("monitor_missing", "", "regression", "critical")]
    assert ctx.findings[0].details["reclassified_by"].startswith("an upgrade or domain change")
    untouched = comparison("2026-12-19T20:00:00Z")
    reclassify(untouched)
    assert untouched.findings[0].classification == "unknown", "an upgrade before the before snapshot explains nothing"


def target(**changes: Any) -> TargetConfiguration:
    values = {"file_name": "snapshot_api_configuration_horey.json", "product": "opensearch", "name": "target_horey",
              "providers": {"rest": {"configuration_name": "opensearch_api_configuration_horey.json"},
                            "aws": {"configuration_name": "infrastructure_api_configuration_horey.json", "domain_name": "domain-horey",
                                    "region": "eu-west-1"}},
              "profile": {"index_patterns": ["index_horey-*"], "timestamp_field": "timestamp_horey"},
              "load": {"concurrency": 2, "data_window_days": 1}, "thresholds": {"metrics": {"SearchLatency": {"relative": 1.0}}}}
    values.update(changes)
    return TargetConfiguration(**values)


@pytest.mark.unit
def test_target_validation() -> None:
    product = OpenSearchProduct()
    product.validate_target(target())
    bad = target(providers={"rest": {}, "aws": {"configuration_name": "infrastructure_api_configuration_horey.json", "region": "horey"}, "grafana": {}},
                 profile={"index_pattern": []}, load={"concurrency": 4, "speed": 1}, thresholds={"latency": 1})
    with pytest.raises(TargetConfigurationError) as error_info:
        product.validate_target(bad)
    message = str(error_info.value)
    for problem in ("providers.rest needs configuration_name", "providers.aws needs domain_name", "unknown providers ['grafana']",
                    "providers.aws.region must be an AWS region name", "profile: Unknown profile keys: index_pattern", "load.concurrency must be between 1 and 2",
                    "unknown load key 'speed'", "thresholds must be"):
        assert problem in message, problem
    assert product.target_values(target()) == {"concurrency": 2, "data_window_days": 1, "profile": target().profile}
    options = product.compare_options(target(suppressions=["f-horey"]))
    assert options.suppressions == ["f-horey"] and options.metric_thresholds == {"SearchLatency": {"relative": 1.0}}
    assert dataclasses.asdict(product.compare_options())["cold_cache_hours"] == 6
