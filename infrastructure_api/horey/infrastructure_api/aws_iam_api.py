"""
Standard AWS IAM maintainer.

"""
import copy
import json

from horey.aws_api.aws_services_entities.iam_instance_profile import IamInstanceProfile
from horey.h_logger import get_logger
from horey.aws_api.aws_services_entities.iam_role import IamRole
from horey.aws_api.aws_services_entities.iam_policy import IamPolicy
from horey.infrastructure_api.aws_iam_api_configuration_policy import AWSIAMAPIConfigurationPolicy

logger = get_logger()


class AWSIAMAPI:
    """
    Manage ECS.

    """

    def __init__(self, configuration: AWSIAMAPIConfigurationPolicy, environment_api):
        self.configuration = configuration
        self.environment_api = environment_api

    def provision(self, role_policies=None):
        """
        Provision ECS infrastructure.

        :return:
        """

    def provision_role(self, policies=None, assume_role_policy=None, managed_policies_arns=None, role_name=None,
                       description=None):
        """
        Provision role

        :return:
        """

        policies = policies or []
        managed_policies_arns = managed_policies_arns or []

        iam_role = IamRole({})
        iam_role.name = role_name or self.configuration.role_name
        iam_role.description = description or iam_role.name
        iam_role.path = self.environment_api.configuration.iam_path
        iam_role.max_session_duration = 12 * 60 * 60
        iam_role.assume_role_policy_document = assume_role_policy

        iam_role.tags = copy.deepcopy(self.environment_api.configuration.tags)
        iam_role.tags.append({
            "Key": "name",
            "Value": iam_role.name
        })

        iam_role.inline_policies = policies
        iam_role.managed_policies_arns = managed_policies_arns
        self.environment_api.aws_api.provision_iam_role(iam_role)
        return iam_role

    def get_role(self, name=None):
        """
        Update role info.

        :return:
        """

        iam_role = IamRole({})
        iam_role.name = name or self.configuration.role_name
        iam_role.path = self.environment_api.configuration.iam_path
        if not self.environment_api.aws_api.iam_client.update_role_information(iam_role):
            raise ValueError(f"Was not able to find role: '{iam_role.name}' with path {iam_role.path}")
        return iam_role

    def generate_inline_policy(self, name, resources, actions):
        """
        Generate role inline policy

        :param name:
        :param resources:
        :param actions:
        :return:
        """

        policy = IamPolicy({})
        policy.document = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": actions,
                    "Resource": resources
                }
            ]
        }
        policy.name = name
        policy.description = name
        policy.tags = self.environment_api.configuration.tags
        policy.tags.append({
            "Key": "Name",
            "Value": policy.name
        })
        return policy

    def generate_ecr_repository_policy(self, aws_lambda=None, ecs_task_execution_role=None):
        """
        Generate ECR repo resource policy.

        :param aws_lambda:
        :param ecs_task_execution_role:
        :return:
        """

        dict_policy = {"Version": "2008-10-17",
                       "Statement": [
                           {
                               "Sid": "Deployer",
                               "Effect": "Allow",
                               "Principal": "*",
                               "Action": [
                                   "ecr:CompleteLayerUpload",
                                   "ecr:GetAuthorizationToken",
                                   "ecr:UploadLayerPart",
                                   "ecr:InitiateLayerUpload",
                                   "ecr:BatchCheckLayerAvailability",
                                   "ecr:PutImage",
                                   "ecr:BatchGetImage",
                                   "ecr:GetDownloadUrlForLayer",
                                   "ecr:GetRepositoryPolicy"
                               ]
                           }
                       ]}

        added = False
        if aws_lambda:
            added = True
            dict_policy["Statement"].append({"Sid": "LambdaECRImageRetrievalPolicy",
                                             "Effect": "Allow",
                                             "Principal": {"Service": "lambda.amazonaws.com"},
                                             "Action": ["ecr:BatchGetImage",
                                                        "ecr:GetDownloadUrlForLayer",
                                                        "ecr:GetRepositoryPolicy"],
                                             "Condition": {"StringLike": {
                                                 "aws:sourceArn":
                                                     f"arn:aws:lambda:{self.environment_api.configuration.region}:{self.environment_api.aws_api.ecs_client.account_id}:function:{self.configuration.lambda_name}"}}
                                             })
        if ecs_task_execution_role:
            added = True
            dict_policy["Statement"].append(
                {
                    "Sid": "AllowECSTaskExecutionRolePull",
                    "Effect": "Allow",
                    "Principal": {
                        "AWS": ecs_task_execution_role.arn
                    },
                    "Action": [
                        "ecr:GetDownloadUrlForLayer",
                        "ecr:BatchGetImage",
                        "ecr:BatchCheckLayerAvailability"
                    ]
                }
            )

        if not added:
            dict_policy["Statement"].append(
                {
                    "Sid": "AllowAccount",
                    "Effect": "Allow",
                    "Principal": {
                        "AWS": f"arn:aws:iam::{self.environment_api.aws_api.iam_client.account_id}:root"
                    },
                    "Action": [
                        "ecr:GetDownloadUrlForLayer",
                        "ecr:BatchGetImage",
                        "ecr:BatchCheckLayerAvailability",
                        "ecr:PutImage",
                        "ecr:InitiateLayerUpload",
                        "ecr:UploadLayerPart",
                        "ecr:CompleteLayerUpload"
                    ]
                }
            )

        return json.dumps(dict_policy)

    def provision_instance_profile(self, profile_name, iam_role: IamRole):
        """
        Provision EC2 instance role and profile.

        :param iam_role:
        :param profile_name:
        :return:
        """

        iam_instance_profile = IamInstanceProfile({})
        iam_instance_profile.name = profile_name
        iam_instance_profile.path = self.environment_api.configuration.iam_path
        iam_instance_profile.tags = self.environment_api.get_tags_with_name(iam_instance_profile.name)
        iam_instance_profile.roles = [{"RoleName": iam_role.name}]
        self.environment_api.aws_api.iam_client.provision_instance_profile(iam_instance_profile)
        return iam_instance_profile

    def generate_lambda_role_name(self, lambda_name:str):
        """
        Generate lambda role name
        """

        # todo: use clean_slug_for_role_name
        lambda_name = lambda_name.replace(self.environment_api.configuration.environment_level, "")
        for replace_me in ["--", "__", "-_", "_-"]:
            lambda_name = lambda_name.replace(replace_me, "-")
        lambda_name = lambda_name.strip("-").strip("_")
        if self.environment_api.configuration.environment_name in [self.environment_api.configuration.EnvironmentLevel.PRODUCTION.value,
                    self.environment_api.configuration.EnvironmentLevel.STAGING.value]:
            return f"role_{self.environment_api.configuration.environment_level}-{self.environment_api.configuration.region}-{lambda_name}"

        return f"role_{self.environment_api.configuration.environment_level}-{lambda_name}"

    def generate_ecs_role_name(self, cluter_slug, app_slug, role_type):
        """
        Generate lambda role name
        """

        possible_types = ["tsk", "exc"]
        if role_type not in possible_types:
            raise ValueError(f"{role_type} not in {possible_types}" )

        cluter_slug = self.clean_slug_for_role_name(cluter_slug)
        app_slug = self.clean_slug_for_role_name(app_slug)
        if self.environment_api.configuration.environment_name in [self.environment_api.configuration.EnvironmentLevel.PRODUCTION.value,
                    self.environment_api.configuration.EnvironmentLevel.STAGING.value]:
            return f"role_{self.environment_api.configuration.environment_level}-{self.environment_api.configuration.region.replace('-', '')}-{cluter_slug}-{app_slug}-{role_type}"

        return f"role_{self.environment_api.configuration.environment_level}-{cluter_slug}-{app_slug}-{role_type}"

    def clean_slug_for_role_name(self, slug):
        """
        Clean from env level
        """

        slug = slug.replace(self.environment_api.configuration.environment_level, "")
        for replace_me in ["--", "__", "-_", "_-"]:
            slug = slug.replace(replace_me, "-")
        slug = slug.strip("-").strip("_")
        return slug

    MANAGED_POLICY_MAX_SIZE = 6144

    def generate_role_managed_policies(self, role_name: str, statement: dict, policies=None):
        """
        Add statement to the first role managed policy with enough free space.
        If none fits (or no policies were passed) - generate a new one.

        :param role_name: Name of the role the policies are attached to. Used to name new policies.
        :param statement: Policy statement dict, e.g. {"Effect": "Allow", "Action": [...], "Resource": [...]}
        :param policies: Existing role managed policies (IamPolicy).
        :return: List of changed or newly generated policies.
        """

        policies = policies or []

        # First try to merge into a matching statement in any policy, then append to the first one with free space.
        for merge_only in [True, False]:
            for policy in policies:
                new_document = self.get_policy_document_dict(policy)
                if not self.add_statement_to_document(new_document, statement, merge_only=merge_only):
                    continue
                if self.get_policy_document_size(new_document) < self.MANAGED_POLICY_MAX_SIZE:
                    policy.document = new_document
                    return [policy]

        new_document = {"Version": "2012-10-17", "Statement": [copy.deepcopy(statement)]}
        if self.get_policy_document_size(new_document) >= self.MANAGED_POLICY_MAX_SIZE:
            raise ValueError(f"Statement is too big for a single managed policy: {statement}")

        existing_names = {policy.name for policy in policies}
        index = 0
        pol_name_base = f"pol_{role_name.removeprefix("role_")}_"
        pol_name = f"{pol_name_base}{index}"
        while pol_name in existing_names:
            index += 1
            pol_name = f"{pol_name_base}{index}"

        policy = IamPolicy({})
        policy.name = pol_name
        policy.description = policy.name
        policy.path = self.environment_api.configuration.iam_path
        policy.document = new_document
        policy.tags = copy.deepcopy(self.environment_api.configuration.tags)
        policy.tags.append({
            "Key": "Name",
            "Value": policy.name
        })
        return [policy]

    STATEMENT_AGGREGATION_KEYS = ["Effect", "Principal", "NotPrincipal", "Condition", "Resource", "NotResource"]

    @staticmethod
    def add_statement_to_document(document: dict, statement: dict, merge_only=False):
        """
        Add statement to the document. If the document has a statement with the same
        Effect, Principal, Condition and Resource - merge the actions into it instead.

        :param document: Policy document dict with "Statement" list. Changed in place.
        :param statement:
        :param merge_only: Do not append the statement if no matching statement was found.
        :return: True if the document was changed.
        """

        def to_list(value):
            return value if isinstance(value, list) else [value]

        def aggregation_key(dict_statement):
            return json.dumps({key: dict_statement.get(key) for key in AWSIAMAPI.STATEMENT_AGGREGATION_KEYS},
                              sort_keys=True)

        if "Action" in statement:
            new_key = aggregation_key(statement)
            for existing_statement in document["Statement"]:
                if "Action" not in existing_statement or aggregation_key(existing_statement) != new_key:
                    continue
                actions = to_list(existing_statement["Action"])
                for action in to_list(statement["Action"]):
                    if action not in actions:
                        actions.append(action)
                existing_statement["Action"] = actions
                return True

        if merge_only:
            return False

        document["Statement"].append(copy.deepcopy(statement))
        return True

    @staticmethod
    def get_policy_document_dict(policy: IamPolicy):
        """
        Get policy document as a dict with "Statement" list.

        :param policy:
        :return:
        """

        if isinstance(policy.document, str):
            document = json.loads(policy.document)
        elif isinstance(policy.document, dict):
            document = copy.deepcopy(policy.document)
        elif isinstance(policy.document, IamPolicy.Document):
            document = json.loads(policy.document.generate_create_request_str())
        else:
            raise NotImplementedError(f"Policy {policy.name} document type is not supported: {type(policy.document)}")

        document.setdefault("Version", "2012-10-17")
        statements = document.get("Statement", [])
        document["Statement"] = statements if isinstance(statements, list) else [statements]
        return document

    @staticmethod
    def get_policy_document_size(document: dict):
        """
        Policy document size as AWS counts it - whitespace excluded.

        :param document:
        :return:
        """

        return len(json.dumps(document, separators=(",", ":")))
