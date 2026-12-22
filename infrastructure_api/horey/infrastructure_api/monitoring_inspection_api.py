"""
Read-only inspection of CloudWatch metrics and SSM Parameter Store metadata (names, types, versions - never values).
"""

import datetime
from typing import Any

from horey.infrastructure_api.inspection_api import InspectionAPI


class MonitoringInspectionAPI(InspectionAPI):
    """
    CloudWatch metrics and SSM parameter metadata.
    """

    AWS_OPERATIONS = {
        "cloudwatch": {"list_metrics": "cloudwatch:ListMetrics",
                       "get_metric_data": "cloudwatch:GetMetricData"},
        "ssm": {"describe_parameters": "ssm:DescribeParameters"},
    }

    MAX_DATAPOINTS = 1440
    # GetMetricData: at most 500 queries per request; pages followed while NextToken (bounded).
    MAX_METRIC_QUERIES = 500
    MAX_METRIC_PAGES = 20

    @staticmethod
    def dimensions_list(dimensions: dict[str, str] | None) -> list[dict[str, str]]:
        """
        {"LoadBalancer": "app/alb-horey/1"} -> [{"Name": "LoadBalancer", "Value": "app/alb-horey/1"}].
        """

        return [{"Name": name, "Value": value} for name, value in (dimensions or {}).items()]

    # pylint: disable= too-many-arguments
    def list_metrics(self, namespace: str = "", metric_name: str = "", dimensions: dict[str, str] | None = None,
                     limit: int | None = None, region: str = "") -> tuple[list[dict[str, Any]], bool]:
        """
        Metrics with data in the last two weeks.

        :param dimensions: {name: value}; empty value - any value of the dimension
        """

        request: dict[str, Any] = {}
        if namespace:
            request["Namespace"] = namespace
        if metric_name:
            request["MetricName"] = metric_name
        if dimensions:
            request["Dimensions"] = [{"Name": name, **({"Value": value} if value else {})}
                                     for name, value in dimensions.items()]
        return self.take(self.aws_api.cloud_watch_client.yield_list_metrics_raw(self.get_region(region), request),
                         self.clamp_limit(limit))

    def get_metric_data(self, namespace: str, metric_name: str, dimensions: dict[str, str] | None, *,
                        start_time: datetime.datetime, end_time: datetime.datetime, stat: str = "Average",
                        period: int = 300, region: str = "") -> dict[str, Any]:
        """
        One metric's datapoints, oldest first, at most MAX_DATAPOINTS.

        :return: GetMetricData MetricDataResults[0] with "Truncated"
        """

        query = {"Id": "m1", "ReturnData": True,
                 "MetricStat": {"Metric": {"Namespace": namespace, "MetricName": metric_name,
                                           "Dimensions": self.dimensions_list(dimensions)},
                                "Period": period, "Stat": stat}}
        response = self.aws_api.cloud_watch_client.get_metric_data_page_raw(
            self.get_region(region), {"MetricDataQueries": [query], "StartTime": start_time, "EndTime": end_time,
                                      "ScanBy": "TimestampAscending", "MaxDatapoints": self.MAX_DATAPOINTS})
        result = (response.get("MetricDataResults") or [{}])[0]
        result["Truncated"] = bool(response.get("NextToken")) or result.get("StatusCode") == "PartialData"
        result["Messages"] = response.get("Messages", []) + result.get("Messages", [])
        return result

    def get_metrics_data(self, queries: list[dict[str, Any]], *, start_time: datetime.datetime,
                         end_time: datetime.datetime, region: str = "") -> dict[str, Any]:
        """
        Several metrics in one GetMetricData request, its pages followed (at most MAX_METRIC_PAGES).

        :param queries: [{"Id": "m0" (^[a-z][a-zA-Z0-9_]*$), "Namespace", "MetricName", "Dimensions": {name: value},
            "Stat", "Period"}], at most MAX_METRIC_QUERIES
        :return: {"Results": {id: {"Label", "StatusCode", "Timestamps", "Values"} oldest first}, "Messages",
            "Truncated": pages were left or a result is PartialData}
        """

        if not queries or len(queries) > self.MAX_METRIC_QUERIES:
            raise ValueError(f"Between 1 and {self.MAX_METRIC_QUERIES} metric queries expected, received {len(queries)}")
        request: dict[str, Any] = {
            "MetricDataQueries": [{"Id": query["Id"], "ReturnData": True,
                                   "MetricStat": {"Metric": {"Namespace": query["Namespace"],
                                                             "MetricName": query["MetricName"],
                                                             "Dimensions": self.dimensions_list(query.get("Dimensions"))},
                                                  "Period": query["Period"], "Stat": query["Stat"]}}
                                  for query in queries],
            "StartTime": start_time, "EndTime": end_time, "ScanBy": "TimestampAscending"}
        results: dict[str, dict[str, Any]] = {query["Id"]: {"Label": query["MetricName"], "StatusCode": None,
                                                            "Timestamps": [], "Values": []} for query in queries}
        messages: list[Any] = []
        truncated = False
        for page_number in range(self.MAX_METRIC_PAGES):
            response = self.aws_api.cloud_watch_client.get_metric_data_page_raw(self.get_region(region), request)
            messages += response.get("Messages") or []
            for result in response.get("MetricDataResults") or []:
                merged = results.setdefault(result["Id"], {"Label": result.get("Label"), "StatusCode": None,
                                                           "Timestamps": [], "Values": []})
                merged["Label"] = result.get("Label") or merged["Label"]
                merged["StatusCode"] = result.get("StatusCode")
                merged["Timestamps"] += result.get("Timestamps") or []
                merged["Values"] += result.get("Values") or []
                messages += result.get("Messages") or []
            if not response.get("NextToken"):
                break
            request["NextToken"] = response["NextToken"]
            truncated = page_number == self.MAX_METRIC_PAGES - 1
        truncated = truncated or any(result["StatusCode"] == "PartialData" for result in results.values())
        return {"Results": results, "Messages": messages, "Truncated": truncated}

    @staticmethod
    def datapoints_summary(timestamps: list[datetime.datetime], values: list[float]) -> dict[str, Any]:
        """
        Summary statistics of a metric's datapoints (values of its statistic per period, oldest first).

        :return: {"Datapoints", "Minimum", "Maximum", "Average", "Last", "FirstTimestamp", "LastTimestamp"}, the
            statistics None without datapoints
        """

        if not values:
            return {"Datapoints": 0, "Minimum": None, "Maximum": None, "Average": None, "Last": None,
                    "FirstTimestamp": None, "LastTimestamp": None}
        pairs = sorted(zip(timestamps, values), key=lambda pair: pair[0])
        return {"Datapoints": len(values), "Minimum": min(values), "Maximum": max(values),
                "Average": sum(values) / len(values), "Last": pairs[-1][1], "FirstTimestamp": pairs[0][0],
                "LastTimestamp": pairs[-1][0]}

    def list_parameter_metadata(self, name_prefix: str = "", limit: int | None = None,
                                region: str = "") -> tuple[list[dict[str, Any]], bool]:
        """
        SSM parameters' metadata (DescribeParameters never returns values).
        """

        request: dict[str, Any] = {}
        if name_prefix:
            request["ParameterFilters"] = [{"Key": "Name", "Option": "BeginsWith", "Values": [name_prefix]}]
        return self.take(self.aws_api.ssm_client.yield_describe_parameters_raw(self.get_region(region), request),
                         self.clamp_limit(limit))
