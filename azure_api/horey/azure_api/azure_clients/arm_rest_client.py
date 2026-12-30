"""
Azure Resource Manager REST client: read-only calls of the services horey.azure_api has no SDK dependency for -
Azure Monitor metrics, Activity Log, Resource Health, Service Health, Log Analytics queries and DNS zones.
Authenticates with the current account's service principal, as the SDK clients do.

"""

import datetime
import time

import requests

from horey.azure_api.azure_clients.azure_client import AzureClient


class ArmRestClient:
    """
    Main class.
    """

    MANAGEMENT_URL = "https://management.azure.com"
    MANAGEMENT_SCOPE = "https://management.azure.com/.default"
    LOG_ANALYTICS_URL = "https://api.loganalytics.io"
    LOG_ANALYTICS_SCOPE = "https://api.loganalytics.io/.default"

    METRICS_API_VERSION = "2018-01-01"
    ACTIVITY_LOG_API_VERSION = "2015-04-01"
    RESOURCE_HEALTH_API_VERSION = "2022-10-01"
    PRIVATE_DNS_API_VERSION = "2020-06-01"
    DNS_API_VERSION = "2018-05-01"

    def __init__(self):
        self._credential = None
        self._tokens = {}

    @property
    def subscription_id(self):
        """
        The current account's subscription.

        :return:
        """

        return AzureClient.get_connection_step().subscription_id

    def get_token(self, scope):
        """
        Bearer token, cached until 5 minutes before expiry.

        :param scope:
        :return:
        """

        token = self._tokens.get(scope)
        if token is None or token.expires_on - 300 < time.time():
            if self._credential is None:
                self._credential = AzureClient.get_credential()
            token = self._credential.get_token(scope)
            self._tokens[scope] = token
        return token.token

    def request(self, method, url, params=None, json_body=None, scope=None):
        """
        Authenticated request.

        :param method:
        :param url:
        :param params:
        :param json_body:
        :param scope:
        :return: response JSON.
        """

        headers = {"Authorization": f"Bearer {self.get_token(scope or self.MANAGEMENT_SCOPE)}"}
        response = requests.request(method, url, params=params, json=json_body, headers=headers, timeout=120)
        if response.status_code not in [200, 201]:
            raise RuntimeError(f"{method} {response.url} returned {response.status_code}: {response.text}")
        return response.json()

    def get(self, path, api_version, params=None, max_items=None):
        """
        ARM GET, following nextLink.

        :param path: e.g. "/subscriptions/{id}/providers/..."
        :param api_version:
        :param params:
        :param max_items: stop paging when that many "value" items were collected.
        :return: response JSON. Paged responses - the merged "value" list.
        """

        response = self.request("GET", f"{self.MANAGEMENT_URL}{path}",
                                params={"api-version": api_version, **(params or {})})
        if "value" not in response or not isinstance(response["value"], list):
            return response

        values = response["value"]
        next_link = response.get("nextLink")
        while next_link and (max_items is None or len(values) < max_items):
            response = self.request("GET", next_link)
            values += response.get("value", [])
            next_link = response.get("nextLink")
        return values[:max_items] if max_items is not None else values

    @staticmethod
    def get_timespan(start_time=None, end_time=None, default_hours=1):
        """
        ISO 8601 start and end. Default: the last default_hours hours.

        :param start_time: ISO 8601 string or None.
        :param end_time: ISO 8601 string or None.
        :param default_hours:
        :return: (start, end)
        """

        end_time = end_time or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if start_time is None:
            end = datetime.datetime.fromisoformat(end_time.replace("Z", "+00:00"))
            start_time = (end - datetime.timedelta(hours=default_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return start_time, end_time

    def get_metrics(self, resource_id, metric_names, start_time=None, end_time=None, interval="PT5M",
                    aggregation="Average,Maximum", metric_filter=None, metric_namespace=None):
        """
        Azure Monitor metrics of a resource.

        :param resource_id:
        :param metric_names: up to 20, e.g. ["VM Uncached IOPS Consumed Percentage", "Disk Read Operations/Sec"]
        :param start_time: ISO 8601, default 1 hour ago.
        :param end_time: ISO 8601, default now.
        :param interval: ISO 8601 duration, e.g. PT1M, PT5M, PT1H.
        :param aggregation: comma separated: Average, Maximum, Minimum, Total, Count.
        :param metric_filter: dimensions $filter, e.g. "LUN eq '*'" to split per data disk.
        :param metric_namespace:
        :return: response JSON, metrics in "value".
        """

        start_time, end_time = self.get_timespan(start_time, end_time)
        params = {"metricnames": ",".join(metric_names), "timespan": f"{start_time}/{end_time}",
                  "interval": interval, "aggregation": aggregation}
        if metric_filter:
            params["$filter"] = metric_filter
        if metric_namespace:
            params["metricnamespace"] = metric_namespace
        response = self.request("GET", f"{self.MANAGEMENT_URL}{resource_id}/providers/Microsoft.Insights/metrics",
                                params={"api-version": self.METRICS_API_VERSION, **params})
        return response

    def get_metric_definitions(self, resource_id):
        """
        Metrics the resource exposes: name, unit, aggregations, dimensions.

        :param resource_id:
        :return: list of dicts.
        """

        return self.get(f"{resource_id}/providers/Microsoft.Insights/metricDefinitions",
                        self.METRICS_API_VERSION)

    def get_activity_log(self, start_time=None, end_time=None, resource_id=None, resource_group_name=None,
                         max_items=200):
        """
        Activity Log (control plane) events of the subscription, newest first.

        :param start_time: ISO 8601, default 24 hours ago. Max 90 days back.
        :param end_time: ISO 8601, default now.
        :param resource_id: filter by resource.
        :param resource_group_name: filter by resource group, ignored with resource_id.
        :param max_items:
        :return: list of event dicts.
        """

        start_time, end_time = self.get_timespan(start_time, end_time, default_hours=24)
        event_filter = f"eventTimestamp ge '{start_time}' and eventTimestamp le '{end_time}'"
        if resource_id:
            event_filter += f" and resourceUri eq '{resource_id}'"
        elif resource_group_name:
            event_filter += f" and resourceGroupName eq '{resource_group_name}'"
        return self.get(f"/subscriptions/{self.subscription_id}/providers/Microsoft.Insights/eventtypes/management/values",
                        self.ACTIVITY_LOG_API_VERSION, params={"$filter": event_filter}, max_items=max_items)

    def get_resource_health(self, resource_id, history=False):
        """
        Resource Health availability status of a resource: Available / Unavailable / Degraded / Unknown,
        with the reason, e.g. platform maintenance or host failure.

        :param resource_id:
        :param history: the status history (up to 30 days) instead of the current status.
        :return: dict, or list of dicts with history.
        """

        path = f"{resource_id}/providers/Microsoft.ResourceHealth/availabilityStatuses"
        if not history:
            path += "/current"
        return self.get(path, self.RESOURCE_HEALTH_API_VERSION)

    def get_service_health_events(self, query_start_time=None, event_filter=None):
        """
        Service Health events of the subscription: service issues, planned maintenance, health advisories.

        :param query_start_time: ISO 8601 date, default 30 days ago.
        :param event_filter: OData $filter, e.g. "properties/eventType eq 'ServiceIssue'".
        :return: list of event dicts.
        """

        if query_start_time is None:
            query_start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)
        else:
            query_start = datetime.datetime.fromisoformat(query_start_time.replace("Z", "+00:00"))
        params = {"queryStartTime": query_start.strftime("%m/%d/%Y")}
        if event_filter:
            params["$filter"] = event_filter
        return self.get(f"/subscriptions/{self.subscription_id}/providers/Microsoft.ResourceHealth/events",
                        self.RESOURCE_HEALTH_API_VERSION, params=params)

    def query_log_analytics(self, workspace_id, query, timespan=None):
        """
        Run a KQL query against a Log Analytics workspace. Read only: the query endpoint only.

        :param workspace_id: the workspace (customer) id GUID, not the ARM resource id.
        :param query: KQL.
        :param timespan: ISO 8601 duration or interval, e.g. "PT1H" or "2026-01-01T00:00:00Z/2026-01-02T00:00:00Z".
        :return: {"tables": [{"name": ..., "columns": [...], "rows": [...]}]}
        """

        body = {"query": query}
        if timespan:
            body["timespan"] = timespan
        return self.request("POST", f"{self.LOG_ANALYTICS_URL}/v1/workspaces/{workspace_id}/query",
                            json_body=body, scope=self.LOG_ANALYTICS_SCOPE)

    def get_dns_zones(self, resource_group_name=None, private=True):
        """
        DNS zones.

        :param resource_group_name: None - the whole subscription.
        :param private: Private DNS zones, else public DNS zones.
        :return: list of dicts.
        """

        provider = "privateDnsZones" if private else "dnszones"
        api_version = self.PRIVATE_DNS_API_VERSION if private else self.DNS_API_VERSION
        path = f"/subscriptions/{self.subscription_id}"
        if resource_group_name:
            path += f"/resourceGroups/{resource_group_name}"
        return self.get(f"{path}/providers/Microsoft.Network/{provider}", api_version)

    def get_private_dns_zone_virtual_network_links(self, resource_group_name, zone_name):
        """
        Virtual networks linked to a private DNS zone.

        :param resource_group_name:
        :param zone_name:
        :return: list of dicts.
        """

        return self.get(f"/subscriptions/{self.subscription_id}/resourceGroups/{resource_group_name}/providers/"
                        f"Microsoft.Network/privateDnsZones/{zone_name}/virtualNetworkLinks",
                        self.PRIVATE_DNS_API_VERSION)

    def get_dns_records(self, resource_group_name, zone_name, private=True, max_items=1000):
        """
        Record sets of a DNS zone.

        :param resource_group_name:
        :param zone_name:
        :param private: Private DNS zone, else public DNS zone.
        :param max_items:
        :return: list of dicts.
        """

        if private:
            path = f"privateDnsZones/{zone_name}/ALL"
            api_version = self.PRIVATE_DNS_API_VERSION
        else:
            path = f"dnszones/{zone_name}/recordsets"
            api_version = self.DNS_API_VERSION
        return self.get(f"/subscriptions/{self.subscription_id}/resourceGroups/{resource_group_name}/providers/"
                        f"Microsoft.Network/{path}", api_version, max_items=max_items)
