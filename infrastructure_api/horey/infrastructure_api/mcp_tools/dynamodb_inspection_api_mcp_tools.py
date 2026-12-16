"""
MCP tools of horey.infrastructure_api DynamoDBInspectionAPI: read-only DynamoDB table metadata. Never items.
"""

from typing import Any

from horey.infrastructure_api.dynamodb_inspection_api import DynamoDBInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


class DynamoDBInspectionAPIMCPTools(BaseMCPTools):
    """
    DynamoDBInspectionAPI tools.
    """

    def dynamodb(self, configuration_name: str | None) -> DynamoDBInspectionAPI:
        """
        DynamoDBInspectionAPI of the configuration environment.
        """

        return DynamoDBInspectionAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def dynamodb_list_tables(name_contains: str = "", limit: int = 100,
                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the DynamoDB table names of the environment region. name_contains: case-insensitive substring.
            limit: 1-500; truncated: more exist.
            """
            names, truncated = self.dynamodb(configuration_name).list_tables(name_contains=name_contains, limit=limit)
            return page(names, truncated)

        @self.registry.tool(read_only=True)
        def dynamodb_describe_table(table_name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe a DynamoDB table (metadata only, never items): status, key schema, attribute definitions, billing
            mode and provisioned/on-demand throughput, GSIs/LSIs (keys, projection, status, capacity), approximate item
            count and size, stream, TTL, point-in-time recovery, deletion protection, table class, global table
            replicas, encryption. For throttling use cloudwatch_get_metric_data (namespace AWS/DynamoDB,
            ThrottledRequests, ConsumedReadCapacityUnits...).
            """
            return to_snake(self.dynamodb(configuration_name).describe_table(table_name))

        @self.registry.tool(read_only=True)
        def dynamodb_describe_continuous_backups(table_name: str,
                                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe a DynamoDB table's continuous backups: status and point-in-time recovery status with the earliest
            and latest restorable times.
            """
            return to_snake(self.dynamodb(configuration_name).describe_continuous_backups(table_name))

        @self.registry.tool(read_only=True)
        def dynamodb_describe_time_to_live(table_name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe a DynamoDB table's TTL: status (ENABLED, DISABLED...) and attribute name.
            """
            return to_snake(self.dynamodb(configuration_name).describe_time_to_live(table_name))

        @self.registry.tool(read_only=True)
        def dynamodb_list_backups(table_name: str = "", limit: int = 50,
                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            List DynamoDB backups (on-demand and AWS Backup) of a table, or all: name, ARN, status, type, size,
            creation and expiry time. limit: 1-500; truncated: more exist.
            """
            backups, truncated = self.dynamodb(configuration_name).list_backups(table_name=table_name, limit=limit)
            return page(to_snake(backups), truncated)

        @self.registry.tool(read_only=True)
        def dynamodb_describe_limits(configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe the DynamoDB capacity quotas of the region: account and per-table max read/write capacity units.
            """
            return to_snake(self.dynamodb(configuration_name).describe_limits())
