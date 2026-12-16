"""
AWS API error with its AWS code and a category, raised at once by the Boto3Client *_raw helpers
(yield_items_raw, call_raw) instead of retrying.
"""

import botocore.exceptions


class AWSAPIError(RuntimeError):
    """
    An AWS API error: code, category, service, operation and the AWS message.
    Text: "<code> (<category>) calling <service> <operation>: <message>".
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

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def __init__(self, service: str, operation: str, code: str, message: str) -> None:
        """

        :param service: boto3 client name, e.g. "elbv2"
        :param operation: boto3 method name, e.g. "describe_load_balancers"
        :param code: AWS error code, e.g. "LoadBalancerNotFound"
        :param message: AWS error message
        """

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

    @classmethod
    def from_exception(cls, service: str, operation: str, error_inst: Exception) -> Exception:
        """
        AWSAPIError for botocore errors, others as they are.

        :param service: boto3 client name, e.g. "cloudtrail"
        :param operation: boto3 method name, e.g. "lookup_events"
        :param error_inst:
        :return:
        """

        if isinstance(error_inst, botocore.exceptions.ClientError):
            error = error_inst.response.get("Error", {})
            code = str(error.get("Code") or error_inst.response.get("ResponseMetadata", {}).get("HTTPStatusCode"))
            return cls(service, operation, code, error.get("Message") or str(error_inst))
        if isinstance(error_inst, botocore.exceptions.ParamValidationError):
            return cls(service, operation, "ParamValidationError", str(error_inst))
        if isinstance(error_inst, botocore.exceptions.NoCredentialsError):
            return cls(service, operation, "NoCredentials", str(error_inst))
        return error_inst
