"""
The OpenSearch REST snapshot provider (horey.snapshot_contract's provider protocols): sections 2 cluster, 3 indices,
4 ISM and jobs, 5 alerting, 6 security, 7 Dashboards, 8 data fingerprints, 9 live check and 10 backups of an OpenSearch
cluster, read through a read-only OpensearchAPI. The OpenSearch composite of horey.snapshot_api joins it with the AWS
provider of horey.infrastructure_api.

    OpenSearchSnapshotDescriptor  the offline hooks: compare, health, version
    OpenSearchSnapshotProvider    the live hooks of one OpensearchAPI: options, client, preflight, manifest, capture
"""

import copy
import dataclasses
import threading
from typing import Any

import requests

from horey.opensearch_api import __version__
from horey.opensearch_api.opensearch_api import OpensearchAPI, OpensearchAPIError, OpensearchDeadlineError, OpensearchReadOnlyError
from horey.opensearch_api.snapshot_compare import OpenSearchComparison
from horey.opensearch_api.snapshot_data import OpenSearchDataCapture
from horey.opensearch_api.snapshot_findings import CATEGORIES, FINDING_SETTINGS, REPORT_PROFILE
from horey.opensearch_api.snapshot_health import OpenSearchHealth
from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.snapshot_preflight import OpenSearchPreflight, preflight_record
from horey.opensearch_api.snapshot_rules import parse_opensearch_version
from horey.snapshot_contract import CONTRACT_VERSION
from horey.snapshot_contract.model import Area, CompareOptionsBase, Identity, Phase, PreflightCheck, StorageSettings
from horey.snapshot_contract.sanitize import mask_volatile, sanitize_message

FORMAT_VERSION = "1.0.0"
ROOT_ENVIRONMENT_VARIABLE = "HOREY_OPENSEARCH_SNAPSHOTS_DIR"
# At most the contract's DEFAULT_RETENTION_LIMIT snapshots per cluster (endpoint), incomplete ones included.
STORAGE_SETTINGS = StorageSettings(product="opensearch", environment_variable=ROOT_ENVIRONMENT_VARIABLE, version_block="opensearch",
                                   version_field="version", server_label="OpenSearch cluster")
RETRYABLE_STATUS_CODES = (429, 500, 502, 503, 504)


def error_info(error: BaseException) -> dict[str, Any]:
    """
    A structured error for an item file: type, the message without secrets, a masked copy for comparisons and the HTTP
    status code.

    :param error:
    :return: {"type", "message", "message_masked", "status_code" (HTTP errors)}
    """

    status_code = None
    if isinstance(error, OpensearchAPIError):
        status_code = error.status_code
        error_type, message = "http_error", f"HTTP {error.status_code} from {error.method} {error.request_path}: {error.body_excerpt}"
    elif isinstance(error, requests.Timeout):
        error_type, message = "timeout", f"OpenSearch did not answer in time: {error}"
    elif isinstance(error, requests.ConnectionError):
        error_type, message = "connection_error", f"Could not connect to OpenSearch: {error}"
    elif isinstance(error, OpensearchReadOnlyError):
        error_type, message = "read_only_refused", str(error)
    else:
        error_type, message = type(error).__name__, str(error)
    message = sanitize_message(message)
    ret: dict[str, Any] = {"type": error_type, "message": message, "message_masked": mask_volatile(message)}
    if status_code is not None:
        ret["status_code"] = status_code
    return ret


class OpenSearchErrorClassifier:
    """
    How the engine treats OpensearchAPI's errors: the deadline error is a budget stop; timeouts, connection errors,
    429 and 5xx are retried (by the engine: the run's client does not retry itself).
    """

    @staticmethod
    def is_budget_stop(error: BaseException) -> bool:
        """
        OpensearchDeadlineError.

        :param error:
        :return:
        """

        return isinstance(error, OpensearchDeadlineError)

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
        Timeouts, connection errors, 429 and 5xx.

        :param error:
        :return:
        """

        return isinstance(error, (requests.Timeout, requests.ConnectionError)) or (isinstance(error, OpensearchAPIError) and
                                                                                   error.status_code in RETRYABLE_STATUS_CODES)

    @staticmethod
    def describe(error: BaseException) -> dict[str, Any]:
        """
        error_info.

        :param error:
        :return:
        """

        return error_info(error)


@dataclasses.dataclass
class OpenSearchCompareOptions(CompareOptionsBase):
    """
    cold_cache_hours: a latency regression within this many hours after the nodes were replaced (an upgrade) is
    environment_change.
    """

    cold_cache_hours: float = 6


class OpenSearchSnapshotDescriptor:
    """
    The OpenSearch REST sections, statically.
    """

    name = "opensearch_rest"
    contract_version = CONTRACT_VERSION
    format_version = FORMAT_VERSION
    tool_label = "horey.opensearch_api"
    tool_version_key = "horey_opensearch_api_version"
    storage_settings = STORAGE_SETTINGS
    finding_settings = FINDING_SETTINGS
    categories = CATEGORIES
    report_profile = REPORT_PROFILE
    local_preflight = True

    @staticmethod
    def make_compare_options(**raw: Any) -> OpenSearchCompareOptions:
        """
        OpenSearchCompareOptions from arguments (unknown keys ignored).

        :param raw:
        :return:
        """

        names = {field.name for field in dataclasses.fields(OpenSearchCompareOptions)}
        return OpenSearchCompareOptions(**{key: value for key, value in raw.items() if key in names})

    @staticmethod
    def compare_areas(ctx: Any) -> list[Area]:
        """
        The REST areas of one comparison.

        :param ctx:
        :return:
        """

        return OpenSearchComparison(ctx).areas()

    @staticmethod
    def compare_summary(view: Any) -> dict[str, Any]:
        """
        The OpenSearch version and distribution of a side.

        :param view:
        :return:
        """

        opensearch = view.manifest.get("opensearch") or {}
        return {"opensearch_version": opensearch.get("version"), "distribution": opensearch.get("distribution")}

    @staticmethod
    def health_checks(ctx: Any) -> None:
        """
        The problems one snapshot shows and the risks of upgrading to the target version.

        :param ctx:
        :return:
        """

        OpenSearchHealth(ctx).run()

    @staticmethod
    def version_of(manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        """
        The OpenSearch version a snapshot was taken of.

        :param manifest:
        :return:
        """

        return parse_opensearch_version((manifest.get("opensearch") or {}).get("version"))


OPENSEARCH_DESCRIPTOR = OpenSearchSnapshotDescriptor()


class OpenSearchSnapshotProvider(OpenSearchSnapshotDescriptor):
    """
    The OpenSearch REST provider of one OpensearchAPI (one configuration).
    """

    def __init__(self, opensearch_api: OpensearchAPI, configuration_name: str | None = None) -> None:
        """
        :param opensearch_api: the HTTP client; it is copied per run, never changed
        :param configuration_name: the opensearch_api configuration file name, for the messages
        """

        self.opensearch_api = opensearch_api
        self.configuration_name = configuration_name

    @property
    def configuration_text(self) -> str:
        """
        The configuration, for the messages.
        """

        return f"configuration {self.configuration_name}" if self.configuration_name else "the opensearch_api configuration"

    def identity(self) -> Identity:
        """
        The cluster's endpoint.

        :return:
        """

        return Identity.from_address(self.opensearch_api.configuration.server_address)

    @staticmethod
    def make_options(**raw: Any) -> OpenSearchSnapshotOptions:
        """
        OpenSearchSnapshotOptions from arguments or a manifest (unknown keys ignored).

        :param raw:
        :return:
        """

        return OpenSearchSnapshotOptions.from_dict(raw)  # type: ignore[return-value]

    @staticmethod
    def error_classifier() -> OpenSearchErrorClassifier:
        """
        OpensearchAPI's errors.

        :return:
        """

        return OpenSearchErrorClassifier()

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> OpensearchAPI:
        """
        A read-only copy of the client with its own timeout, deadline, clock and counters; it does not retry (the
        engine retries and counts the attempts).

        :param timeout:
        :param deadline:
        :param clock:
        :param budget:
        :return:
        """

        del budget
        api = copy.copy(self.opensearch_api)
        api.read_only = True
        api.request_timeout = timeout
        api.deadline = deadline
        api.clock = clock.monotonic
        api.sleep = clock.sleep
        api.retry_attempts = 1
        api.counters_lock = threading.Lock()
        api.requests_total = api.requests_in_flight = api.max_in_flight = 0
        return api

    def preflight_checks(self, options: OpenSearchSnapshotOptions) -> list[PreflightCheck]:
        """
        The gate (connection, credentials, version) and one REST lane check per route the capture reads.

        :param options:
        :return:
        """

        return OpenSearchPreflight(self, options).checks()

    @staticmethod
    def preflight_record(report: Any) -> dict[str, Any]:
        """
        The cluster, the server's time, the outcome of every check, the routes not available, the warnings.

        :param report:
        :return:
        """

        return preflight_record(report)

    def manifest_fields(self, options: OpenSearchSnapshotOptions, baseline: dict[str, Any] | None, preflight: dict[str, Any]) -> dict[str, Any]:
        """
        The OpenSearch keys of a new manifest.

        :param options:
        :param baseline:
        :param preflight:
        :return:
        """

        del options, baseline
        cluster = preflight.get("cluster") or {}
        return {"opensearch": {key: cluster.get(key) for key in ("version", "distribution", "cluster_name", "cluster_uuid", "lucene_version")},
                self.tool_version_key: __version__, "plan": {}, "warnings": list(preflight.get("warnings") or [])}

    def capture_phases(self, ctx: Any) -> list[Phase]:
        """
        The sections of one call, in order.

        :param ctx:
        :return:
        """

        return OpenSearchDataCapture(ctx).phases()

    def capture_progress(self, ctx: Any) -> None:
        """
        The totals per item type.

        :param ctx:
        :return:
        """

        OpenSearchDataCapture(ctx).progress()

    def finish_capture(self, ctx: Any) -> None:
        """
        The items not captured and the routes the cluster does not have.

        :param ctx:
        :return:
        """

        OpenSearchDataCapture(ctx).finish()
