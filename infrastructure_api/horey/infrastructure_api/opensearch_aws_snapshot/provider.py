"""
The OpenSearch AWS provider, live (horey.snapshot_contract's SnapshotProvider): one OpenSearch Service domain in one
region, read through the inspection APIs of an infrastructure_api environment (a configuration; the domain may live in
another region than the environment). Options, error classification, the preflight checks (gate: the credentials and
the domain's state; aws lane: one check per AWS read of the capture), the manifest keys and the capture.
"""

import dataclasses
import datetime
from typing import Any, Callable, ClassVar

from horey.infrastructure_api.opensearch_aws_snapshot.capture import OpenSearchAWSCapture, client_id_of
from horey.infrastructure_api.opensearch_aws_snapshot.client import AWSDeadlineError, OpenSearchAWSClient
from horey.infrastructure_api.opensearch_aws_snapshot.descriptor import PACKAGE_VERSION, OpenSearchAWSSnapshotDescriptor
from horey.infrastructure_api.opensearch_aws_snapshot.rules import KINDS, engine_version
from horey.infrastructure_api.opensearch_inspection_summaries import METRIC_PRESETS, metric_specs
from horey.snapshot_contract.model import Identity, Phase, PreflightCheck, PreflightResult, SnapshotOptionsBase
from horey.snapshot_contract.sanitize import mask_identity, mask_volatile, sanitize_message

DEFAULT_METRICS_WINDOWS_MINUTES = (60, 1440)
# AWS error codes worth another attempt besides throttling: the service's own failures.
RETRYABLE_CODES = ("InternalFailure", "InternalError", "InternalException", "InternalServerError", "InternalServerException",
                   "ServiceUnavailable", "ServiceUnavailableException", "ServiceFailure", "BaseException")
# Network failures of botocore (by class name: the provider does not import botocore).
RETRYABLE_ERROR_NAMES = ("EndpointConnectionError", "ConnectTimeoutError", "ReadTimeoutError", "ConnectionClosedError")
CREDENTIAL_CODES = ("NoCredentials", "ExpiredToken", "ExpiredTokenException", "InvalidClientTokenId", "UnrecognizedClientException",
                    "SignatureDoesNotMatch", "AuthFailure")
GATE_IDENTITY_CHECK = "aws.identity"
GATE_DOMAIN_CHECK = "aws.domain"
POLICY_HINT = "the read-only inspection policy of horey.infrastructure_api (docs/aws_read_only_inspection_policy.json) has every action"


@dataclasses.dataclass
class OpenSearchAWSSnapshotOptions(SnapshotOptionsBase):  # pylint: disable= too-many-instance-attributes
    """
    target_version: the engine version an upgrade goes to ("3.9" or "OpenSearch_3.9"), None - none. kind: engine_upgrade,
    service_software_update or configuration_change (what the comparison expects to change). metrics_windows_minutes:
    the CloudWatch windows ending at the anchor (equal lengths compare). metrics_period_seconds: their period (a
    multiple of 60). metrics_presets / metrics_extra: the metrics (opensearch_inspection_summaries.METRIC_PRESETS, and
    "MetricName" or "MetricName:Statistic").
    """

    POSITIVE_INTEGERS: ClassVar[tuple[str, ...]] = (*SnapshotOptionsBase.POSITIVE_INTEGERS, "metrics_period_seconds")

    target_version: str | None = None
    kind: str = "engine_upgrade"
    metrics_windows_minutes: list[int] = dataclasses.field(default_factory=lambda: list(DEFAULT_METRICS_WINDOWS_MINUTES))
    metrics_period_seconds: int = 300
    metrics_presets: list[str] = dataclasses.field(default_factory=lambda: list(METRIC_PRESETS))
    metrics_extra: list[str] = dataclasses.field(default_factory=list)

    def validate_more(self) -> None:
        """
        The kind, the target version, the windows and the metrics.

        :return:
        """

        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}, got {self.kind!r}")
        if self.target_version is not None and engine_version(self.target_version) is None:
            raise ValueError(f"target_version must be an engine version such as 3.9 or OpenSearch_3.9, got {self.target_version!r}")
        if self.metrics_period_seconds % 60:
            raise ValueError(f"metrics_period_seconds must be a multiple of 60, got {self.metrics_period_seconds!r}")
        windows = self.metrics_windows_minutes
        if not isinstance(windows, list) or not windows or len(set(windows)) != len(windows) or \
                any(not isinstance(minutes, int) or isinstance(minutes, bool) or minutes * 60 < self.metrics_period_seconds for minutes in windows):
            raise ValueError(f"metrics_windows_minutes must be distinct whole minutes, each at least one period of {self.metrics_period_seconds} s, "
                             f"got {windows!r}")
        if not self.is_strings(self.metrics_presets) or not self.is_strings(self.metrics_extra):
            raise ValueError("metrics_presets and metrics_extra must be lists of names")
        metric_specs(self.metrics_presets, self.metrics_extra)


class OpenSearchAWSErrorClassifier:
    """
    How the engine treats the AWS errors: the deadline error is a budget stop; throttling, the service's internal
    failures and network failures are retried.
    """

    @staticmethod
    def is_budget_stop(error: BaseException) -> bool:
        """
        AWSDeadlineError.

        :param error:
        :return:
        """

        return isinstance(error, AWSDeadlineError)

    @staticmethod
    def unwrap(error: BaseException) -> BaseException:
        """
        The error itself.

        :param error:
        :return:
        """

        return error

    @staticmethod
    def is_retryable(error: BaseException) -> bool:
        """
        Throttling, the service's internal failures, network failures and timeouts.

        :param error:
        :return:
        """

        return getattr(error, "category", None) == "throttling" or getattr(error, "code", None) in RETRYABLE_CODES or \
            type(error).__name__ in RETRYABLE_ERROR_NAMES or isinstance(error, (ConnectionError, TimeoutError))

    @staticmethod
    def describe(error: BaseException) -> dict[str, Any]:
        """
        {"type" (the AWS error category or the class), "message" (sanitized), "message_masked", "code" (AWS)}.

        :param error:
        :return:
        """

        message = sanitize_message(str(error))
        ret: dict[str, Any] = {"type": getattr(error, "category", None) or type(error).__name__, "message": message,
                               "message_masked": mask_volatile(message)}
        if getattr(error, "code", None):
            ret["code"] = error.code  # type: ignore[attr-defined]
        return ret


@dataclasses.dataclass(frozen=True)
class LaneRead:
    """
    One AWS read of the capture checked in the aws lane.
    """

    check_id: str
    title: str
    permission: str
    read: Callable[[OpenSearchAWSClient], Any]
    missing_is_fine: bool = False


LANE_READS = (
    LaneRead("aws.domain_config", "DescribeDomainConfig", "es:DescribeDomainConfig", lambda client: client.get_domain_config()),
    LaneRead("aws.domain_health", "DescribeDomainHealth", "es:DescribeDomainHealth", lambda client: client.get_domain_health()),
    LaneRead("aws.domain_nodes", "DescribeDomainNodes", "es:DescribeDomainNodes", lambda client: client.list_domain_nodes()),
    LaneRead("aws.upgrade_history", "GetUpgradeHistory and GetUpgradeStatus", "es:GetUpgradeHistory, es:GetUpgradeStatus",
             lambda client: client.get_upgrade_history()),
    LaneRead("aws.change_progress", "DescribeDomainChangeProgress", "es:DescribeDomainChangeProgress", lambda client: client.get_change_progress()),
    LaneRead("aws.scheduled_actions", "ListScheduledActions", "es:ListScheduledActions", lambda client: client.list_scheduled_actions()),
    LaneRead("aws.compatible_versions", "GetCompatibleVersions", "es:GetCompatibleVersions", lambda client: client.get_compatible_versions()),
    LaneRead("aws.packages", "ListPackagesForDomain", "es:ListPackagesForDomain", lambda client: client.list_domain_packages()),
    LaneRead("aws.dry_run", "DescribeDryRunProgress", "es:DescribeDryRunProgress", lambda client: client.get_dry_run_progress(),
             missing_is_fine=True),
)


class OpenSearchAWSSnapshotProvider(OpenSearchAWSSnapshotDescriptor):
    """
    The AWS sections of an OpenSearch Service domain's snapshot.
    """

    def __init__(self, environment_api: Any, domain_name: str, region: str, configuration_name: str | None = None) -> None:
        """
        :param environment_api: the infrastructure_api EnvironmentAPI of the configuration (its AWS account)
        :param domain_name: the target's providers.aws.domain_name
        :param region: the domain's region (the target's providers.aws.region)
        :param configuration_name: the infrastructure_api configuration file name, for the messages
        """

        if not domain_name or not region:
            raise ValueError("The OpenSearch AWS provider needs the domain name and its region")
        self.environment_api = environment_api
        self.domain_name = domain_name
        self.region = region
        self.configuration_name = configuration_name

    @property
    def configuration_text(self) -> str:
        """
        The configuration, for the messages.
        """

        return f"configuration {self.configuration_name}" if self.configuration_name else "the infrastructure_api configuration"

    def identity(self) -> Identity:
        """
        The domain: its region and name.

        :return:
        """

        return Identity(server_key=f"aws-opensearch://{self.region}/{self.domain_name}", server_host=f"{self.domain_name} ({self.region})",
                        server_url="")

    @staticmethod
    def make_options(**raw: Any) -> OpenSearchAWSSnapshotOptions:
        """
        OpenSearchAWSSnapshotOptions from arguments or a manifest (unknown keys ignored).

        :param raw:
        :return:
        """

        return OpenSearchAWSSnapshotOptions.from_dict(raw)  # type: ignore[return-value]

    @staticmethod
    def error_classifier() -> OpenSearchAWSErrorClassifier:
        """
        The AWS errors.

        :return:
        """

        return OpenSearchAWSErrorClassifier()

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> OpenSearchAWSClient:
        """
        A client of the domain with the run's deadline (the request timeout is botocore's: the environment's clients are
        shared).

        :param timeout:
        :param deadline:
        :param clock:
        :param budget:
        :return:
        """

        del timeout, budget
        return OpenSearchAWSClient(self.environment_api, self.domain_name, self.region, deadline=deadline,
                                   clock=clock.monotonic if clock is not None else None)

    # ---- preflight ----

    def preflight_checks(self, options: OpenSearchAWSSnapshotOptions) -> list[PreflightCheck]:
        """
        Gate: the credentials (GetCallerIdentity), then the domain exists and is Active with no change in progress
        (DescribeDomain). aws lane: every other read of the capture, and one GetMetricData.

        :param options:
        :return:
        """

        fix = f"Grant {{permission}} to the identity of {self.configuration_text}: {POLICY_HINT}"
        checks = [PreflightCheck(GATE_IDENTITY_CHECK, area="aws", lane="gate", stage="gate", title="AWS credentials (GetCallerIdentity)",
                                 run=self.check_identity, permission="sts:GetCallerIdentity (allowed to every identity)",
                                 fix=f"Configure AWS credentials for {self.configuration_text} (environment, profile or role)"),
                  PreflightCheck(GATE_DOMAIN_CHECK, area="aws", lane="gate", stage="gate", title=f"Domain {self.domain_name} is Active (DescribeDomain)",
                                 run=self.check_domain, permission="es:DescribeDomain", fix=fix.format(permission="es:DescribeDomain"))]
        for read in LANE_READS:
            checks.append(PreflightCheck(read.check_id, area="aws", lane="aws", title=read.title, run=self.lane_check(read),
                                         permission=read.permission, fix=fix.format(permission=read.permission)))
        checks.append(PreflightCheck("aws.metrics", area="aws", lane="aws", title="CloudWatch GetMetricData (AWS/ES)",
                                     run=lambda ctx: self.check_metrics(ctx, options), permission="cloudwatch:GetMetricData",
                                     fix=fix.format(permission="cloudwatch:GetMetricData")))
        return checks

    def preflight_client(self, ctx: Any) -> OpenSearchAWSClient:
        """
        A client for one check, without a deadline (the preflight runner times the checks).
        """

        return self.configure_client(float(getattr(ctx.options, "request_timeout_seconds", 60)), None, ctx.clock)

    def failure(self, error: BaseException, request: str, permission: str) -> PreflightResult:
        """
        A failed check from an AWS error, with what to do about it.
        """

        code = getattr(error, "code", None)
        message = sanitize_message(str(error))
        if code in CREDENTIAL_CODES:
            return PreflightResult.failed(f"AWS rejected the credentials of {self.configuration_text} ({code}): {message}", request=request)
        if getattr(error, "category", None) == "access_denied":
            return PreflightResult.failed(f"The identity of {self.configuration_text} may not call {permission} ({code}): {message}", request=request)
        if getattr(error, "category", None) is None and not code:
            return PreflightResult.failed(f"Could not reach the AWS API in {self.region}: {type(error).__name__}: {message}", request=request)
        return PreflightResult.failed(f"{request} failed: {message}", request=request)

    def check_identity(self, ctx: Any) -> PreflightResult:
        """
        Gate: the credentials work.
        """

        try:
            caller = self.preflight_client(ctx).caller_identity()
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            return self.failure(error_inst, "sts GetCallerIdentity", "sts:GetCallerIdentity")
        return PreflightResult.passed({"identity": mask_identity(caller.get("Arn")), "account_id": caller.get("Account")})

    def check_domain(self, ctx: Any) -> PreflightResult:
        """
        Gate: the domain exists, is Active, and no change or upgrade is being applied.
        """

        request = f"es DescribeDomain {self.domain_name} ({self.region})"
        try:
            status = self.preflight_client(ctx).describe_domain()
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            if getattr(error_inst, "category", None) == "not_found":
                return PreflightResult.failed(f"Domain {self.domain_name} was not found in {self.region}: check providers.aws.domain_name and "
                                              f"region of the target", request=request)
            return self.failure(error_inst, request, "es:DescribeDomain")
        data = {"domain_name": self.domain_name, "region": self.region, "arn": status.get("ARN"), "account_id": client_id_of(status),
                "engine_version": status.get("EngineVersion"),
                "service_software_version": (status.get("ServiceSoftwareOptions") or {}).get("CurrentVersion"),
                "endpoint": status.get("Endpoint"), "endpoints": status.get("Endpoints"), "endpoint_v2": status.get("EndpointV2"),
                "custom_endpoint": (status.get("DomainEndpointOptions") or {}).get("CustomEndpoint")
                if (status.get("DomainEndpointOptions") or {}).get("CustomEndpointEnabled") else None,
                "domain_processing_status": status.get("DomainProcessingStatus"), "processing": status.get("Processing"),
                "upgrade_processing": status.get("UpgradeProcessing")}
        if status.get("Deleted") or status.get("Created") is False:
            return PreflightResult.failed(f"Domain {self.domain_name} is {'being deleted' if status.get('Deleted') else 'still being created'}",
                                          request=request)
        changing = [flag for flag in ("Processing", "UpgradeProcessing") if status.get(flag) is True]
        if status.get("DomainProcessingStatus") not in (None, "Active") or changing:
            state = status.get("DomainProcessingStatus") or ", ".join(changing)
            return PreflightResult.failed(f"Domain {self.domain_name} is {state}: a change is being applied. Snapshot it when it is Active again "
                                          f"(infrastructure_api_opensearch_get_change_progress shows the progress)", request=request)
        return PreflightResult.passed(data)

    def lane_check(self, read: LaneRead) -> Callable[[Any], PreflightResult]:
        """
        The aws lane check of one read.
        """

        def run(ctx: Any) -> PreflightResult:
            request = f"{read.title} {self.domain_name} ({self.region})"
            try:
                read.read(self.preflight_client(ctx))
            except Exception as error_inst:  # pylint: disable= broad-exception-caught
                category = getattr(error_inst, "category", None)
                if read.missing_is_fine and category in ("not_found", "invalid_request"):
                    return PreflightResult.passed(message=f"none: {sanitize_message(str(error_inst))}")
                if category == "not_found":
                    return PreflightResult.not_available(sanitize_message(str(error_inst)), request=request)
                return self.failure(error_inst, request, read.permission)
            return PreflightResult.passed()

        return run

    def check_metrics(self, ctx: Any, options: OpenSearchAWSSnapshotOptions) -> PreflightResult:
        """
        aws lane: one GetMetricData (Nodes over the last period); a warning when the domain has no datapoint.
        """

        request = f"cloudwatch GetMetricData AWS/ES Nodes {self.domain_name} ({self.region})"
        gate = (getattr(ctx, "results", None) or {}).get(GATE_DOMAIN_CHECK)
        client_id = (getattr(gate, "data", None) or {}).get("account_id") or ""
        end, period = ctx.clock.now(), options.metrics_period_seconds
        try:
            result = self.preflight_client(ctx).get_domain_metrics(end - datetime.timedelta(seconds=max(3600, 2 * period)), end, presets=(), metrics=["Nodes:Minimum"],
                                                                   period=period, client_id=client_id)
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            return self.failure(error_inst, request, "cloudwatch:GetMetricData")
        if result.get("NoData"):
            return PreflightResult.warning(f"AWS/ES Nodes has no datapoints for {self.domain_name} in the last hour: the domain publishes no "
                                           f"metrics to this account and region, or the dimensions differ; the metrics will not be compared")
        return PreflightResult.passed()

    def preflight_record(self, report: Any) -> dict[str, Any]:
        """
        The domain facts of the gate, the masked identity, the outcome of every AWS check and the warnings.

        :param report:
        :return:
        """

        results = report.results
        identity = results.get(GATE_IDENTITY_CHECK)
        domain = results.get(GATE_DOMAIN_CHECK)
        aws_ids = [GATE_IDENTITY_CHECK, GATE_DOMAIN_CHECK, *(read.check_id for read in LANE_READS), "aws.metrics"]
        return {"identity": (identity.data if identity else {}).get("identity"), "domain": dict(domain.data) if domain else {},
                "outcomes": {check_id: results[check_id].outcome for check_id in aws_ids if check_id in results},
                "warnings": [f"[{check_id}] {results[check_id].message}" for check_id in aws_ids
                             if check_id in results and results[check_id].outcome == "warning"]}

    def manifest_fields(self, options: OpenSearchAWSSnapshotOptions, baseline: dict[str, Any] | None, preflight: dict[str, Any]) -> dict[str, Any]:
        """
        The aws block (domain, region, account, versions, endpoint) and the package version.

        :param options:
        :param baseline:
        :param preflight: preflight_record
        :return:
        """

        del options, baseline
        domain = preflight.get("domain") or {}
        return {"aws": {"domain_name": self.domain_name, "region": self.region, "account_id": domain.get("account_id"), "arn": domain.get("arn"),
                        "engine_version": domain.get("engine_version"), "service_software_version": domain.get("service_software_version"),
                        "endpoint": domain.get("endpoint"), "identity": preflight.get("identity")},
                self.tool_version_key: PACKAGE_VERSION, "warnings": list(preflight.get("warnings") or [])}

    # ---- capture ----

    def capture_phases(self, ctx: Any) -> list[Phase]:
        """
        domain, then cloudwatch.

        :param ctx:
        :return:
        """

        return OpenSearchAWSCapture(ctx).phases()

    def capture_progress(self, ctx: Any) -> None:
        """
        The totals per item type.

        :param ctx:
        :return:
        """

        OpenSearchAWSCapture(ctx).progress()

    def finish_capture(self, ctx: Any) -> None:
        """
        The captured versions, the items not captured, the metrics without datapoints.

        :param ctx:
        :return:
        """

        OpenSearchAWSCapture(ctx).finish()
