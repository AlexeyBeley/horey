"""
Base of the read-only inspection APIs: debugging AWS infrastructure without changing it and without reading data.

Each subclass declares the AWS operations it may call in AWS_OPERATIONS
({boto3 client name: {boto3 operation: IAM action}}). The calls go through horey.aws_api ReadOnlyClient, which refuses
anything not allowlisted, not read-only by name, or reading data (object contents, items, secret values).
The same AWS_OPERATIONS generate the least-privilege IAM policy, see inspection_apis.get_read_only_iam_policy.

Responses keep the AWS shapes (without ResponseMetadata); secrets are removed here, not in the callers.
"""

import re
from collections.abc import Callable, Iterable
from typing import Any

from horey.aws_api.aws_clients.read_only_client import AWSReadOnlyError, ReadOnlyClient
from horey.aws_api.base_entities.region import Region


class InspectionAPI:
    """
    Read-only access to the AWS services of an EnvironmentAPI's account, in its region by default.
    """

    AWS_OPERATIONS: dict[str, dict[str, str]] = {}
    DEFAULT_LIMIT = 50
    MAX_LIMIT = 500
    REDACTED = "***redacted***"

    # Names of variables/keys whose values are treated as secrets.
    SECRET_NAME_PATTERN = re.compile(r"pass(word|wd|phrase)?|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
                                     r"credential|auth|session|cookie|signature|\bpwd\b|connection[_-]?string|dsn",
                                     re.IGNORECASE)
    SECRET_TEXT_PATTERNS = [
        (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
         "-----PRIVATE KEY " + REDACTED + "-----"),
        (re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"), REDACTED),
        (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), REDACTED),
        (re.compile(r"(?i)\b([A-Za-z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)[A-Za-z0-9_.-]*)"
                    r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"), r"\1\2" + REDACTED),
        (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s:/@]+:)[^\s@/]+@"), r"\1" + REDACTED + "@"),
    ]

    def __init__(self, environment_api: Any) -> None:
        """

        :param environment_api: EnvironmentAPI - its AWS account and region are used.
        """

        self.environment_api = environment_api
        self._clients: dict[str, ReadOnlyClient] = {}

    @property
    def region(self) -> Region:
        """
        The environment region.
        """

        return self.environment_api.region

    def get_region(self, region: str | Region | None = None) -> Region:
        """
        Region override or the environment region.

        :param region: e.g. "us-east-1", empty - the environment region
        :return:
        """

        if not region:
            return self.region
        return region if isinstance(region, Region) else Region.get_region(region)

    def client(self, service_name: str) -> ReadOnlyClient:
        """
        ReadOnlyClient allowed to call this class AWS_OPERATIONS of the service.

        :param service_name: boto3 client name
        :return:
        """

        if service_name not in self._clients:
            if service_name not in self.AWS_OPERATIONS:
                raise ValueError(f"{type(self).__name__} declares no {service_name} operations")
            self._clients[service_name] = ReadOnlyClient(service_name, self.AWS_OPERATIONS[service_name],
                                                         aws_account=getattr(self.environment_api.aws_api,
                                                                             "aws_account", None))
        return self._clients[service_name]

    def call(self, service_name: str, operation: str, region: str | Region | None = None,
             **kwargs: Any) -> dict[str, Any]:
        """
        One call of an allowed operation.

        :param service_name: boto3 client name
        :param operation: boto3 method name
        :param region: default - the environment region
        :param kwargs: the request
        :return:
        """

        return self.client(service_name).call(operation, region=self.get_region(region), **kwargs)

    def call_or_none(self, service_name: str, operation: str, region: str | Region | None = None,
                     **kwargs: Any) -> dict[str, Any] | None:
        """
        One call; None when AWS answers "not found" (e.g. NoSuchBucketPolicy - not configured).
        """

        try:
            return self.call(service_name, operation, region=region, **kwargs)
        except AWSReadOnlyError as error_inst:
            if error_inst.is_not_found:
                return None
            raise

    # pylint: disable= too-many-arguments
    def take(self, service_name: str, operation: str, result_key: str, limit: int, *,
             predicate: Callable[[Any], bool] | None = None, region: str | Region | None = None,
             **kwargs: Any) -> tuple[list[Any], bool]:
        """
        Up to limit items matching predicate, across the result pages. Pages are requested only while needed.

        :param service_name: boto3 client name
        :param operation: boto3 method name
        :param result_key: the response list key
        :param limit: max items, see clamp_limit
        :param predicate: filter on the AWS item, None - all
        :param region: default - the environment region
        :param kwargs: the request
        :return: items, truncated (more matching items exist)
        """

        items: list[Any] = []
        for item in self.client(service_name).yield_items(operation, result_key, region=self.get_region(region),
                                                          **kwargs):
            if predicate is not None and not predicate(item):
                continue
            if len(items) == limit:
                return items, True
            items.append(item)
        return items, False

    @classmethod
    def clamp_limit(cls, limit: int | None, default: int | None = None) -> int:
        """
        A limit between 1 and MAX_LIMIT.

        :param limit: requested, 0/None - default
        :param default: default DEFAULT_LIMIT
        :return:
        """

        if not limit:
            return default or cls.DEFAULT_LIMIT
        return max(1, min(int(limit), cls.MAX_LIMIT))

    @staticmethod
    def chunks(values: list[Any], size: int) -> Iterable[list[Any]]:
        """
        Split for APIs limiting the ids per call.
        """

        for index in range(0, len(values), size):
            yield values[index:index + size]

    @staticmethod
    def tags_to_dict(tags: Any) -> dict[str, str]:
        """
        AWS tags in any of the shapes ([{"Key", "Value"}], [{"key", "value"}], {"key": "value"}) as a dict.
        """

        if not tags:
            return {}
        if isinstance(tags, dict):
            return dict(tags)
        return {tag.get("Key", tag.get("key")): tag.get("Value", tag.get("value")) for tag in tags}

    @staticmethod
    def contains(value: str | None, substring: str) -> bool:
        """
        Case-insensitive substring match, empty substring matches all.
        """

        return not substring or substring.lower() in (value or "").lower()

    @staticmethod
    def tags_match(tags: dict[str, str], tag_filters: dict[str, list[str]] | None) -> bool:
        """
        Every filter tag has one of its values ("*" wildcards allowed; empty list - the tag exists).
        """

        for key, values in (tag_filters or {}).items():
            if key not in tags:
                return False
            if values and not any(re.fullmatch(re.escape(value).replace(r"\*", ".*"), tags[key]) for value in values):
                return False
        return True

    @classmethod
    def is_secret_name(cls, name: str) -> bool:
        """
        A variable/key name suggesting a secret value.
        """

        return bool(cls.SECRET_NAME_PATTERN.search(name or ""))

    @classmethod
    def scrub_text(cls, text: str) -> str:
        """
        Text with credential-looking values redacted: private keys, AWS access key ids, JWTs,
        "<secret name>=<value>" pairs, passwords in URLs.
        """

        for pattern, replacement in cls.SECRET_TEXT_PATTERNS:
            text = pattern.sub(replacement, text)
        return text

    @classmethod
    def redact(cls, obj: Any) -> Any:
        """
        Recursively redact the values of secret-looking keys and scrub the strings.
        """

        if isinstance(obj, dict):
            return {key: cls.REDACTED if isinstance(key, str) and cls.is_secret_name(key) and isinstance(value, str)
                    else cls.redact(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [cls.redact(value) for value in obj]
        if isinstance(obj, str):
            return cls.scrub_text(obj)
        return obj
