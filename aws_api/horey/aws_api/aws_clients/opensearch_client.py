"""
AWS OpenSearch Service client: the boto3 "opensearch" client (API version 2021-01-01), read-only domain inspection.

ElasticsearchClient (boto3 "es", the legacy API) provisions domains; this client only reads. boto3 has no paginators
for these operations: the yield_*_raw methods follow NextToken (Boto3Client.yield_items_raw).
"""

from collections.abc import Iterator
from typing import Any

from horey.aws_api.aws_clients.boto3_client import Boto3Client
from horey.aws_api.base_entities.region import Region


class OpensearchClient(Boto3Client):
    """
    OpenSearch Service domains: status, configuration, configuration change progress, engine upgrades, health, nodes,
    maintenance actions, scheduled actions, Auto-Tune, versions. Returns the raw boto3 dicts, there are no entity
    classes. Errors are raised at once as AWSAPIError (e.g. ResourceNotFoundException - not_found).
    """

    # DescribeDomains accepts at most 5 domain names per request: an AWS limit the service model does not declare.
    DESCRIBE_DOMAINS_MAX_NAMES = 5

    def __init__(self, aws_account=None):
        client_name = "opensearch"
        super().__init__(client_name, aws_account=aws_account)

    def yield_list_domain_names_raw(self, region: Region,
                                    filters_req: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """
        ListDomainNames "DomainNames" items ({"DomainName", "EngineType"}): all the domains of the region, one page.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListDomainNames request: EngineType "OpenSearch" or "Elasticsearch", none - both
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_domain_names, "DomainNames",
                                        filters_req=filters_req)

    def describe_domains_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        DescribeDomains response without ResponseMetadata: "DomainStatusList".
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDomains request: DomainNames, at most DESCRIBE_DOMAINS_MAX_NAMES
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).describe_domains, filters_req=filters_req)

    def describe_domain_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        DescribeDomain response without ResponseMetadata: "DomainStatus".
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDomain request: DomainName
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).describe_domain, filters_req=filters_req)

    def describe_domain_config_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        DescribeDomainConfig response without ResponseMetadata: "DomainConfig", every option with its "Status".
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDomainConfig request: DomainName
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).describe_domain_config, filters_req=filters_req)

    def describe_domain_change_progress_raw(self, region: Region,
                                            filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        DescribeDomainChangeProgress response without ResponseMetadata: "ChangeProgressStatus".
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDomainChangeProgress request: DomainName, ChangeId (none - the latest change)
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).describe_domain_change_progress,
                             filters_req=filters_req)

    def yield_get_upgrade_history_raw(self, region: Region,
                                      filters_req: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """
        GetUpgradeHistory "UpgradeHistories" items (AWS keeps the last 10 upgrades), page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetUpgradeHistory request: DomainName, MaxResults
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).get_upgrade_history,
                                        "UpgradeHistories", filters_req=filters_req)

    def get_upgrade_status_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        GetUpgradeStatus response without ResponseMetadata: the last upgrade or upgrade eligibility check.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetUpgradeStatus request: DomainName
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_upgrade_status, filters_req=filters_req)

    def describe_domain_health_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        DescribeDomainHealth response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDomainHealth request: DomainName
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).describe_domain_health, filters_req=filters_req)

    def describe_domain_nodes_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        DescribeDomainNodes response without ResponseMetadata: "DomainNodesStatusList".
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDomainNodes request: DomainName
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).describe_domain_nodes, filters_req=filters_req)

    def yield_list_scheduled_actions_raw(self, region: Region,
                                         filters_req: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """
        ListScheduledActions "ScheduledActions" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListScheduledActions request: DomainName, MaxResults
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_scheduled_actions,
                                        "ScheduledActions", filters_req=filters_req)

    def yield_list_domain_maintenances_raw(self, region: Region,
                                           filters_req: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """
        ListDomainMaintenances "DomainMaintenances" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListDomainMaintenances request: DomainName, Action, Status, MaxResults
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_domain_maintenances,
                                        "DomainMaintenances", filters_req=filters_req)

    def get_domain_maintenance_status_raw(self, region: Region,
                                          filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        GetDomainMaintenanceStatus response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetDomainMaintenanceStatus request: DomainName, MaintenanceId
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_domain_maintenance_status,
                             filters_req=filters_req)

    def describe_dry_run_progress_raw(self, region: Region,
                                      filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        DescribeDryRunProgress response without ResponseMetadata: "DryRunProgressStatus", "DryRunResults",
        "DryRunConfig" (with LoadDryRunConfig).
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDryRunProgress request: DomainName, DryRunId (none - the latest),
            LoadDryRunConfig
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).describe_dry_run_progress,
                             filters_req=filters_req)

    def yield_list_versions_raw(self, region: Region,
                                filters_req: dict[str, Any] | None = None) -> Iterator[str]:
        """
        ListVersions "Versions" items (e.g. "OpenSearch_2.11"), page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListVersions request: MaxResults
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_versions, "Versions",
                                        filters_req=filters_req)

    def get_compatible_versions_raw(self, region: Region,
                                    filters_req: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        GetCompatibleVersions response without ResponseMetadata: "CompatibleVersions".
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetCompatibleVersions request: DomainName (none - every source version)
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_compatible_versions, filters_req=filters_req)

    def yield_describe_domain_auto_tunes_raw(self, region: Region,
                                             filters_req: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """
        DescribeDomainAutoTunes "AutoTunes" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeDomainAutoTunes request: DomainName, MaxResults
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_domain_auto_tunes, "AutoTunes",
                                        filters_req=filters_req)

    def yield_list_packages_for_domain_raw(self, region: Region,
                                           filters_req: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """
        ListPackagesForDomain "DomainPackageDetailsList" items (the packages associated with a domain: dictionaries,
        plugins), page by page while iterated. Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListPackagesForDomain request: DomainName, MaxResults
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_packages_for_domain,
                                        "DomainPackageDetailsList", filters_req=filters_req)
