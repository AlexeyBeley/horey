"""
MCP tools of horey.infrastructure_api S3InspectionAPI: read-only S3 bucket configuration. Never objects or keys.
"""

import json
from typing import Any

from horey.infrastructure_api.mcp_tools.aws_format import page, tags_dict, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.s3_inspection_api import S3InspectionAPI


class S3InspectionAPIMCPTools(BaseMCPTools):
    """
    S3InspectionAPI tools.
    """

    def s3(self, configuration_name: str | None) -> S3InspectionAPI:
        """
        S3InspectionAPI of the configuration environment account.
        """

        return S3InspectionAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def s3_list_buckets(name_contains: str = "", limit: int = 100,
                            configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the S3 buckets of the account: name, creation date, region. Never objects.
            name_contains: case-insensitive substring. limit: 1-500; truncated: more exist.
            """
            buckets, truncated = self.s3(configuration_name).list_buckets(name_contains=name_contains, limit=limit)
            return page([{"name": bucket["Name"], "creation_date": to_snake(bucket.get("CreationDate")),
                          "region": bucket.get("BucketRegion")} for bucket in buckets], truncated)

        @self.registry.tool(read_only=True)
        def s3_get_bucket_config(bucket_name: str, sections: list[str] | None = None,
                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the configuration of an S3 bucket (never objects or keys), each section or "not_configured": policy
            (document), policy_status (is_public), public_access_block, acl_grants (grantee types and group URIs,
            permissions), encryption, versioning, lifecycle_rules, replication, notification_configuration, logging,
            tagging, location, cors, website, ownership_controls, object_lock_configuration.
            Use it for AccessDenied on a bucket, public exposure, missing events or replication.
            sections: a subset of the names above; default all.
            """
            result = self.s3(configuration_name).get_bucket_config(
                bucket_name, sections=None if sections is None else [section for section in sections
                                                                     if section != "location"])
            ret: dict[str, Any] = {"bucket_name": bucket_name, "location": result.pop("Region")}
            for section, value in result.items():
                if value == S3InspectionAPI.NOT_CONFIGURED:
                    ret[section] = value
                elif section == "policy":
                    ret[section] = json.loads(value) if value else value
                elif section == "tagging":
                    ret[section] = tags_dict(value)
                else:
                    ret[section] = to_snake(value)
            return ret
