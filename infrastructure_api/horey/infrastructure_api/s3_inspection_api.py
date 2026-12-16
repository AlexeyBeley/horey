"""
Read-only inspection of S3 bucket configuration. Never objects: no ListObjects, GetObject, HeadObject or presigned URLs.
"""

from typing import Any

from horey.aws_api.aws_clients.read_only_client import AWSReadOnlyError
from horey.infrastructure_api.inspection_api import InspectionAPI


class S3InspectionAPI(InspectionAPI):
    """
    Buckets and their configuration sections.
    """

    AWS_OPERATIONS = {
        "s3": {"list_buckets": "s3:ListAllMyBuckets",
               "get_bucket_location": "s3:GetBucketLocation",
               "get_bucket_policy": "s3:GetBucketPolicy",
               "get_bucket_policy_status": "s3:GetBucketPolicyStatus",
               "get_public_access_block": "s3:GetBucketPublicAccessBlock",
               "get_bucket_acl": "s3:GetBucketAcl",
               "get_bucket_encryption": "s3:GetEncryptionConfiguration",
               "get_bucket_versioning": "s3:GetBucketVersioning",
               "get_bucket_lifecycle_configuration": "s3:GetLifecycleConfiguration",
               "get_bucket_replication": "s3:GetReplicationConfiguration",
               "get_bucket_notification_configuration": "s3:GetBucketNotification",
               "get_bucket_logging": "s3:GetBucketLogging",
               "get_bucket_tagging": "s3:GetBucketTagging",
               "get_bucket_cors": "s3:GetBucketCORS",
               "get_bucket_website": "s3:GetBucketWebsite",
               "get_bucket_ownership_controls": "s3:GetBucketOwnershipControls",
               "get_object_lock_configuration": "s3:GetBucketObjectLockConfiguration"},
    }

    # section name: (operation, response key or None for the whole response)
    SECTIONS = {"policy": ("get_bucket_policy", "Policy"),
                "policy_status": ("get_bucket_policy_status", "PolicyStatus"),
                "public_access_block": ("get_public_access_block", "PublicAccessBlockConfiguration"),
                "acl_grants": ("get_bucket_acl", "Grants"),
                "encryption": ("get_bucket_encryption", "ServerSideEncryptionConfiguration"),
                "versioning": ("get_bucket_versioning", None),
                "lifecycle_rules": ("get_bucket_lifecycle_configuration", "Rules"),
                "replication": ("get_bucket_replication", "ReplicationConfiguration"),
                "notification_configuration": ("get_bucket_notification_configuration", None),
                "logging": ("get_bucket_logging", "LoggingEnabled"),
                "tagging": ("get_bucket_tagging", "TagSet"),
                "cors": ("get_bucket_cors", "CORSRules"),
                "website": ("get_bucket_website", None),
                "ownership_controls": ("get_bucket_ownership_controls", "OwnershipControls"),
                "object_lock_configuration": ("get_object_lock_configuration", "ObjectLockConfiguration")}

    NOT_CONFIGURED = "not_configured"

    def list_buckets(self, name_contains: str = "", limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Buckets of the account (name, creation date, region).
        """

        return self.take("s3", "list_buckets", "Buckets", self.clamp_limit(limit, default=100),
                         predicate=lambda bucket: self.contains(bucket["Name"], name_contains))

    def get_bucket_region(self, bucket_name: str) -> str:
        """
        The bucket region (raises NoSuchBucket).
        """

        location = self.call("s3", "get_bucket_location", Bucket=bucket_name).get("LocationConstraint")
        return {None: "us-east-1", "": "us-east-1", "EU": "eu-west-1"}.get(location, location)

    def get_bucket_config(self, bucket_name: str, sections: list[str] | None = None) -> dict[str, Any]:
        """
        Configuration sections of a bucket, called in the bucket region. A section AWS reports as missing
        (NoSuchBucketPolicy, NoSuchLifecycleConfiguration, ...NotFoundError) is NOT_CONFIGURED.

        :param sections: SECTIONS keys, None - all, [] - only the region
        :return: {"Region": region, section: value or NOT_CONFIGURED}
        """

        unknown = sorted(set(sections or []) - set(self.SECTIONS))
        if unknown:
            raise ValueError(f"Unknown sections {unknown}, known: {sorted(self.SECTIONS)}")
        region = self.get_bucket_region(bucket_name)
        ret: dict[str, Any] = {"Region": region}
        for section in list(self.SECTIONS) if sections is None else sections:
            operation, key = self.SECTIONS[section]
            try:
                response = self.call("s3", operation, region=region, Bucket=bucket_name)
            except AWSReadOnlyError as error_inst:
                if error_inst.is_not_found and error_inst.code != "NoSuchBucket":
                    ret[section] = self.NOT_CONFIGURED
                    continue
                raise
            ret[section] = response.get(key) if key else response
            if section == "acl_grants":
                ret[section] = [{"grantee_type": (grant.get("Grantee") or {}).get("Type"),
                                 "grantee_uri": (grant.get("Grantee") or {}).get("URI"),
                                 "permission": grant.get("Permission")} for grant in ret[section] or []]
        return ret
