"""
Read-only inspection of IAM, STS authorization messages, CloudTrail management events and the Resource Groups
Tagging API. No credential reports, access key secrets or login profiles.
"""

import datetime
import json
from typing import Any

from horey.infrastructure_api.inspection_api import InspectionAPI


class IAMInspectionAPI(InspectionAPI):
    """
    IAM roles and policies, policy simulation, CloudTrail lookups, resources by tag.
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
        "sts": {"decode_authorization_message": "sts:DecodeAuthorizationMessage"},
        "cloudtrail": {"lookup_events": "cloudtrail:LookupEvents"},
        "resourcegroupstaggingapi": {"get_resources": "tag:GetResources"},
    }

    def get_role(self, role_name: str) -> dict[str, Any]:
        """
        Role with its trust policy, last use, attached managed policies and inline policy NAMES.

        :return: GetRole Role with "AttachedPolicies" and "InlinePolicyNames"
        """

        role = self.call("iam", "get_role", RoleName=role_name)["Role"]
        role["AttachedPolicies"], _ = self.take("iam", "list_attached_role_policies", "AttachedPolicies",
                                                self.MAX_LIMIT, RoleName=role_name)
        role["InlinePolicyNames"], _ = self.take("iam", "list_role_policies", "PolicyNames", self.MAX_LIMIT,
                                                 RoleName=role_name)
        return role

    def get_policy_document(self, policy_arn: str = "", role_name: str = "",
                            inline_policy_name: str = "") -> dict[str, Any]:
        """
        The default version document of a managed policy, or a role inline policy document.

        :return: {"PolicyArn" or "RoleName"+"PolicyName", "VersionId", "Document"}
        """

        if policy_arn:
            policy = self.call("iam", "get_policy", PolicyArn=policy_arn)["Policy"]
            version = self.call("iam", "get_policy_version", PolicyArn=policy_arn,
                                VersionId=policy["DefaultVersionId"])["PolicyVersion"]
            return {"PolicyArn": policy_arn, "PolicyName": policy.get("PolicyName"),
                    "VersionId": policy["DefaultVersionId"], "AttachmentCount": policy.get("AttachmentCount"),
                    "UpdateDate": policy.get("UpdateDate"), "Document": version.get("Document")}
        if not role_name or not inline_policy_name:
            raise ValueError("Pass policy_arn, or role_name and inline_policy_name")
        response = self.call("iam", "get_role_policy", RoleName=role_name, PolicyName=inline_policy_name)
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
        results, _ = self.take("iam", "simulate_principal_policy", "EvaluationResults", self.MAX_LIMIT, **request)
        return results

    def decode_authorization_message(self, encoded_message: str) -> dict[str, Any]:
        """
        The decoded "Encoded authorization failure message" of an AccessDenied/UnauthorizedOperation error.
        """

        decoded = self.call("sts", "decode_authorization_message", EncodedMessage=encoded_message.strip())
        return json.loads(decoded["DecodedMessage"])

    def list_roles(self, name_contains: str = "", path_prefix: str = "",
                   limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Roles (ListRoles items; the trust policy included, no last use).
        """

        return self.take("iam", "list_roles", "Roles", self.clamp_limit(limit),
                         predicate=lambda role: self.contains(role["RoleName"], name_contains),
                         **({"PathPrefix": path_prefix} if path_prefix else {}))

    def list_instance_profiles(self, name_contains: str = "",
                               limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Instance profiles with their roles.
        """

        return self.take("iam", "list_instance_profiles", "InstanceProfiles", self.clamp_limit(limit),
                         predicate=lambda profile: self.contains(profile["InstanceProfileName"], name_contains))

    def get_account_summary(self) -> dict[str, int]:
        """
        IAM entity counts and quotas.
        """

        return self.call("iam", "get_account_summary")["SummaryMap"]

    def get_access_key_last_used(self, access_key_id: str) -> dict[str, Any]:
        """
        Owner user name and last use of an access key id (metadata only).
        """

        response = self.call("iam", "get_access_key_last_used", AccessKeyId=access_key_id)
        return {"UserName": response.get("UserName"), "AccessKeyLastUsed": response.get("AccessKeyLastUsed")}

    # pylint: disable= too-many-arguments, too-many-locals
    def lookup_events(self, start_time: datetime.datetime, *, end_time: datetime.datetime | None = None,
                      event_name: str = "", resource_name: str = "", username: str = "", event_source: str = "",
                      limit: int | None = None, region: str = "") -> tuple[list[dict[str, Any]], bool]:
        """
        CloudTrail management events (last 90 days), newest first. LookupEvents accepts one attribute: the most
        selective given one is sent (resource name, event name, user name, event source), the rest filter here.

        :return: LookupEvents items with "Detail" - the parsed CloudTrailEvent, truncated
        """

        attributes = [("ResourceName", resource_name), ("EventName", event_name), ("Username", username),
                      ("EventSource", event_source)]
        given = [(key, value) for key, value in attributes if value]
        request: dict[str, Any] = {"StartTime": start_time}
        if end_time is not None:
            request["EndTime"] = end_time
        if given:
            request["LookupAttributes"] = [{"AttributeKey": given[0][0], "AttributeValue": given[0][1]}]

        def predicate(event: dict[str, Any]) -> bool:
            values = {"ResourceName": [resource.get("ResourceName") for resource in event.get("Resources", [])],
                      "EventName": [event.get("EventName")], "Username": [event.get("Username")],
                      "EventSource": [event.get("EventSource")]}
            return all(value in values[key] for key, value in given[1:])

        events, truncated = self.take("cloudtrail", "lookup_events", "Events", self.clamp_limit(limit),
                                      predicate=predicate, region=region, **request)
        for event in events:
            event["Detail"] = json.loads(event.pop("CloudTrailEvent", None) or "{}")
        return events, truncated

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
        return self.take("resourcegroupstaggingapi", "get_resources", "ResourceTagMappingList",
                         self.clamp_limit(limit, default=100), region=region, **request)
