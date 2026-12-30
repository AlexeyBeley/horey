"""
The AWS client of the OpenSearch AWS provider: one domain in one region, read through the inspection APIs of
horey.infrastructure_api (their AWS_OPERATIONS are the IAM policy), with the run's deadline checked before every call.
"""

import datetime
from typing import Any, Callable

from horey.infrastructure_api.iam_inspection_api import IAMInspectionAPI
from horey.infrastructure_api.monitoring_inspection_api import MonitoringInspectionAPI
from horey.infrastructure_api.opensearch_inspection_api import OpenSearchInspectionAPI


class AWSDeadlineError(TimeoutError):
    """
    The run's deadline does not leave time for another AWS call: the item waits for the next call (a budget stop).
    """


class OpenSearchAWSClient:
    """
    Reads of one OpenSearch Service domain. Every list is read whole (up to the inspection APIs' MAX_LIMIT).
    """

    # Time an AWS call needs at least: a call is not started when less is left before the deadline.
    MIN_CALL_SECONDS = 1.0

    def __init__(self, environment_api: Any, domain_name: str, region: str, deadline: float | None = None,
                 clock: Callable[[], float] | None = None) -> None:
        """
        :param environment_api: the infrastructure_api EnvironmentAPI (its AWS account; any region)
        :param domain_name:
        :param region: the domain's region
        :param deadline: monotonic seconds, None - none
        :param clock: the deadline's clock (monotonic seconds)
        """

        self.environment_api = environment_api
        self.domain_name = domain_name
        self.region = region
        self.deadline = deadline
        self.clock = clock
        self.calls = 0
        self.opensearch = OpenSearchInspectionAPI(environment_api)
        self.monitoring = MonitoringInspectionAPI(environment_api)
        self.iam = IAMInspectionAPI(environment_api)

    def call(self, function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """
        function(*args, **kwargs) unless the deadline is too close.

        :raises AWSDeadlineError:
        """

        if self.deadline is not None and self.clock is not None and self.clock() + self.MIN_CALL_SECONDS > self.deadline:
            raise AWSDeadlineError(f"no time left before the deadline to read the domain {self.domain_name}")
        self.calls += 1
        return function(*args, **kwargs)

    def caller_identity(self) -> dict[str, Any]:
        """
        GetCallerIdentity: Account, Arn, UserId.
        """

        return self.call(self.iam.get_caller_identity, region=self.region)

    def describe_domain(self) -> dict[str, Any]:
        """
        DescribeDomain DomainStatus (redacted).
        """

        return self.call(self.opensearch.describe_domain, self.domain_name, region=self.region)

    def get_domain_config(self) -> dict[str, Any]:
        """
        DescribeDomainConfig DomainConfig (redacted, the access policy as text).
        """

        return self.call(self.opensearch.get_domain_config, self.domain_name, region=self.region)["DomainConfig"]

    def get_domain_health(self) -> dict[str, Any]:
        """
        DescribeDomainHealth.
        """

        return self.call(self.opensearch.get_domain_health, self.domain_name, region=self.region)

    def list_domain_nodes(self) -> dict[str, Any]:
        """
        DescribeDomainNodes: {"Nodes", "Truncated", "Counts"}.
        """

        nodes, truncated, counts = self.call(self.opensearch.list_domain_nodes, self.domain_name,
                                             limit=OpenSearchInspectionAPI.MAX_LIMIT, region=self.region)
        return {"Nodes": nodes, "Truncated": truncated, "Counts": counts}

    def get_upgrade_history(self) -> dict[str, Any]:
        """
        GetUpgradeHistory and GetUpgradeStatus: {"UpgradeHistories", "Truncated", "CurrentUpgradeStatus"}.
        """

        upgrades, truncated, status = self.call(self.opensearch.get_upgrade_history, self.domain_name,
                                                limit=OpenSearchInspectionAPI.MAX_LIMIT, region=self.region)
        return {"UpgradeHistories": upgrades, "Truncated": truncated, "CurrentUpgradeStatus": status}

    def get_change_progress(self) -> dict[str, Any]:
        """
        DescribeDomainChangeProgress of the latest change.
        """

        return self.call(self.opensearch.get_change_progress, self.domain_name, region=self.region)

    def list_scheduled_actions(self) -> dict[str, Any]:
        """
        ListScheduledActions: {"ScheduledActions", "Truncated"}.
        """

        actions, truncated = self.call(self.opensearch.list_scheduled_actions, self.domain_name,
                                       limit=OpenSearchInspectionAPI.MAX_LIMIT, region=self.region)
        return {"ScheduledActions": actions, "Truncated": truncated}

    def get_compatible_versions(self) -> dict[str, Any]:
        """
        GetCompatibleVersions of the domain: {"CompatibleVersions": [{"SourceVersion", "TargetVersions"}]}.
        """

        return {"CompatibleVersions": self.call(self.opensearch.get_compatible_versions, domain_name=self.domain_name,
                                                region=self.region)}

    def list_domain_packages(self) -> dict[str, Any]:
        """
        ListPackagesForDomain: {"Packages", "Truncated"}.
        """

        packages, truncated = self.call(self.opensearch.list_domain_packages, self.domain_name,
                                        limit=OpenSearchInspectionAPI.MAX_LIMIT, region=self.region)
        return {"Packages": packages, "Truncated": truncated}

    def get_dry_run_progress(self) -> dict[str, Any]:
        """
        DescribeDryRunProgress of the latest dry run.
        """

        return self.call(self.opensearch.get_dry_run_progress, self.domain_name, region=self.region)

    def get_domain_metrics(self, start_time: datetime.datetime, end_time: datetime.datetime, **kwargs: Any) -> dict[str, Any]:
        """
        OpenSearchInspectionAPI.get_domain_metrics of the domain.

        :param start_time:
        :param end_time:
        :param kwargs: presets, metrics, period, client_id, include_datapoints
        :return:
        """

        return self.call(self.opensearch.get_domain_metrics, self.domain_name, start_time, end_time, region=self.region,
                         **kwargs)
