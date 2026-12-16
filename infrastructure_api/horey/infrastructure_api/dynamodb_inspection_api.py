"""
Read-only inspection of DynamoDB table metadata: schema, capacity, indexes, streams, TTL, backups, limits.
Never items: no Scan, Query, GetItem, BatchGetItem or PartiQL.
"""

from typing import Any

from horey.infrastructure_api.inspection_api import InspectionAPI


class DynamoDBInspectionAPI(InspectionAPI):
    """
    DynamoDB tables metadata.
    """

    AWS_OPERATIONS = {
        "dynamodb": {"list_tables": "dynamodb:ListTables",
                     "describe_table": "dynamodb:DescribeTable",
                     "describe_continuous_backups": "dynamodb:DescribeContinuousBackups",
                     "describe_time_to_live": "dynamodb:DescribeTimeToLive",
                     "list_backups": "dynamodb:ListBackups",
                     "describe_limits": "dynamodb:DescribeLimits"},
    }

    def list_tables(self, name_contains: str = "", limit: int | None = None) -> tuple[list[str], bool]:
        """
        Table names.
        """

        return self.take(self.aws_api.dynamodb_client.yield_list_tables_raw(self.region),
                         self.clamp_limit(limit, default=100), predicate=lambda name: self.contains(name, name_contains))

    def describe_table(self, table_name: str) -> dict[str, Any]:
        """
        Table with "TimeToLive" and "ContinuousBackups" (point-in-time recovery).
        """

        table = self.aws_api.dynamodb_client.describe_table_raw(self.region, {"TableName": table_name})["Table"]
        table["TimeToLive"] = self.describe_time_to_live(table_name)
        table["ContinuousBackups"] = self.describe_continuous_backups(table_name)
        return table

    def describe_continuous_backups(self, table_name: str) -> dict[str, Any]:
        """
        Continuous backups and point-in-time recovery status.
        """

        return self.aws_api.dynamodb_client.describe_continuous_backups_raw(
            self.region, {"TableName": table_name}).get("ContinuousBackupsDescription", {})

    def describe_time_to_live(self, table_name: str) -> dict[str, Any]:
        """
        TTL status and attribute.
        """

        return self.aws_api.dynamodb_client.describe_time_to_live_raw(
            self.region, {"TableName": table_name}).get("TimeToLiveDescription", {})

    def list_backups(self, table_name: str = "", limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        On-demand and AWS Backup backups, of a table or all.
        """

        request = {"TableName": table_name} if table_name else {}
        return self.take(self.aws_api.dynamodb_client.yield_list_backups_raw(self.region, request),
                         self.clamp_limit(limit))

    def describe_limits(self) -> dict[str, Any]:
        """
        Account and table capacity quotas of the region.
        """

        return self.aws_api.dynamodb_client.describe_limits_raw(self.region)
