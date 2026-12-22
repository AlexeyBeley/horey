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
from horey.snapshot_api.products import Product

REST_KEYS = ("configuration_name",)
AWS_KEYS = ("configuration_name", "domain_name", "region")
LOAD_LIMITS = {"concurrency": (1, 2), "request_timeout_seconds": (1, 120), "data_window_days": (1, 31)}
REGION_REGEX = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")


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
