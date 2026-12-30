"""
Formatting of AWS responses for the read-only inspection MCP tools: snake_case keys, ISO 8601 UTC timestamps,
plain JSON values. User-defined keys (tags, labels, policy documents...) are kept as they are.
"""

import datetime
import re
from typing import Any

# Keys whose values are user data or documents: their inner keys are not converted.
OPAQUE_KEYS = frozenset({"Tags", "tags", "TagList", "PolicyDocument", "AssumeRolePolicyDocument", "Policy",
                         "DockerLabels", "dockerLabels", "Labels", "labels", "Options", "options", "Attributes",
                         "Context", "QueryArg", "PolicyNames", "Dimensions", "ResourceTags", "ContextEntries",
                         "MatchedStatements"})

FIRST_CAP = re.compile(r"(.)([A-Z][a-z]+)")
ALL_CAP = re.compile(r"([a-z0-9])([A-Z])")
IP_VERSION = re.compile(r"IPv([46])")
ACRONYM_PLURAL = re.compile(r"([A-Z]{2,})s(?=[A-Z0-9_]|$)")


def snake_case(name: str) -> str:
    """
    "DNSName" -> "dns_name", "taskDefinitionArn" -> "task_definition_arn", "privateIPv4Address" ->
    "private_ipv4_address", "VPCs" -> "vpcs".
    """

    name = IP_VERSION.sub(r"Ipv\1", name)
    name = ACRONYM_PLURAL.sub(lambda match: match.group(1).capitalize() + "s", name)
    return ALL_CAP.sub(r"\1_\2", FIRST_CAP.sub(r"\1_\2", name)).replace("__", "_").lower()


def iso_time(value: Any) -> Any:
    """
    datetime -> ISO 8601 UTC string, others as they are.
    """

    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.timezone.utc)
        return value.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, datetime.date):
        return value.isoformat()
    return value


def to_snake(obj: Any, opaque: bool = False) -> Any:
    """
    Recursively convert an AWS response: snake_case keys (except inside OPAQUE_KEYS values), ISO timestamps,
    bytes as text.

    :param obj:
    :param opaque: keep the keys of this level
    :return:
    """

    if isinstance(obj, dict):
        return {(key if opaque or not isinstance(key, str) else snake_case(key)):
                to_snake(value, opaque=opaque or key in OPAQUE_KEYS) for key, value in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_snake(value, opaque=opaque) for value in obj]
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if hasattr(obj, "as_tuple"):  # Decimal
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    return iso_time(obj)


def page(items: list[Any], truncated: bool, **extra: Any) -> dict[str, Any]:
    """
    A bounded list result: items, count, truncated (more exist - narrow the filters or raise limit).
    """

    return {"items": items, "count": len(items), "truncated": truncated, **extra}


def tags_dict(tags: Any) -> dict[str, str]:
    """
    AWS tags ([{"Key", "Value"}], [{"key", "value"}] or a dict) as a dict.
    """

    if not tags:
        return {}
    if isinstance(tags, dict):
        return dict(tags)
    return {tag.get("Key", tag.get("key")): tag.get("Value", tag.get("value")) for tag in tags}


def resource_name(arn: str | None) -> str | None:
    """
    The last part of an ARN: "arn:aws:ecs:...:service/cluster-horey/service-horey" -> "service-horey",
    "arn:aws:ecs:...:task-definition/td-horey:7" -> "td-horey:7", "arn:aws:sns:...:topic-horey" -> "topic-horey".
    """

    if not arn:
        return arn
    if "/" in arn:
        return arn.rsplit("/", 1)[-1]
    return arn.rsplit(":", 1)[-1]
