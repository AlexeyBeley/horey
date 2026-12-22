"""
Read-only inspection of IAM, STS authorization messages and the Resource Groups Tagging API.
CloudTrail: see cloudtrail_api. No credential reports, access key secrets or login profiles.
"""

import json
from typing import Any

from horey.infrastructure_api.inspection_api import InspectionAPI


class IAMInspectionAPI(InspectionAPI):
    """
    IAM roles and policies, policy simulation, resources by tag.
    """

    AWS_OPERATIONS = {
        "iam": {"get_role": "iam:GetRole",
                "list_attached_role_policies": "iam:ListAttachedRolePolicies",
                "list_role_policies": "iam:ListRolePolicies",
                "get_role_policy": "iam:GetRolePolicy",
                "get_policy": "iam:GetPolicy",
                "get_policy_version": "iam:GetPolicyVersion",
                "simulate_principal_policy": "iam:SimulatePrincipalPolicy",
                "list_roles": "iam:ListRoles",
                "list_instance_profiles": "iam:ListInstanceProfiles",
                "get_account_summary": "iam:GetAccountSummary",
                "get_access_key_last_used": "iam:GetAccessKeyLastUsed"},
        "sts": {"decode_authorization_message": "sts:DecodeAuthorizationMessage",
                "get_caller_identity": "sts:GetCallerIdentity"},
        "resourcegroupstaggingapi": {"get_resources": "tag:GetResources"},
    }

    def get_role(self, role_name: str) -> dict[str, Any]:
        """
        Role with its trust policy, last use, attached managed policies and inline policy NAMES.

        :return: GetRole Role with "AttachedPolicies" and "InlinePolicyNames"
        """

        iam_client = self.aws_api.iam_client
        role = iam_client.get_role_raw(self.region, {"RoleName": role_name})["Role"]
        role["AttachedPolicies"], _ = self.take(iam_client.yield_list_attached_role_policies_raw(
            self.region, {"RoleName": role_name}), self.MAX_LIMIT)
        role["InlinePolicyNames"], _ = self.take(iam_client.yield_list_role_policies_raw(
            self.region, {"RoleName": role_name}), self.MAX_LIMIT)
        return role

    def get_policy_document(self, policy_arn: str = "", role_name: str = "",
                            inline_policy_name: str = "") -> dict[str, Any]:
        """
        The default version document of a managed policy, or a role inline policy document.

        :return: {"PolicyArn" or "RoleName"+"PolicyName", "VersionId", "Document"}
        """

        if policy_arn:
            iam_client = self.aws_api.iam_client
            policy = iam_client.get_policy_raw(self.region, {"PolicyArn": policy_arn})["Policy"]
            version = iam_client.get_policy_version_raw(
                self.region, {"PolicyArn": policy_arn, "VersionId": policy["DefaultVersionId"]})["PolicyVersion"]
            return {"PolicyArn": policy_arn, "PolicyName": policy.get("PolicyName"),
                    "VersionId": policy["DefaultVersionId"], "AttachmentCount": policy.get("AttachmentCount"),
                    "UpdateDate": policy.get("UpdateDate"), "Document": version.get("Document")}
        if not role_name or not inline_policy_name:
            raise ValueError("Pass policy_arn, or role_name and inline_policy_name")
        response = self.aws_api.iam_client.get_role_policy_raw(self.region, {"RoleName": role_name,
                                                                             "PolicyName": inline_policy_name})
        return {"RoleName": role_name, "PolicyName": inline_policy_name, "Document": response.get("PolicyDocument")}

    def simulate_principal_policy(self, principal_arn: str, actions: list[str], resource_arns: list[str] | None = None,
                                  context: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """
        IAM policy simulation of a user/role/group for actions on resources.

        :param context: [{"ContextKeyName", "ContextKeyValues", "ContextKeyType"}]
        :return: EvaluationResults
        """

        request: dict[str, Any] = {"PolicySourceArn": principal_arn, "ActionNames": actions}
        if resource_arns:
            request["ResourceArns"] = resource_arns
        if context:
            request["ContextEntries"] = context
        results, _ = self.take(self.aws_api.iam_client.yield_simulate_principal_policy_raw(self.region, request),
                               self.MAX_LIMIT)
        return results

    def decode_authorization_message(self, encoded_message: str) -> dict[str, Any]:
        """
        The decoded "Encoded authorization failure message" of an AccessDenied/UnauthorizedOperation error.
        """

        decoded = self.aws_api.sts_client.decode_authorization_message_raw(
            self.region, {"EncodedMessage": encoded_message.strip()})
        return json.loads(decoded["DecodedMessage"])

    def get_caller_identity(self, region: str | None = None) -> dict[str, Any]:
        """
        The identity of the credentials in use (GetCallerIdentity, allowed to every identity): Account, Arn, UserId.

        :param region: the STS endpoint's region, default the environment region
        :return:
        """

        return self.aws_api.sts_client.get_caller_identity_raw(self.get_region(region))

    def list_roles(self, name_contains: str = "", path_prefix: str = "",
                   limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Roles (ListRoles items; the trust policy included, no last use).
        """

        return self.take(self.aws_api.iam_client.yield_list_roles_raw(
            self.region, {"PathPrefix": path_prefix} if path_prefix else None),
            self.clamp_limit(limit), predicate=lambda role: self.contains(role["RoleName"], name_contains))

    def list_instance_profiles(self, name_contains: str = "",
                               limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Instance profiles with their roles.
        """

        return self.take(self.aws_api.iam_client.yield_list_instance_profiles_raw(self.region), self.clamp_limit(limit),
                         predicate=lambda profile: self.contains(profile["InstanceProfileName"], name_contains))

    def get_account_summary(self) -> dict[str, int]:
        """
        IAM entity counts and quotas.
        """

        return self.aws_api.iam_client.get_account_summary_raw(self.region)["SummaryMap"]

    def get_access_key_last_used(self, access_key_id: str) -> dict[str, Any]:
        """
        Owner user name and last use of an access key id (metadata only).
        """

        response = self.aws_api.iam_client.get_access_key_last_used_raw(self.region, {"AccessKeyId": access_key_id})
        return {"UserName": response.get("UserName"), "AccessKeyLastUsed": response.get("AccessKeyLastUsed")}

    def get_resources(self, tag_filters: dict[str, list[str]], resource_types: list[str] | None = None,
                      limit: int | None = None, region: str = "") -> tuple[list[dict[str, Any]], bool]:
        """
        Resources (ARNs and tags) matching all the tag filters.

        :param tag_filters: {"key": ["values"]} - any value; [] - the key exists
        :param resource_types: e.g. ["ecs:service", "elasticloadbalancing:loadbalancer"]
        :return: ResourceTagMappingList items, truncated
        """

        request: dict[str, Any] = {"TagFilters": [{"Key": key, **({"Values": values} if values else {})}
                                                  for key, values in tag_filters.items()]}
        if resource_types:
            request["ResourceTypeFilters"] = resource_types
        return self.take(self.aws_api.resource_groups_tagging_api_client.yield_get_resources_raw(
            self.get_region(region), request), self.clamp_limit(limit, default=100))
