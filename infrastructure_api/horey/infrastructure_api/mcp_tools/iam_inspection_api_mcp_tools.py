"""
MCP tools of horey.infrastructure_api IAMInspectionAPI: read-only IAM roles and policies, policy simulation,
STS authorization message decoding and resources by tag. CloudTrail: cloudtrail_api_mcp_tools.
"""

from typing import Any

from horey.infrastructure_api.iam_inspection_api import IAMInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, tags_dict, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


def role_summary(role: dict[str, Any]) -> dict[str, Any]:
    """
    Role: ARN, path, trust policy, max session, last use, policies, boundary, tags.
    """

    last_used = role.get("RoleLastUsed") or {}
    ret = {"name": role.get("RoleName"), "arn": role.get("Arn"), "path": role.get("Path"),
           "description": role.get("Description"), "create_date": to_snake(role.get("CreateDate")),
           "max_session_duration": role.get("MaxSessionDuration"),
           "trust_policy": role.get("AssumeRolePolicyDocument"),
           "last_used": {"date": to_snake(last_used.get("LastUsedDate")), "region": last_used.get("Region")}
           if last_used else None,
           "permissions_boundary_arn": (role.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn"),
           "tags": tags_dict(role.get("Tags"))}
    if "AttachedPolicies" in role:
        ret["attached_policies"] = [{"name": policy.get("PolicyName"), "arn": policy.get("PolicyArn")}
                                    for policy in role["AttachedPolicies"]]
        ret["inline_policy_names"] = role["InlinePolicyNames"]
    return ret


class IAMInspectionAPIMCPTools(BaseMCPTools):
    """
    IAMInspectionAPI tools.
    """

    def iam(self, configuration_name: str | None) -> IAMInspectionAPI:
        """
        IAMInspectionAPI of the configuration environment.
        """

        return IAMInspectionAPI(self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def iam_get_role(role_name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an IAM role: ARN, trust policy (who can assume it), attached managed policies, inline policy NAMES,
            permissions boundary, last used (date, region), max session duration, tags. Read a policy document with
            iam_get_policy_document. role_name: the name, not the ARN (the part after "role/" and the path).
            """
            return role_summary(self.iam(configuration_name).get_role(role_name))

        @self.registry.tool(read_only=True)
        def iam_get_policy_document(policy_arn: str = "", role_name: str = "", inline_policy_name: str = "",
                                    configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an IAM policy document: the default version of a managed policy (policy_arn, e.g. an attached policy
            from iam_get_role), or an inline policy of a role (role_name and inline_policy_name).
            """
            result = self.iam(configuration_name).get_policy_document(
                policy_arn=policy_arn, role_name=role_name, inline_policy_name=inline_policy_name)
            document = result.pop("Document")
            return {**to_snake(result), "document": document}

        @self.registry.tool(read_only=True)
        def iam_simulate_principal_policy(principal_arn: str, actions: list[str], resource_arns: list[str] | None = None,
                                          context: list[dict[str, Any]] | None = None,
                                          configuration_name: str | None = None) -> dict[str, Any]:
            """
            Simulate the IAM policies of a user, role or group: per action and resource the decision (allowed,
            implicitDeny, explicitDeny), the matched policy statements, missing context keys, and the organizations
            SCP / permissions boundary verdicts. The fastest way to answer "why was this denied".
            principal_arn: role/user ARN (for an assumed-role session use the role ARN). actions: e.g.
            ["s3:GetBucketPolicy"]. resource_arns: default "*". context: [{"ContextKeyName": "aws:SourceIp",
            "ContextKeyValues": ["10.0.0.1"], "ContextKeyType": "ip"}].
            """
            results = self.iam(configuration_name).simulate_principal_policy(principal_arn, actions,
                                                                            resource_arns=resource_arns,
                                                                            context=context)
            return {"items": [{"action": result.get("EvalActionName"),
                               "resource": result.get("EvalResourceName"),
                               "decision": result.get("EvalDecision"),
                               "matched_statements": to_snake(result.get("MatchedStatements", [])),
                               "missing_context_values": result.get("MissingContextValues", []),
                               "organizations_decision": (result.get("OrganizationsDecisionDetail") or {})
                               .get("AllowedByOrganizations"),
                               "permissions_boundary_decision": (result.get("PermissionsBoundaryDecisionDetail") or {})
                               .get("AllowedByPermissionsBoundary"),
                               "resource_specific_results": to_snake(result.get("ResourceSpecificResults", []))}
                              for result in results]}

        @self.registry.tool(read_only=True)
        def sts_decode_authorization_message(encoded_message: str,
                                             configuration_name: str | None = None) -> dict[str, Any]:
            """
            Decode the "Encoded authorization failure message" of an AccessDenied / UnauthorizedOperation error: allowed
            flag, explicit deny, the matched statements, the action, resource and conditions context.
            """
            return {"decoded": self.iam(configuration_name).decode_authorization_message(encoded_message)}

        @self.registry.tool(read_only=True)
        def iam_list_roles(name_contains: str = "", path_prefix: str = "", limit: int = 50,
                           configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the IAM roles of the account: name, ARN, path, description, created, max session, trust policy.
            Use it to find a role's exact name for iam_get_role. name_contains: case-insensitive substring.
            path_prefix: e.g. "/service-role/". limit: 1-500; truncated: more exist.
            """
            roles, truncated = self.iam(configuration_name).list_roles(name_contains=name_contains,
                                                                       path_prefix=path_prefix, limit=limit)
            return page([role_summary(role) for role in roles], truncated)

        @self.registry.tool(read_only=True)
        def iam_list_instance_profiles(name_contains: str = "", limit: int = 50,
                                       configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the IAM instance profiles of the account with their roles: name, ARN, path, roles (name, ARN).
            Use it to see which role an EC2 instance profile gives. name_contains: case-insensitive substring.
            limit: 1-500; truncated: more exist.
            """
            profiles, truncated = self.iam(configuration_name).list_instance_profiles(name_contains=name_contains,
                                                                                      limit=limit)
            return page([{"name": profile.get("InstanceProfileName"), "arn": profile.get("Arn"),
                          "path": profile.get("Path"), "create_date": to_snake(profile.get("CreateDate")),
                          "roles": [{"name": role.get("RoleName"), "arn": role.get("Arn")}
                                    for role in profile.get("Roles", [])]} for profile in profiles], truncated)

        @self.registry.tool(read_only=True)
        def iam_get_account_summary(configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the IAM account summary: entity counts (users, roles, policies...) and their quotas, MFA devices.
            Use it when IAM creation fails on a quota.
            """
            return {"summary": self.iam(configuration_name).get_account_summary()}

        @self.registry.tool(read_only=True)
        def iam_get_access_key_last_used(access_key_id: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the owner and last use of an access key id ("AKIA..."): user name, last used date, service and region.
            Metadata only: the secret is never available. Use it to identify a key seen in logs or CloudTrail.
            """
            result = self.iam(configuration_name).get_access_key_last_used(access_key_id)
            return {"user_name": result["UserName"], "last_used": to_snake(result["AccessKeyLastUsed"])}

        @self.registry.tool(read_only=True)
        def resourcegroupstagging_get_resources(tag_filters: dict[str, list[str]],
                                                resource_types: list[str] | None = None, limit: int = 100,
                                                region: str = "",
                                                configuration_name: str | None = None) -> dict[str, Any]:
            """
            Find the resources of any service matching tags: ARN and tags of each. Use it to find all the resources of
            a component in one call, e.g. tag_filters {"Name": ["mcp"]} or {"env_name": ["management"]}.
            tag_filters: {"key": ["values"]} (any of the values; [] - the key exists), all keys must match.
            resource_types: e.g. ["ecs:service", "elasticloadbalancing:loadbalancer", "ec2:instance"].
            region: default the environment region. limit: 1-500; truncated: more exist.
            """
            resources, truncated = self.iam(configuration_name).get_resources(
                tag_filters, resource_types=resource_types, limit=limit, region=region)
            return page([{"arn": resource.get("ResourceARN"), "tags": tags_dict(resource.get("Tags"))}
                         for resource in resources], truncated)
