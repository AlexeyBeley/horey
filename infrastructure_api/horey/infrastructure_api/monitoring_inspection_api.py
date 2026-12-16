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
