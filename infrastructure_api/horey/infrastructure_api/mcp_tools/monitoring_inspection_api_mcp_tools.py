"""
MCP tools of horey.infrastructure_api MonitoringInspectionAPI: read-only CloudWatch metrics and SSM parameter
metadata (never values).
"""

from typing import Any

from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.mcp_tools.cloudwatch_api_mcp_tools import parse_time
from horey.infrastructure_api.monitoring_inspection_api import MonitoringInspectionAPI


class MonitoringInspectionAPIMCPTools(BaseMCPTools):
    """
    MonitoringInspectionAPI tools.
    """

    def monitoring(self, configuration_name: str | None) -> MonitoringInspectionAPI:
        """
        MonitoringInspectionAPI of the configuration environment.
        """

        return MonitoringInspectionAPI(self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def cloudwatch_list_metrics(namespace: str = "", metric_name: str = "",
                                    dimensions: dict[str, str] | None = None, limit: int = 50, region: str = "",
                                    configuration_name: str | None = None) -> dict[str, Any]:
            """
            List CloudWatch metrics with data in the last two weeks: namespace, metric name, dimensions.
            Use it to find the exact dimensions for cloudwatch_get_metric_data.
            namespace: e.g. AWS/ApplicationELB, AWS/ECS, AWS/DynamoDB, AWS/SES, AWS/ES. dimensions: {"name": "value"},
            "" - any value, e.g. {"ServiceName": "", "ClusterName": "cluster-horey"}. limit: 1-500; truncated: more exist.
            """
            metrics, truncated = self.monitoring(configuration_name).list_metrics(
                namespace=namespace, metric_name=metric_name, dimensions=dimensions, limit=limit, region=region)
            return page([{"namespace": metric.get("Namespace"), "metric_name": metric.get("MetricName"),
                          "dimensions": {item["Name"]: item["Value"] for item in metric.get("Dimensions", [])}}
                         for metric in metrics], truncated)

        @self.registry.tool(read_only=True)
        def cloudwatch_get_metric_data(namespace: str, metric_name: str, dimensions: dict[str, str] | None = None,
                                       stat: str = "Average", period: int = 300, start_time: str = "1h",
                                       end_time: str = "", region: str = "",
                                       configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get one CloudWatch metric's datapoints (timestamp, value), oldest first, at most 1440.
            Typical: AWS/ECS CPUUtilization / MemoryUtilization {ClusterName, ServiceName}; AWS/ApplicationELB
            HTTPCode_Target_5XX_Count, TargetResponseTime, UnHealthyHostCount {LoadBalancer: "app/<name>/<id>",
            TargetGroup: "targetgroup/<name>/<id>"}; AWS/DynamoDB ThrottledRequests {TableName, Operation};
            AWS/SES Reputation.BounceRate; AWS/ES (OpenSearch Service domains) ClusterStatus.green|yellow|red, Nodes,
            CPUUtilization, JVMMemoryPressure, FreeStorageSpace {DomainName, ClientId: <account id>} in the domain's
            region. Dimensions must match exactly (see cloudwatch_list_metrics).
            stat: Average, Sum, Minimum, Maximum, SampleCount, p99... period: seconds (60 multiples).
            start_time / end_time: durations before now (15m, 1h, 7d) or ISO 8601; end_time empty - now.
            """
            result = self.monitoring(configuration_name).get_metric_data(
                namespace, metric_name, dimensions, start_time=parse_time(start_time),
                end_time=parse_time(end_time) if end_time else parse_time("now"), stat=stat, period=period,
                region=region)
            return {"namespace": namespace, "metric_name": metric_name, "dimensions": dimensions or {}, "stat": stat,
                    "period": period, "status_code": result.get("StatusCode"),
                    "datapoints": [{"timestamp": to_snake(timestamp), "value": value}
                                   for timestamp, value in zip(result.get("Timestamps", []),
                                                               result.get("Values", []))],
                    "truncated": result["Truncated"], "messages": to_snake(result["Messages"])}

        @self.registry.tool(read_only=True)
        def ssm_list_parameter_metadata(name_prefix: str = "", limit: int = 50, region: str = "",
                                        configuration_name: str | None = None) -> dict[str, Any]:
            """
            List SSM Parameter Store parameters' metadata: name, type (String / StringList / SecureString), data type,
            version, tier, last modified date and user, description. NEVER values.
            name_prefix: e.g. "/app-horey/". limit: 1-500; truncated: more exist.
            """
            parameters, truncated = self.monitoring(configuration_name).list_parameter_metadata(
                name_prefix=name_prefix, limit=limit, region=region)
            return page([{"name": parameter.get("Name"), "type": parameter.get("Type"),
                          "data_type": parameter.get("DataType"), "version": parameter.get("Version"),
                          "tier": parameter.get("Tier"), "description": parameter.get("Description"),
                          "last_modified_date": to_snake(parameter.get("LastModifiedDate")),
                          "last_modified_user": parameter.get("LastModifiedUser")} for parameter in parameters],
                        truncated)
