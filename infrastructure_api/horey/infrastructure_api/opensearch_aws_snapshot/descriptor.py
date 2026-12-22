"""
The OpenSearch AWS provider, statically (horey.snapshot_contract's SnapshotProviderDescriptor): everything offline -
compare, health, list, get, delete - without AWS credentials and without loading horey.aws_api.
"""

import dataclasses
from typing import Any

from horey.infrastructure_api import __version__ as PACKAGE_VERSION
from horey.infrastructure_api.opensearch_aws_snapshot.compare import OpenSearchAWSComparison, OpenSearchAWSCompareOptions
from horey.infrastructure_api.opensearch_aws_snapshot.findings import CATEGORIES, FINDING_SETTINGS, REPORT_PROFILE
from horey.infrastructure_api.opensearch_aws_snapshot.health import OpenSearchAWSHealth
from horey.infrastructure_api.opensearch_aws_snapshot.rules import engine_version
from horey.snapshot_contract import CONTRACT_VERSION
from horey.snapshot_contract.model import Area, StorageSettings

FORMAT_VERSION = "1.0.0"
# Used when the AWS provider runs alone; inside the OpenSearch composite of horey.snapshot_api the composite's storage
# applies.
ROOT_ENVIRONMENT_VARIABLE = "HOREY_OPENSEARCH_AWS_SNAPSHOTS_DIR"
STORAGE_SETTINGS = StorageSettings(product="opensearch_aws", environment_variable=ROOT_ENVIRONMENT_VARIABLE, version_block="aws",
                                   version_field="engine_version", server_label="OpenSearch Service domain")


class OpenSearchAWSSnapshotDescriptor:
    """
    Sections domain (1) and cloudwatch (11) of an OpenSearch Service domain snapshot.
    """

    name = "opensearch_aws"
    contract_version = CONTRACT_VERSION
    format_version = FORMAT_VERSION
    tool_label = "horey.infrastructure_api"
    tool_version_key = "horey_infrastructure_api_version"
    storage_settings = STORAGE_SETTINGS
    finding_settings = FINDING_SETTINGS
    categories = CATEGORIES
    report_profile = REPORT_PROFILE
    local_preflight = True

    @staticmethod
    def make_compare_options(**raw: Any) -> OpenSearchAWSCompareOptions:
        """
        OpenSearchAWSCompareOptions from arguments (unknown keys ignored).

        :param raw:
        :return:
        """

        names = {field.name for field in dataclasses.fields(OpenSearchAWSCompareOptions)}
        return OpenSearchAWSCompareOptions(**{key: value for key, value in raw.items() if key in names})

    @staticmethod
    def compare_areas(ctx: Any) -> list[Area]:
        """
        aws_domain, then aws_metrics.

        :param ctx:
        :return:
        """

        return OpenSearchAWSComparison(ctx).areas()

    @staticmethod
    def compare_summary(view: Any) -> dict[str, Any]:
        """
        The engine and service software versions of a side.

        :param view:
        :return:
        """

        aws = view.manifest.get("aws") or {}
        return {"engine_version": aws.get("engine_version"), "service_software_version": aws.get("service_software_version")}

    @staticmethod
    def health_checks(ctx: Any) -> None:
        """
        The domain's health and upgrade risks.

        :param ctx:
        :return:
        """

        OpenSearchAWSHealth(ctx).run()

    @staticmethod
    def version_of(manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        """
        The engine version a snapshot was taken of ("OpenSearch_3.9" -> (3, 9, 0)).

        :param manifest:
        :return:
        """

        parsed = engine_version((manifest.get("aws") or {}).get("engine_version"))
        return parsed[1] if parsed else None


OPENSEARCH_AWS_DESCRIPTOR = OpenSearchAWSSnapshotDescriptor()
