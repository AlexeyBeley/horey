"""
Read-only AWS client: runs only explicitly allowed Describe/List/Get style operations of one AWS service.

Used for inspecting infrastructure without changing it and without reading data:
* Every operation must be in the allowlist the client was created with, have a read-only name prefix
  and not be in FORBIDDEN_OPERATIONS (data-plane reads: object contents, table items, secret values...).
* Errors are raised at once as AWSReadOnlyError with the AWS error code and a category
  (not_found, access_denied, throttling, invalid_request, other) - no retry loops on "not found".
  Throttling is retried by botocore itself.
* ResponseMetadata is removed from the responses.
"""

from collections.abc import Iterator
from typing import Any

import botocore.exceptions

from horey.aws_api.aws_clients.boto3_client import Boto3Client
from horey.aws_api.base_entities.region import Region
from horey.h_logger import get_logger

logger = get_logger()


class AWSReadOnlyError(RuntimeError):
    """
    An AWS API error of a read-only call: code, category, operation and the AWS message.
    """

    NOT_FOUND = "not_found"
    ACCESS_DENIED = "access_denied"
    THROTTLING = "throttling"
    INVALID_REQUEST = "invalid_request"
    OTHER = "other"

    ACCESS_DENIED_CODES = {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "AuthorizationError",
                           "AuthFailure", "UnrecognizedClientException", "InvalidClientTokenId", "ExpiredToken",
                           "ExpiredTokenException", "NoCredentials", "SignatureDoesNotMatch",
                           "UnauthorizedException", "AccessDeniedForDependencyException"}
    THROTTLING_CODES = {"Throttling", "ThrottlingException", "TooManyRequestsException", "RequestLimitExceeded",
                        "PriorRequestNotComplete", "SlowDown", "ProvisionedThroughputExceededException",
                        "RequestThrottled", "RequestThrottledException"}
    INVALID_REQUEST_CODES = {"ValidationError", "ValidationException", "InvalidInput", "InvalidRequest",
                             "InvalidRequestException", "InvalidParameterException", "InvalidParameterValue",
                             "InvalidParameterValueException", "InvalidParameterCombination", "MissingParameter",
                             "ParamValidationError", "InvalidArgument", "InvalidParameter", "BadRequestException",
                             "InvalidNextToken", "InvalidNextTokenException", "InvalidTimeRangeException",
                             "InvalidLookupAttributesException", "InvalidAuthorizationMessageException"}

    def __init__(self, service: str, operation: str, code: str, message: str) -> None:
        self.service = service
        self.operation = operation
        self.code = code
        self.aws_message = message
        self.category = self.get_category(code)
        super().__init__(f"{code} ({self.category}) calling {service} {operation}: {message}")

    @classmethod
    def get_category(cls, code: str) -> str:
        """
        Category of an AWS error code.

        :param code: e.g. "LoadBalancerNotFound", "AccessDenied", "InvalidSubnetID.NotFound", "NoSuchBucket"
        :return: one of the category constants
        """

        if code in cls.ACCESS_DENIED_CODES:
            return cls.ACCESS_DENIED
        if code in cls.THROTTLING_CODES:
            return cls.THROTTLING
        if "NotFound" in code or code.startswith("NoSuch") or code in {"ResourceNotFoundException", "NotFound", "404"}:
            return cls.NOT_FOUND
        if code in cls.INVALID_REQUEST_CODES or code.startswith("Invalid"):
            return cls.INVALID_REQUEST
        return cls.OTHER

    @property
    def is_not_found(self) -> bool:
        """
        The resource (or its configuration, e.g. NoSuchBucketPolicy) does not exist.
        """

        return self.category == self.NOT_FOUND


class ReadOnlyOperationError(PermissionError):
    """
    The operation is not allowed by the read-only client.
    """


class ReadOnlyClient(Boto3Client):
    """
    Client of one AWS service (boto3 client name, e.g. "elbv2") running only allowed read-only operations.
    """

    READ_ONLY_PREFIXES = ("describe_", "list_", "get_", "lookup_", "search_", "simulate_", "decode_", "test_")

    # Never allowed, even when an allowlist contains them: they read data or credentials, not configuration.
    FORBIDDEN_OPERATIONS = {
        "s3": {"list_objects", "list_objects_v2", "list_object_versions", "get_object", "get_object_acl",
               "get_object_attributes", "get_object_tagging", "get_object_torrent", "get_object_retention",
               "get_object_legal_hold", "head_object", "select_object_content", "list_multipart_uploads",
               "list_parts", "generate_presigned_url", "generate_presigned_post"},
        "dynamodb": {"scan", "query", "get_item", "batch_get_item", "execute_statement", "batch_execute_statement",
                     "execute_transaction", "transact_get_items", "export_table_to_point_in_time"},
        "ssm": {"get_parameter", "get_parameters", "get_parameters_by_path", "get_parameter_history",
                "get_secret_value"},
        "secretsmanager": {"get_secret_value", "batch_get_secret_value", "get_random_password"},
        "iam": {"get_credential_report", "generate_credential_report", "get_login_profile",
                "get_ssh_public_key", "list_ssh_public_keys", "list_service_specific_credentials",
                "get_service_linked_role_deletion_status"},
        "sts": {"get_session_token", "get_federation_token", "assume_role", "assume_role_with_saml",
                "assume_role_with_web_identity", "get_access_key_info"},
        "sesv2": {"get_suppressed_destination", "get_contact", "list_contacts", "get_email_template",
                  "list_email_templates"},
        "ses": {"get_template", "list_templates", "list_verified_email_addresses", "get_custom_verification_email_template"},
        "lambda": {"get_function", "invoke"},
        "ecr": {"get_authorization_token", "get_download_url_for_layer", "batch_get_image"},
        "eks": {"get_token"},
        "kinesis": {"get_records", "get_shard_iterator"},
        "sqs": {"receive_message"},
        "logs": {"get_log_events", "filter_log_events", "get_log_record"},
        "kms": {"decrypt", "generate_data_key"},
    }

    def __init__(self, service_name: str, allowed_operations: set[str] | dict[str, str], aws_account: Any = None) -> None:
        """

        :param service_name: boto3 client name, e.g. "elbv2", "resourcegroupstaggingapi"
        :param allowed_operations: boto3 method names, e.g. {"describe_load_balancers"}
            (or a dict keyed by them, e.g. operation to IAM action).
        :param aws_account: AWSAccount of the sessions, see Boto3Client
        """

        super().__init__(service_name, aws_account=aws_account)
        self.service_name = service_name
        self.allowed_operations = set(allowed_operations)
        for operation in self.allowed_operations:
            self.check_operation(operation, allowlist=False)

    def check_operation(self, operation: str, allowlist: bool = True) -> None:
        """
        Raise ReadOnlyOperationError unless the operation is a read-only one (and allowlisted).

        :param operation: boto3 method name
        :param allowlist: also require the operation in the allowlist
        :return:
        """

        if operation in self.FORBIDDEN_OPERATIONS.get(self.service_name, set()):
            raise ReadOnlyOperationError(f"{self.service_name}.{operation} is forbidden: it reads data, not configuration")
        if not operation.startswith(self.READ_ONLY_PREFIXES):
            raise ReadOnlyOperationError(f"{self.service_name}.{operation} is not a read-only operation")
        if allowlist and operation not in self.allowed_operations:
            raise ReadOnlyOperationError(f"{self.service_name}.{operation} is not in the allowed operations")

    def get_boto3_client(self, operation: str, region: Region | None) -> Any:
        """
        Session client after checking the operation.

        :param operation:
        :param region: None - the account default region
        :return:
        """

        self.check_operation(operation)
        return self.get_session_client(region=region)

    def wrap_error(self, operation: str, error_inst: Exception) -> Exception:
        """
        AWSReadOnlyError for botocore errors, others as they are.

        :param operation:
        :param error_inst:
        :return:
        """

        if isinstance(error_inst, botocore.exceptions.ClientError):
            error = error_inst.response.get("Error", {})
            code = str(error.get("Code") or error_inst.response.get("ResponseMetadata", {}).get("HTTPStatusCode"))
            return AWSReadOnlyError(self.service_name, operation, code, error.get("Message") or str(error_inst))
        if isinstance(error_inst, botocore.exceptions.ParamValidationError):
            return AWSReadOnlyError(self.service_name, operation, "ParamValidationError", str(error_inst))
        if isinstance(error_inst, botocore.exceptions.NoCredentialsError):
            return AWSReadOnlyError(self.service_name, operation, "NoCredentials", str(error_inst))
        return error_inst

    @staticmethod
    def strip_metadata(response: dict[str, Any]) -> dict[str, Any]:
        """
        Response without ResponseMetadata.
        """

        return {key: value for key, value in response.items() if key != "ResponseMetadata"}

    def call(self, operation: str, region: Region | None = None, **kwargs: Any) -> dict[str, Any]:
        """
        Run one call of an allowed operation.

        :param operation: boto3 method name, e.g. "describe_services"
        :param region: None - the account default region
        :param kwargs: the request
        :return: the response without ResponseMetadata
        """

        client = self.get_boto3_client(operation, region)
        logger.info(f"Read-only call {self.service_name}.{operation}")
        try:
            return self.strip_metadata(getattr(client, operation)(**kwargs))
        except Exception as error_inst:
            raise self.wrap_error(operation, error_inst) from error_inst

    def yield_items(self, operation: str, result_key: str, region: Region | None = None,
                    **kwargs: Any) -> Iterator[Any]:
        """
        Yield the items of a result list across the pages: paginated when boto3 has a paginator, else one call.
        Stop iterating to stop requesting pages.

        :param operation: boto3 method name, e.g. "describe_load_balancers"
        :param result_key: the response list key, e.g. "LoadBalancers"
        :param region: None - the account default region
        :param kwargs: the request
        :return:
        """

        client = self.get_boto3_client(operation, region)
        logger.info(f"Read-only paginate {self.service_name}.{operation}")
        try:
            if client.can_paginate(operation):
                pages = client.get_paginator(operation).paginate(**kwargs)
            else:
                pages = self.yield_token_pages(client, operation, kwargs)
            for page in pages:
                yield from page.get(result_key) or []
        except Exception as error_inst:
            raise self.wrap_error(operation, error_inst) from error_inst

    # response token key: request token key
    TOKEN_KEYS = {"NextToken": "NextToken", "nextToken": "nextToken", "NextMarker": "Marker",
                  "NextPageToken": "PageToken"}

    def yield_token_pages(self, client: Any, operation: str, request: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """
        Pages of an operation boto3 has no paginator for: follow the response token while the request accepts it.

        :param client: boto3 client
        :param operation: boto3 method name
        :param request:
        :return:
        """

        input_shape = client.meta.service_model.operation_model(client.meta.method_to_api_mapping[operation]).input_shape
        request_members = set(input_shape.members) if input_shape is not None else set()
        seen_tokens = set()
        request = dict(request)
        while True:
            page = getattr(client, operation)(**request)
            yield page
            for response_key, request_key in self.TOKEN_KEYS.items():
                token = page.get(response_key)
                if token and request_key in request_members and token not in seen_tokens:
                    seen_tokens.add(token)
                    request[request_key] = token
                    break
            else:
                return
