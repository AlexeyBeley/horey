"""
Tool output shaping: compact results that stay under MAX_OUTPUT_CHARACTERS (an MCP client's limit), pages of items,
and the redaction of free text and system messages. Secrets and email addresses are never returned.
"""

import json
from typing import Any, Callable, Sequence

from horey.snapshot_contract.sanitize import EMAIL_REGEX, REDACTED, SECRET_PARAMETER_REGEX, URL_CREDENTIALS_REGEX, URL_REGEX

MAX_OUTPUT_CHARACTERS = 20000
TEXT_LENGTH = 300
# Room left for the MCP envelope when an output is filled up to MAX_OUTPUT_CHARACTERS.
OUTPUT_MARGIN = 500
EMAIL_REDACTED = "[email redacted]"
URL_REDACTED = "[url redacted]"

__all__ = ["MAX_OUTPUT_CHARACTERS", "TEXT_LENGTH", "OUTPUT_MARGIN", "EMAIL_REDACTED", "URL_REDACTED", "REDACTED", "EMAIL_REGEX", "URL_REGEX",
           "URL_CREDENTIALS_REGEX", "SECRET_PARAMETER_REGEX", "truncate", "truncate_strings", "redact_text", "redact_message", "redact_output",
           "fit_to_size", "fit_dict", "output_size", "check_limit", "check_offset", "page"]


def truncate(text: str, length: int) -> str:
    """
    Cut a text, marking the cut.

    :param text:
    :param length:
    :return:
    """

    return text if len(text) <= length else text[:length] + "...[truncated]"


def truncate_strings(value: Any, max_length: int) -> Any:
    """
    Truncate the long string values (e.g. log messages, stack traces) of a document, recursively.

    :param value:
    :param max_length:
    :return:
    """

    if isinstance(value, str) and len(value) > max_length:
        return value[:max_length] + f"... [{len(value) - max_length} more characters]"
    if isinstance(value, dict):
        return {key: truncate_strings(sub_value, max_length) for key, sub_value in value.items()}
    if isinstance(value, list):
        return [truncate_strings(sub_value, max_length) for sub_value in value]
    return value


def redact_text(value: Any, length: int = TEXT_LENGTH) -> str:
    """
    Free text written by people (annotations, comments, summaries, templates, label values): email addresses and URLs
    replaced, cut.

    :param value:
    :param length:
    :return:
    """

    # URLs first: the credentials of "https://user-horey:password-horey@horey.com" would otherwise look like an email address.
    text = EMAIL_REGEX.sub(EMAIL_REDACTED, URL_REGEX.sub(URL_REDACTED, "" if value is None else str(value)))
    return truncate(text, length)


def redact_message(value: Any, length: int = 1000) -> str:
    """
    Messages written by systems (query and health errors): email addresses, credentials in URLs and secret URL
    parameters replaced, cut.

    :param value:
    :param length:
    :return:
    """

    # URL credentials first: "https://user-horey:password-horey@horey.com" would otherwise look like an email address.
    text = URL_CREDENTIALS_REGEX.sub(rf"\1{REDACTED}@", "" if value is None else str(value))
    text = SECRET_PARAMETER_REGEX.sub(lambda match: f"{match.group(1)}={REDACTED}", EMAIL_REGEX.sub(EMAIL_REDACTED, text))
    return truncate(text, length)


def redact_output(value: Any) -> Any:
    """
    Email addresses replaced in every string of an output (snapshot files already mask them).

    :param value:
    :return:
    """

    if isinstance(value, str):
        return EMAIL_REGEX.sub(EMAIL_REDACTED, value) if "@" in value else value
    if isinstance(value, dict):
        return {key: redact_output(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_output(item) for item in value]
    return value


def output_size(value: Any) -> int:
    """
    The size of an output as the MCP server serializes it.

    :param value:
    :return:
    """

    return len(json.dumps(value, default=str))


def fit_to_size(result: dict[str, Any], key: str, max_characters: int = MAX_OUTPUT_CHARACTERS) -> dict[str, Any]:
    """
    Drop items from the end of result[key] until the JSON of result fits, setting "truncated".

    :param result:
    :param key:
    :param max_characters:
    :return: result
    """

    items = result.get(key)
    while isinstance(items, list) and items and len(json.dumps(result, default=str)) > max_characters:
        del items[len(items) * 3 // 4:]
        result["truncated"] = True
    return result


def fit_dict(result: dict[str, Any], keys: list[str], max_characters: int = MAX_OUTPUT_CHARACTERS) -> dict[str, Any]:
    """
    Shorten the lists under keys (from the end) until the output fits, setting "truncated".

    :param result:
    :param keys:
    :param max_characters:
    :return: result
    """

    for key in keys:
        items = result.get(key)
        while isinstance(items, list) and items and output_size(result) > max_characters:
            if len(items) > 1:
                del items[len(items) * 3 // 4:]
            else:
                items.clear()
            result["truncated"] = True
    return result


def check_limit(limit: int, maximum: int) -> None:
    """
    A limit argument.

    :param limit:
    :param maximum:
    :return: None, raises ValueError
    """

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= maximum:
        raise ValueError(f"limit must be between 1 and {maximum}, got {limit!r}")


def check_offset(offset: int) -> None:
    """
    An offset argument.

    :param offset:
    :return: None, raises ValueError
    """

    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError(f"offset must be an integer >= 0, got {offset!r}")


def page(items: Sequence[Any], offset: int, limit: int, base: dict[str, Any], render: Callable[[Any], Any] = lambda item: item,  # pylint: disable= too-many-arguments, too-many-positional-arguments
         key: str = "findings", max_limit: int = 200, max_characters: int = MAX_OUTPUT_CHARACTERS) -> dict[str, Any]:
    """
    A page of rendered items that keeps the output under max_characters, with next_offset; email addresses redacted.

    :param items: filtered and sorted
    :param offset:
    :param limit:
    :param base: the rest of the output
    :param render: an item as returned, e.g. a finding's compact form
    :param key: the output key of the items
    :param max_limit:
    :param max_characters:
    :return: {**base, "total", "offset", key, "next_offset", "truncated"}
    """

    check_offset(offset)
    check_limit(limit, max_limit)
    result = {**base, "total": len(items), "offset": offset, key: []}
    for item in items[offset:offset + limit]:
        rendered = render(item)
        if output_size(result) + output_size(rendered) + OUTPUT_MARGIN > max_characters:
            result["truncated"] = True
            break
        result[key].append(rendered)
    end = offset + len(result[key])
    result["next_offset"] = end if end < len(items) else None
    result.setdefault("truncated", end < len(items))
    return redact_output(result)
