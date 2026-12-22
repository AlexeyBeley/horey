"""
The OpenSearch product of horey.snapshot_api: the composite of the REST provider (horey.opensearch_api) and the AWS
provider (horey.infrastructure_api) bound to a target (snapshot_api_opensearch_preflight / _create are registered by
register_tools). The provider packages are imported only when the product is used.

An OpenSearch target:

    {"product": "opensearch", "name": "target_horey",
     "providers": {"rest": {"configuration_name": "opensearch_api_configuration_horey.json"},
                   "aws": {"configuration_name": "infrastructure_api_configuration_horey.json", "domain_name": "domain-horey",
                           "region": "region-horey"}},
     "profile": {...}, "load": {"concurrency": 2, "request_timeout_seconds": 30, "data_window_days": 7},
     "thresholds": {"metrics": {"SearchLatency": {"relative": 1.0}}}, "suppressions": []}

The profile is the REST provider's SnapshotProfile; load sets the defaults of concurrency (at most 2), the request
timeout and the data window; thresholds.metrics overrides the AWS metric rules' thresholds in comparisons. The manifests
record the REST configuration name.
"""

import re
import threading
from typing import Any

from horey.infrastructure_api.snapshot_engine.runtime import Snapshotter

from horey.snapshot_api.config import TargetConfigurationError
from horey.snapshot_api.output import preflight_output, snapshot_output
from horey.snapshot_api.products import Product

REST_KEYS = ("configuration_name",)
AWS_KEYS = ("configuration_name", "domain_name", "region")
LOAD_LIMITS = {"concurrency": (1, 2), "request_timeout_seconds": (1, 120), "data_window_days": (1, 31)}
REGION_REGEX = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
MCP_MAX_RUNTIME_RANGE = (10, 600)
KINDS = ("engine_upgrade", "service_software_update", "configuration_change")


class OpenSearchProduct(Product):
    """
    OpenSearch: the REST provider and the AWS provider of a target.
    """

    name = "opensearch"
    provider_key = "rest"

    def __init__(self) -> None:
        super().__init__()
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()

    def load(self) -> Any:
        """
        The composite descriptor.

        :return:
        """

        from horey.snapshot_api.opensearch_composite import composite_descriptor  # pylint: disable= import-outside-toplevel
        return composite_descriptor()

    def validate_target(self, target: Any) -> None:
        """
        providers.rest and providers.aws, the profile, the load limits, the metric thresholds; every problem listed.

        :param target:
        :return:
        """

        from horey.opensearch_api.snapshot_options import SnapshotProfile  # pylint: disable= import-outside-toplevel
        problems = []
        for key, required in (("rest", REST_KEYS), ("aws", AWS_KEYS)):
            try:
                target.provider(key, required)
            except TargetConfigurationError as error_inst:
                problems.append(str(error_inst).split(": ", 1)[-1])
        unknown = sorted(set(target.providers) - {"rest", "aws"})
        if unknown:
            problems.append(f"unknown providers {unknown}")
        region = (target.providers.get("aws") or {}).get("region")
        if region and not REGION_REGEX.fullmatch(str(region)):
            problems.append(f"providers.aws.region must be an AWS region name, got {region!r}")
        try:
            SnapshotProfile.from_dict(target.profile)
        except (ValueError, TypeError) as error_inst:
            problems.append(f"profile: {error_inst}")
        for key, value in target.load.items():
            limits = LOAD_LIMITS.get(key)
            if limits is None:
                problems.append(f"unknown load key {key!r} (known: {', '.join(LOAD_LIMITS)})")
            elif not isinstance(value, (int, float)) or isinstance(value, bool) or not limits[0] <= value <= limits[1]:
                problems.append(f"load.{key} must be between {limits[0]} and {limits[1]}, got {value!r}")
        metrics = target.thresholds.get("metrics", {})
        unknown_thresholds = sorted(set(target.thresholds) - {"metrics"})
        if unknown_thresholds or not isinstance(metrics, dict) or not all(isinstance(value, dict) for value in metrics.values()):
            problems.append("thresholds must be {\"metrics\": {\"<metric name>\": {\"relative\": number, \"absolute\": number}}}")
        if problems:
            raise TargetConfigurationError(f"Target configuration {target.file_name} is invalid: " + "; ".join(problems))

    def client(self, path: str, build: Any) -> Any:
        """
        One client per configuration file.
        """

        with self._lock:
            if path not in self._clients:
                self._clients[path] = build(path)
            return self._clients[path]

    @staticmethod
    def opensearch_api(path: str) -> Any:
        """
        The OpensearchAPI of a configuration file.
        """

        from horey.opensearch_api.opensearch_api import OpensearchAPI  # pylint: disable= import-outside-toplevel
        from horey.opensearch_api.opensearch_api_configuration_policy import OpensearchAPIConfigurationPolicy  # pylint: disable= import-outside-toplevel
        configuration = OpensearchAPIConfigurationPolicy()
        configuration.configuration_file_full_path = path
        configuration.init_from_file()
        return OpensearchAPI(configuration, read_only=True)

    @staticmethod
    def environment_api(path: str) -> Any:
        """
        The infrastructure_api EnvironmentAPI of a configuration file (its AWS account).
        """

        from horey.infrastructure_api.environment_api_configuration_policy import EnvironmentAPIConfigurationPolicy  # pylint: disable= import-outside-toplevel
        from horey.infrastructure_api.infrastructure_api import InfrastructureAPI  # pylint: disable= import-outside-toplevel
        configuration = EnvironmentAPIConfigurationPolicy()
        configuration.configuration_file_full_path = path
        configuration.init_from_file()
        return InfrastructureAPI.get_isolated_environment_api(configuration, path.rsplit("/", 1)[-1])

    def make_provider(self, target: Any, resolver: Any) -> tuple[Any, str]:
        """
        The composite of a target's REST and AWS configurations.

        :param target:
        :param resolver:
        :return: (provider, the REST configuration name)
        """

        from horey.infrastructure_api.opensearch_aws_snapshot.provider import OpenSearchAWSSnapshotProvider  # pylint: disable= import-outside-toplevel
        from horey.opensearch_api.snapshot_provider import OpenSearchSnapshotProvider  # pylint: disable= import-outside-toplevel
        from horey.snapshot_api.opensearch_composite import OpenSearchCompositeProvider  # pylint: disable= import-outside-toplevel
        rest, aws = target.provider("rest", REST_KEYS), target.provider("aws", AWS_KEYS)
        rest_provider = OpenSearchSnapshotProvider(self.client(resolver.provider_file(target, "rest"), self.opensearch_api), rest["configuration_name"])
        aws_provider = OpenSearchAWSSnapshotProvider(self.client(resolver.provider_file(target, "aws"), self.environment_api), aws["domain_name"],
                                                     aws["region"], aws["configuration_name"])
        return OpenSearchCompositeProvider(rest_provider, aws_provider), rest["configuration_name"]

    @staticmethod
    def target_values(target: Any) -> dict[str, Any]:
        """
        The options a target sets: its load limits and its profile.

        :param target:
        :return:
        """

        return {**target.load, "profile": dict(target.profile)}

    def compare_options(self, target: Any = None) -> Any:
        """
        The compare options with the target's suppressions and metric thresholds.

        :param target:
        :return:
        """

        if target is None:
            return self.descriptor.make_compare_options()
        return self.descriptor.make_compare_options(suppressions=list(target.suppressions), metric_thresholds=dict(target.thresholds.get("metrics") or {}))

    def create(self, api: Any, label: str, values: dict[str, Any], baseline_snapshot_id: str = "", snapshot_id: str = "",  # pylint: disable= too-many-arguments, too-many-positional-arguments
               configuration_name: str | None = None, **snapshotter_arguments: Any) -> tuple[Any, Any, str]:
        """
        Create or continue a snapshot of a target: the target's load and profile under the call's values.

        :param api:
        :param label:
        :param values:
        :param baseline_snapshot_id:
        :param snapshot_id:
        :param configuration_name:
        :param snapshotter_arguments:
        :return: (snapshot, storage, the target file name)
        """

        storage = api.storage(self)
        if snapshot_id and not configuration_name:
            configuration_name = self.target_for_manifest(storage.load_manifest(snapshot_id), api.resolver)
        target = api.target(configuration_name, self.name)
        provider, recorded_name = api.provider(target)
        snapshotter = Snapshotter(provider, storage, configuration_name=recorded_name, **snapshotter_arguments)
        options = provider.make_options(**{**self.target_values(target), **{key: value for key, value in values.items() if value is not None}})
        snapshot = snapshotter.create(label, options, baseline_id=baseline_snapshot_id or None, snapshot_id=snapshot_id or None)
        return snapshot, storage, target.file_name

    def preflight(self, api: Any, values: dict[str, Any], baseline_snapshot_id: str = "", configuration_name: str | None = None,
                  **snapshotter_arguments: Any) -> tuple[Any, str]:
        """
        The preflight of a target, nothing written.

        :param api:
        :param values:
        :param baseline_snapshot_id:
        :param configuration_name:
        :param snapshotter_arguments:
        :return: (the PreflightReport, the target file name)
        """

        storage = api.storage(self)
        target = api.target(configuration_name, self.name)
        provider, recorded_name = api.provider(target)
        snapshotter = Snapshotter(provider, storage, configuration_name=recorded_name, **snapshotter_arguments)
        options = provider.make_options(**{**self.target_values(target), **{key: value for key, value in values.items() if value is not None}})
        baseline = storage.load_manifest(baseline_snapshot_id) if baseline_snapshot_id else None
        return snapshotter.check_preflight(options, baseline), target.file_name

    def register_tools(self, registry: Any, api: Any) -> None:
        """
        snapshot_api_opensearch_preflight (read-only) and snapshot_api_opensearch_create.

        :param registry:
        :param api:
        :return:
        """

        product = self

        @registry.tool(name="opensearch_preflight", read_only=True)
        def opensearch_preflight(baseline_snapshot_id: str = "", target_version: str = "", kind: str = "engine_upgrade", data_window_days: int = 0,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                                 index_include: list[str] | None = None, index_exclude: list[str] | None = None,
                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            Check, without writing anything, that an OpenSearch snapshot of a target can be taken: every access the capture
            needs is tried with a minimal request, in parallel, and ALL failures are listed. Gate first (alone when it
            fails): the REST endpoint (connection, credentials, version), AWS credentials and the domain (Active, no
            change in progress), and that both name one cluster (endpoint, engine version). Then the REST lane (cluster,
            indices, data indices and the profile's fields, ISM, alerting with a monitor dry run, notifications, security
            API, Dashboards, snapshots; at most 2 requests at once), the AWS lane (domain configuration, health, nodes,
            upgrades, scheduled actions, compatible versions, packages, dry runs, one CloudWatch read) and the local lane
            (storage, an incomplete snapshot, retention, the baseline, options, clock skew). Run it days before the
            upgrade and again right before the before snapshot. Returns status (passed / preflight_failed), failures
            (each with its request, HTTP status, message, the permission it needs and a fix), not_available routes (not
            blocking: a plugin not installed), warnings (e.g. a metric without datapoints) and counts.
            baseline_snapshot_id: before an after snapshot - checks the baseline and flags checks that passed in it and
            fail now. target_version / kind / data_window_days / index_include / index_exclude: as in
            snapshot_api_opensearch_create. configuration_name: an OpenSearch target from snapshot_api_list_configurations
            (default: the only one).
            """
            values = {"target_version": target_version or None, "kind": kind, "data_window_days": data_window_days or None,
                      "index_include": index_include or None, "index_exclude": index_exclude or None}
            report, target_name = product.preflight(api, values, baseline_snapshot_id, configuration_name)
            return preflight_output(report, product.name, target_name)

        @registry.tool(name="opensearch_create", read_only=False, destructive=True, idempotent=False)
        def opensearch_create(label: str, baseline_snapshot_id: str = "", snapshot_id: str = "", target_version: str = "",  # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
                              kind: str = "engine_upgrade", anchor: str = "", index_include: list[str] | None = None,
                              index_exclude: list[str] | None = None, data_window_days: int = 0, concurrency: int = 0, include_data: bool = True,
                              max_runtime_seconds: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Snapshot an OpenSearch cluster (Amazon OpenSearch Service domain) before and after an upgrade, to find what
            changed. Never changes OpenSearch or AWS; writes files on the MCP host only. SAFETY on a production cluster:
            at most 2 requests in flight per endpoint (whatever the number of calls), one shard request per node per
            search, a pause after each search, the data fingerprints limited to data_window_days (default 7) before the
            anchor, backing off on HTTP 429 or slow searches, and the data sections stop when the cluster is not green
            or has pending tasks. Run snapshot_api_opensearch_preflight first. Workflow:
            1. Before: snapshot_api_opensearch_create(label="before-upgrade", target_version="3.9"). While status is
               "incomplete", call it again with next_call's arguments (the snapshot_id) until "complete"; each call
               returns within max_runtime_seconds (10 to 600, default 50). Then snapshot_api_health shows the problems
               that exist already and the upgrade risks (e.g. indices too old for the target version).
            2. Upgrade the domain.
            3. After: snapshot_api_opensearch_create(label="after-upgrade", baseline_snapshot_id=<the before id>), again
               until complete: it replays the before snapshot - the same anchor, windows, data indices and monitor
               windows - and adds a live check of the last minutes.
            4. snapshot_api_compare(before_snapshot_id, after_snapshot_id): verdict PASS / WARN / FAIL with findings
               (classified: regression, unknown, environment_change, expected_upgrade_change...).
            Captured: the domain (configuration, access policy summary, health, nodes, upgrades, packages) and CloudWatch
            metrics; cluster (health, settings, nodes, plugins, shards, tasks); indices (settings, mappings, aliases,
            stats, templates, data streams); ISM; alerting (monitors, dry runs at the anchor, alerts, notification
            channels with secrets hashed); security (roles, mappings, users without hashes); Dashboards saved objects;
            snapshots; data fingerprints per index and day (counts, the profile's field values, job ids).
            target_version (e.g. "3.9") and kind (engine_upgrade, service_software_update, configuration_change): what
            the comparison expects to change. anchor: ISO 8601 or epoch ms, default an hour ago rounded to 5 minutes.
            index_include / index_exclude: data index patterns (default: the target profile's). concurrency: 1 or 2
            (default the target's). include_data: false - metadata only. Only 3 snapshots per cluster are kept; an
            incomplete one must be continued (snapshot_id) or deleted (snapshot_api_delete) first. configuration_name:
            an OpenSearch target from snapshot_api_list_configurations (default: the snapshot's own, or the only one).
            Returns snapshot_id, status, progress, counts, next_call (when incomplete), deleted_by_retention, the first
            errors, a health summary when complete.
            """
            if not isinstance(max_runtime_seconds, int) or not MCP_MAX_RUNTIME_RANGE[0] <= max_runtime_seconds <= MCP_MAX_RUNTIME_RANGE[1]:
                raise ValueError(f"max_runtime_seconds must be between {MCP_MAX_RUNTIME_RANGE[0]} and {MCP_MAX_RUNTIME_RANGE[1]}, got {max_runtime_seconds!r}")
            if concurrency not in (0, 1, 2):
                raise ValueError(f"concurrency must be 1 or 2 (0: the target's), got {concurrency!r}")
            values = {"target_version": target_version or None, "kind": kind, "anchor": anchor or None, "index_include": index_include or None,
                      "index_exclude": index_exclude or None, "data_window_days": data_window_days or None, "concurrency": concurrency or None,
                      "include_data": include_data, "max_runtime_seconds": max_runtime_seconds}
            snapshot, storage, target_name = product.create(api, label, values, baseline_snapshot_id, snapshot_id, configuration_name)
            return snapshot_output(snapshot, storage, product.name, target_name)

    @staticmethod
    def add_option_arguments(parser: Any) -> None:
        """
        The OpenSearch options shared by the CLI's preflight and create (an option another product added already is
        reused).

        :param parser:
        :return:
        """

        def add(flag: str, **kwargs: Any) -> None:
            if flag not in parser._option_string_actions:
                parser.add_argument(flag, **kwargs)

        add("--target-version", dest="target_version")
        add("--kind", dest="kind", choices=KINDS)
        add("--data-window-days", dest="data_window_days", type=int)
        add("--index-include", dest="index_include", action="append")
        add("--index-exclude", dest="index_exclude", action="append")

    def cli_arguments(self, parser: Any) -> None:
        """
        The CLI create options of OpenSearch.

        :param parser:
        :return:
        """

        self.add_option_arguments(parser)
        if "--concurrency" not in parser._option_string_actions:
            parser.add_argument("--concurrency", type=int, choices=(1, 2))
        if "--no-data" not in parser._option_string_actions:
            parser.add_argument("--no-data", action="store_false", dest="include_data")

    def cli_preflight_arguments(self, parser: Any) -> None:
        """
        The CLI preflight options of OpenSearch.

        :param parser:
        :return:
        """

        self.add_option_arguments(parser)

    @staticmethod
    def cli_options(arguments: Any) -> dict[str, Any]:
        """
        The OpenSearch options of parsed CLI arguments (None: the target's or the default).

        :param arguments:
        :return:
        """

        values = {key: getattr(arguments, key, None) for key in ("target_version", "kind", "data_window_days", "index_include", "index_exclude", "concurrency")}
        if getattr(arguments, "include_data", None) is False:
            values["include_data"] = False
        return {key: value for key, value in values.items() if value is not None}
