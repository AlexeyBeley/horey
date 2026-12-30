"""
Read-only inspection of Secrets Manager secret metadata: never the values (no GetSecretValue).
"""

from typing import Any

from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.inspection_api import InspectionAPI


class SecretsInspectionAPI(InspectionAPI):
    """
    Secrets Manager secret metadata.
    """

    AWS_OPERATIONS = {
        "secretsmanager": {"describe_secret": "secretsmanager:DescribeSecret"},
    }

    def describe_secret(self, secret_name: str, region: str | Region | None = None) -> dict[str, Any]:
        """
        Secret metadata: dates (created, last changed, last accessed, last rotated, deleted), rotation, KMS key,
        version ids with their stages, replication, tags. Never the value.

        :param secret_name: name or ARN
        :param region: default - the environment region
        :return: DescribeSecret response
        """

        return self.aws_api.secretsmanager_client.describe_secret_raw(self.get_region(region),
                                                                      {"SecretId": secret_name})
