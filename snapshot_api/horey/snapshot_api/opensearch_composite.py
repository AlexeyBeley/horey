"""
The OpenSearch composite of horey.snapshot_api: one product, "opensearch", made of the REST provider
(horey.opensearch_api: the cluster's sections) and the AWS provider (horey.infrastructure_api: the domain and its
CloudWatch metrics), both written against horey.snapshot_contract. Imported only when the OpenSearch product is used.

    capture        the AWS phases, then the REST phases; their names (the files' sections) must be disjoint; each
                   provider's phases see the run's context with their own client
    preflight      gate: the REST gate, the AWS gates, then the cross-provider check (the REST endpoint is an endpoint
                   of the configured domain, the engine version is the REST version, no domain change in progress);
                   lanes: the REST lane and the AWS lane, in parallel with the engine's local lane
    compare        the AWS areas, the REST areas, then the reclassification of REST findings an AWS-recorded upgrade
                   between the snapshots explains
    health         both providers
"""

import dataclasses
from typing import Any, ClassVar

from horey.infrastructure_api.opensearch_aws_snapshot.compare import OpenSearchAWSCompareOptions
from horey.infrastructure_api.opensearch_aws_snapshot.descriptor import OPENSEARCH_AWS_DESCRIPTOR
from horey.infrastructure_api.opensearch_aws_snapshot.provider import OpenSearchAWSSnapshotOptions
from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.snapshot_provider import OPENSEARCH_DESCRIPTOR, OpenSearchCompareOptions
from horey.snapshot_contract import CONTRACT_VERSION
from horey.snapshot_contract.model import Area, FindingSettings, PreflightCheck, PreflightResult, ReportProfile, SnapshotError
from horey.snapshot_contract.timeutil import iso_to_milliseconds

REST_GATE_CHECK = "opensearch.access"
AWS_DOMAIN_CHECK = "aws.domain"
CROSS_CHECK = "opensearch.cross_provider"
# REST categories an engine upgrade or a service software update explains (unknown -> expected_upgrade_change), and
# those freshly replaced nodes explain for a while (unknown -> environment_change).
UPGRADE_EXPLAINED = ("plugin_version_changed", "plugin_added", "settings_changed", "saved_object_changed", "api_removed_by_upgrade",
                     "cluster_setting_removed")
COLD_CACHE_EXPLAINED = ("query_latency_regression", "metrics_regression")


@dataclasses.dataclass
class OpenSearchCompositeOptions(OpenSearchSnapshotOptions, OpenSearchAWSSnapshotOptions):  # pylint: disable= too-many-instance-attributes
    """
    The options of both providers (the REST defaults first: concurrency 2, 30 s requests, 50 s calls).
    """

    POSITIVE_INTEGERS: ClassVar[tuple[str, ...]] = ("concurrency", "retry_attempts", "data_window_days", "metrics_period_seconds")

    def validate_more(self) -> None:
        """
        Both providers' checks.

        :return:
        """

        OpenSearchSnapshotOptions.validate_more(self)
        OpenSearchAWSSnapshotOptions.validate_more(self)


@dataclasses.dataclass
class OpenSearchCompositeCompareOptions(OpenSearchCompareOptions, OpenSearchAWSCompareOptions):
    """
    The compare options of both providers.
    """


class CompositeClient:
    """
    The clients of one run: the REST provider's and the AWS provider's.
    """

    def __init__(self, rest: Any, aws: Any) -> None:
        self.rest = rest
        self.aws = aws


class ProviderContext:
    """
    A provider's view of the composite's capture context: every member delegated, the client its own.
    """

    def __init__(self, ctx: Any, client: Any) -> None:
        object.__setattr__(self, "_ctx", ctx)
        object.__setattr__(self, "client", client)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_ctx"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_ctx"), name, value)


class CompositeErrorClassifier:
    """
    The errors of both providers: an AWS error (it has a category) is the AWS provider's, the rest the REST provider's.
    """

    def __init__(self, rest: Any, aws: Any) -> None:
        self.rest = rest
        self.aws = aws

    def owner(self, error: BaseException) -> Any:
        """
        The classifier of an error.
        """

        return self.aws if getattr(error, "category", None) is not None or self.aws.is_budget_stop(error) else self.rest

    def is_budget_stop(self, error: BaseException) -> bool:
        """
        Either provider's budget stop.
        """

        return self.rest.is_budget_stop(error) or self.aws.is_budget_stop(error)

    def unwrap(self, error: BaseException) -> BaseException:
        """
        The owner's unwrap.
        """

        return self.owner(error).unwrap(error)

    def is_retryable(self, error: BaseException) -> bool:
        """
        The owner's judgment.
        """

        return self.owner(error).is_retryable(error)

    def describe(self, error: BaseException) -> dict[str, Any]:
        """
        The owner's description.
        """

        return self.owner(error).describe(error)


def merged_keys(*groups: tuple[str, ...]) -> tuple[str, ...]:
    """
    The keys of the groups, in order, without duplicates.
    """

    return tuple(dict.fromkeys(key for group in groups for key in group))


class OpenSearchCompositeDescriptor:
    """
    The OpenSearch product, statically: the two descriptors joined.
    """

    name = "opensearch"
    contract_version = CONTRACT_VERSION
    local_preflight = True

    def __init__(self, rest: Any, aws: Any) -> None:
        """
        :param rest: the REST descriptor (or provider)
        :param aws: the AWS descriptor (or provider)
        :raises ValueError: the providers share a category
        """

        overlap = sorted(set(rest.categories) & set(aws.categories))
        if overlap:
            raise ValueError(f"The OpenSearch providers share categories: {overlap}")
        self.rest, self.aws = rest, aws
        self.format_version = rest.format_version
        self.tool_label, self.tool_version_key = rest.tool_label, rest.tool_version_key
        self.storage_settings = rest.storage_settings
        self.categories = {**aws.categories, **rest.categories}
        rest_settings, aws_settings = rest.finding_settings, aws.finding_settings

        def sort_key(location: dict[str, Any]) -> tuple[Any, ...]:
            key = aws_settings.location_sort_key(location)
            return key if key and key[0] != 99 else rest_settings.location_sort_key(location)

        self.finding_settings = FindingSettings(location_keys=merged_keys(rest_settings.location_keys, aws_settings.location_keys),
                                                location_id_keys=merged_keys(rest_settings.location_id_keys, aws_settings.location_id_keys),
                                                url_key=rest_settings.url_key, urls_key=rest_settings.urls_key, display_fields=rest_settings.display_fields,
                                                location_sort_key=sort_key)
        self.report_profile = ReportProfile(title="OpenSearch", upgrade_risk_categories=merged_keys(aws.report_profile.upgrade_risk_categories,
                                                                                                    rest.report_profile.upgrade_risk_categories),
                                            always_headline_categories=merged_keys(aws.report_profile.always_headline_categories,
                                                                                   rest.report_profile.always_headline_categories),
                                            occurrence_keys=rest.report_profile.occurrence_keys)

    @staticmethod
    def make_compare_options(**raw: Any) -> OpenSearchCompositeCompareOptions:
        """
        The compare options of both providers (unknown keys ignored).

        :param raw:
        :return:
        """

        names = {field.name for field in dataclasses.fields(OpenSearchCompositeCompareOptions)}
        return OpenSearchCompositeCompareOptions(**{key: value for key, value in raw.items() if key in names})

    def compare_areas(self, ctx: Any) -> list[Area]:
        """
        The AWS areas, the REST areas, the reclassification.

        :param ctx:
        :return:
        """

        return [*self.aws.compare_areas(ctx), *self.rest.compare_areas(ctx), Area("opensearch_reclassification", reclassify)]

    def compare_summary(self, view: Any) -> dict[str, Any]:
        """
        Both providers' keys of a side.

        :param view:
        :return:
        """

        return {**self.aws.compare_summary(view), **self.rest.compare_summary(view)}

    def health_checks(self, ctx: Any) -> None:
        """
        Both providers' checks.

        :param ctx:
        :return:
        """

        self.aws.health_checks(ctx)
        self.rest.health_checks(ctx)

    def version_of(self, manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        """
        The OpenSearch version (the REST provider's record).

        :param manifest:
        :return:
        """

        return self.rest.version_of(manifest)


def changes_between(ctx: Any) -> bool:
    """
    Whether the after snapshot's AWS records show an upgrade or a completed domain change between the two snapshots'
    creation times.
    """

    start, end = (iso_to_milliseconds(view.manifest.get("created")) for view in (ctx.before, ctx.after))
    if start is None or end is None:
        return False
    moments = []
    for upgrade in (ctx.after.read("domain/upgrade_history.json") or {}).get("UpgradeHistories") or []:
        if str(upgrade.get("UpgradeStatus", "")).startswith("SUCCEEDED"):
            moments.append(iso_to_milliseconds(upgrade.get("StartTimestamp")))
    progress = ctx.after.read("domain/change_progress.json") or {}
    if progress.get("Status") == "COMPLETED":
        moments.append(iso_to_milliseconds(progress.get("LastUpdatedTime")))
    return any(moment is not None and start < moment <= end for moment in moments)


def reclassify(ctx: Any) -> None:
    """
    The composite's area: REST findings of unknown cause that an AWS-recorded upgrade between the snapshots explains.

    :param ctx:
    :return:
    """

    if not changes_between(ctx):
        return
    for finding in ctx.findings:
        if finding.classification != "unknown":
            continue
        defaults = finding.category == "cluster_setting_changed" and finding.location.get("key") == "defaults"
        if finding.category in UPGRADE_EXPLAINED or defaults:
            finding.classification, finding.severity = "expected_upgrade_change", "info"
        elif finding.category in COLD_CACHE_EXPLAINED:
            finding.classification, finding.severity = "environment_change", "minor"
        else:
            continue
        finding.details = {**(finding.details or {}), "reclassified_by": "an upgrade or domain change between the snapshots (AWS records)"}


def endpoints_of(domain: dict[str, Any]) -> set[str]:
    """
    Every endpoint host of the AWS gate's domain data.
    """

    hosts = {domain.get("endpoint"), domain.get("endpoint_v2"), domain.get("custom_endpoint"), *((domain.get("endpoints") or {}).values())}
    return {str(host).lower() for host in hosts if host}


def cross_check(ctx: Any) -> PreflightResult:
    """
    The gate's cross-provider check: the REST endpoint is an endpoint of the configured domain, the engine version is
    the REST version, no domain change is in progress.
    """

    rest = getattr(ctx.results.get(REST_GATE_CHECK), "data", None) or {}
    domain = getattr(ctx.results.get(AWS_DOMAIN_CHECK), "data", None) or {}
    problems = []
    endpoint = str(rest.get("endpoint") or "").lower()
    if endpoint not in endpoints_of(domain):
        problems.append(f"the REST endpoint {endpoint} is not an endpoint of domain {domain.get('domain_name')} in {domain.get('region')} "
                        f"({', '.join(sorted(endpoints_of(domain))) or 'none'}): the target's providers name different clusters")
    rest_version = str((rest.get("cluster") or {}).get("version") or "")
    engine = str(domain.get("engine_version") or "")
    if rest_version.split(".")[:2] != engine.rsplit("_", maxsplit=1)[-1].split(".")[:2]:
        problems.append(f"OpenSearch answers {rest_version} but the domain's engine version is {engine}")
    if domain.get("processing") or domain.get("upgrade_processing"):
        problems.append("a domain change is in progress")
    if problems:
        return PreflightResult.failed("; ".join(problems))
    return PreflightResult.passed({"endpoint": endpoint, "version": rest_version})


class OpenSearchCompositeProvider(OpenSearchCompositeDescriptor):
    """
    The OpenSearch product of a target: the REST provider and the AWS provider of its configurations.
    """

    @staticmethod
    def make_options(**raw: Any) -> OpenSearchCompositeOptions:
        """
        Both providers' options (unknown keys ignored).

        :param raw:
        :return:
        """

        return OpenSearchCompositeOptions.from_dict(raw)  # type: ignore[return-value]

    def error_classifier(self) -> CompositeErrorClassifier:
        """
        Both providers' errors.

        :return:
        """

        return CompositeErrorClassifier(self.rest.error_classifier(), self.aws.error_classifier())

    def identity(self) -> Any:
        """
        The cluster's endpoint (the REST provider's identity).

        :return:
        """

        return self.rest.identity()

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> CompositeClient:
        """
        Both providers' clients for one run.

        :param timeout:
        :param deadline:
        :param clock:
        :param budget:
        :return:
        """

        return CompositeClient(self.rest.configure_client(timeout, deadline, clock, budget), self.aws.configure_client(timeout, deadline, clock, budget))

    def preflight_checks(self, options: Any) -> list[PreflightCheck]:
        """
        Gate: the REST gate, the AWS gates, the cross-provider check; lanes: REST and AWS.

        :param options:
        :return:
        """

        rest, aws = list(self.rest.preflight_checks(options)), list(self.aws.preflight_checks(options))
        cross = PreflightCheck(CROSS_CHECK, area="access", lane="gate", stage="gate", title="The REST endpoint and the AWS domain are one cluster",
                               run=cross_check, permission="", fix="Correct the target's providers: rest and aws must name the same domain")
        return [*(check for check in rest + aws if check.stage == "gate"), cross, *(check for check in rest + aws if check.stage != "gate")]

    def preflight_record(self, report: Any) -> dict[str, Any]:
        """
        One record: the REST provider's (cluster, server time, outcomes, routes not available), the AWS provider's
        (identity, domain, outcomes), the warnings of both.

        :param report:
        :return:
        """

        rest, aws = self.rest.preflight_record(report), self.aws.preflight_record(report)
        return {**aws, **rest, "outcomes": {**(aws.get("outcomes") or {}), **(rest.get("outcomes") or {})},
                "warnings": list(dict.fromkeys([*(rest.get("warnings") or []), *(aws.get("warnings") or [])]))}

    def manifest_fields(self, options: Any, baseline: dict[str, Any] | None, preflight: dict[str, Any]) -> dict[str, Any]:
        """
        Both providers' keys, the product.

        :param options:
        :param baseline:
        :param preflight:
        :return:
        """

        rest, aws = self.rest.manifest_fields(options, baseline, preflight), self.aws.manifest_fields(options, baseline, preflight)
        return {**aws, **rest, "product": self.name, "warnings": list(dict.fromkeys([*(rest.get("warnings") or []), *(aws.get("warnings") or [])]))}

    def contexts(self, ctx: Any) -> tuple[ProviderContext, ProviderContext]:
        """
        The AWS and the REST provider's views of a context.
        """

        return ProviderContext(ctx, ctx.client.aws), ProviderContext(ctx, ctx.client.rest)

    def capture_phases(self, ctx: Any) -> list[Any]:
        """
        The AWS phases, then the REST phases.

        :param ctx:
        :return:
        :raises SnapshotError: the phase names (sections) are not disjoint
        """

        aws_ctx, rest_ctx = self.contexts(ctx)
        aws, rest = list(self.aws.capture_phases(aws_ctx)), list(self.rest.capture_phases(rest_ctx))
        shared = sorted({phase.name for phase in aws} & {phase.name for phase in rest})
        if shared:
            raise SnapshotError(f"The OpenSearch providers write the same sections: {shared}")
        return aws + rest

    def capture_progress(self, ctx: Any) -> None:
        """
        Both providers' progress.

        :param ctx:
        :return:
        """

        aws_ctx, rest_ctx = self.contexts(ctx)
        self.aws.capture_progress(aws_ctx)
        self.rest.capture_progress(rest_ctx)

    def finish_capture(self, ctx: Any) -> None:
        """
        Both providers' finish.

        :param ctx:
        :return:
        """

        aws_ctx, rest_ctx = self.contexts(ctx)
        self.aws.finish_capture(aws_ctx)
        self.rest.finish_capture(rest_ctx)


def composite_descriptor() -> OpenSearchCompositeDescriptor:
    """
    The offline OpenSearch descriptor.

    :return:
    """

    return OpenSearchCompositeDescriptor(OPENSEARCH_DESCRIPTOR, OPENSEARCH_AWS_DESCRIPTOR)
