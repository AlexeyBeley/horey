"""
All the read-only inspection APIs and the least-privilege IAM policy covering exactly the AWS operations they call
(their AWS_OPERATIONS), CloudtrailAPI included.

Regenerate the published policy (docs/aws_read_only_inspection_policy.json) after changing an AWS_OPERATIONS:
    python -m horey.infrastructure_api.inspection_apis > docs/aws_read_only_inspection_policy.json
"""

import json
from typing import Any

from horey.infrastructure_api.cloudfront_inspection_api import CloudFrontInspectionAPI
from horey.infrastructure_api.cloudtrail_api import CloudtrailAPI
from horey.infrastructure_api.dynamodb_inspection_api import DynamoDBInspectionAPI
from horey.infrastructure_api.ecs_inspection_api import ECSInspectionAPI
from horey.infrastructure_api.eks_inspection_api import EKSInspectionAPI
from horey.infrastructure_api.elasticache_inspection_api import ElastiCacheInspectionAPI
from horey.infrastructure_api.elb_inspection_api import ELBInspectionAPI
from horey.infrastructure_api.iam_inspection_api import IAMInspectionAPI
from horey.infrastructure_api.inspection_api import InspectionAPI
from horey.infrastructure_api.lambda_inspection_api import LambdaInspectionAPI
from horey.infrastructure_api.monitoring_inspection_api import MonitoringInspectionAPI
from horey.infrastructure_api.opensearch_inspection_api import OpenSearchInspectionAPI
from horey.infrastructure_api.route53_inspection_api import Route53InspectionAPI
from horey.infrastructure_api.s3_inspection_api import S3InspectionAPI
from horey.infrastructure_api.secrets_inspection_api import SecretsInspectionAPI
from horey.infrastructure_api.ses_inspection_api import SESInspectionAPI
from horey.infrastructure_api.vpc_inspection_api import VPCInspectionAPI

INSPECTION_API_CLASSES: list[type[InspectionAPI]] = [ELBInspectionAPI, ECSInspectionAPI, Route53InspectionAPI,
                                                     VPCInspectionAPI, IAMInspectionAPI, EKSInspectionAPI,
                                                     SESInspectionAPI, DynamoDBInspectionAPI, S3InspectionAPI,
                                                     MonitoringInspectionAPI, ElastiCacheInspectionAPI,
                                                     SecretsInspectionAPI, OpenSearchInspectionAPI,
                                                     CloudFrontInspectionAPI, LambdaInspectionAPI]

# Every class declaring AWS_OPERATIONS covered by the policy: the inspection APIs and the read-only APIs calling
# horey.aws_api clients directly.
READ_ONLY_API_CLASSES: list[type] = [*INSPECTION_API_CLASSES, CloudtrailAPI]

# Data-plane and credential actions the policy must never contain. Not added as a Deny statement: the role of the
# MCP service may need some of them for other tools (e.g. secretsmanager:GetSecretValue for get_secret).
FORBIDDEN_IAM_ACTIONS = ["s3:GetObject", "s3:GetObjectVersion", "s3:ListBucket", "s3:ListBucketVersions",
                         "dynamodb:Scan", "dynamodb:Query", "dynamodb:GetItem", "dynamodb:BatchGetItem",
                         "dynamodb:PartiQLSelect", "ssm:GetParameter", "ssm:GetParameters",
                         "ssm:GetParametersByPath", "ssm:GetParameterHistory", "secretsmanager:GetSecretValue",
                         "secretsmanager:BatchGetSecretValue", "iam:GetCredentialReport",
                         "iam:GenerateCredentialReport", "ses:GetSuppressedDestination", "kms:Decrypt",
                         # OpenSearch Service data plane (index contents, search, cluster REST API): ESHttpGet,
                         # ESHttpHead and ESCrossClusterGet have the IAM access level Read.
                         "es:ESHttpGet", "es:ESHttpPost", "es:ESHttpPut", "es:ESHttpDelete", "es:ESHttpHead",
                         "es:ESHttpPatch", "es:ESCrossClusterGet",
                         # Running code or changing the edge: lambda:GetFunction (code download URL) is allowed, the
                         # code is not customer data, but nothing runs or changes it.
                         "lambda:InvokeFunction", "lambda:InvokeFunctionUrl", "lambda:InvokeAsync",
                         "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration", "cloudfront:TestFunction",
                         "cloudfront:CreateInvalidation", "cloudfront:UpdateDistribution",
                         "cloudfront:DeleteDistribution", "cloudfront:UpdateFunction", "cloudfront:PublishFunction"]


def get_iam_actions_by_service() -> dict[str, list[str]]:
    """
    IAM actions of all the READ_ONLY_API_CLASSES, grouped by IAM service prefix.

    :return: {"ecs": ["ecs:DescribeServices", ...]}
    """

    actions: dict[str, set[str]] = {}
    for api_class in READ_ONLY_API_CLASSES:
        for operations in api_class.AWS_OPERATIONS.values():
            for action in operations.values():
                actions.setdefault(action.split(":", 1)[0], set()).add(action)
    return {service: sorted(service_actions) for service, service_actions in sorted(actions.items())}


def get_read_only_iam_policy() -> dict[str, Any]:
    """
    The least-privilege IAM policy for the inspection APIs: one Allow statement per service, explicit actions, no
    wildcards. Raises if any FORBIDDEN_IAM_ACTIONS slipped into an AWS_OPERATIONS.

    :return: IAM policy document
    """

    actions_by_service = get_iam_actions_by_service()
    for action in FORBIDDEN_IAM_ACTIONS:
        if action in actions_by_service.get(action.split(":", 1)[0], []):
            raise ValueError(f"Forbidden action {action} in the inspection AWS_OPERATIONS")
    statements = [{"Sid": f"ReadOnly{service.title().replace('-', '')}", "Effect": "Allow", "Action": actions,
                   "Resource": "*"} for service, actions in actions_by_service.items()]
    return {"Version": "2012-10-17", "Statement": statements}


if __name__ == "__main__":
    print(json.dumps(get_read_only_iam_policy(), indent=2))
