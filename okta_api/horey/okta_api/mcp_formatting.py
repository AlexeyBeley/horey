"""
Formatting of the horey.okta_api MCP tool and actor results: Okta objects as compact summaries, results kept under
MAX_OUTPUT_CHARACTERS. Pure functions, no I/O.

Summaries hold only the listed fields: no phone numbers, addresses, managers, employee numbers or custom profile
attributes, and never a secret. App and log event dicts go through okta_objects.sanitize again, as defense in depth.

truncate, fit_to_size and check_limit are copied from horey.slack_api.mcp_formatting.
"""

import json
from typing import Any

from horey.okta_api.okta_objects import OktaApplication, OktaGroup, OktaLogEvent, OktaUser, sanitize

MAX_OUTPUT_CHARACTERS = 20000
TEXT_LENGTH = 500
MAX_LOG_TARGETS = 5


def truncate(text: str, length: int) -> str:
    """
    Cut a text, marking the cut.

    :param text:
    :param length:
    :return:
    """

    return text if len(text) <= length else text[:length] + "...[truncated]"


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


def check_limit(limit: int, maximum: int) -> None:
    """
    A limit argument.

    :param limit:
    :param maximum:
    :return: None, raises ValueError
    """

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= maximum:
        raise ValueError(f"limit must be between 1 and {maximum}, got {limit!r}")


def list_result(result: dict[str, Any], key: str, more: bool) -> dict[str, Any]:
    """
    Finish a list result: "truncated" when more items existed or the size cap dropped some, and "count".

    :param result:
    :param key: the list key, e.g. "users".
    :param more: more items existed than returned.
    :return: result
    """

    if more:
        result["truncated"] = True
    fit_to_size(result, key)
    result["count"] = len(result[key])
    return result


def _text(value: Any) -> str | None:
    """
    A text cut at TEXT_LENGTH, None for no text.

    :param value:
    :return:
    """

    return truncate(str(value), TEXT_LENGTH) if value not in (None, "") else None


def _drop_none(data: dict[str, Any]) -> dict[str, Any]:
    """
    Without the None values.

    :param data:
    :return:
    """

    return {key: value for key, value in data.items() if value is not None}


def summarize_user(user: OktaUser) -> dict[str, Any]:
    """
    A user for the tool results.

    :param user:
    :return: {"id", "login", "email", "name", "status", "title", "department", "last_login"}, None values dropped.
    """

    return _drop_none({"id": user.id, "login": user.login, "email": user.email,
                       "name": user.full_name or user.display_name or None, "status": user.status,
                       "title": _text(user.title), "department": _text(user.department), "last_login": user.last_login})


def summarize_user_detail(user: OktaUser) -> dict[str, Any]:
    """
    summarize_user and the lifecycle times.

    :param user:
    :return: + {"created", "activated", "status_changed", "last_updated", "password_changed"}
    """

    return {**summarize_user(user), **_drop_none({"created": user.created, "activated": user.activated,
                                                  "status_changed": user.status_changed,
                                                  "last_updated": user.last_updated,
                                                  "password_changed": user.password_changed})}


def summarize_group(group: OktaGroup) -> dict[str, Any]:
    """
    A group for the tool results.

    :param group:
    :return: {"id", "name", "type", "description"}, None values dropped.
    """

    return _drop_none({"id": group.id, "name": group.name, "type": group.type, "description": _text(group.description)})


def summarize_app(app: OktaApplication) -> dict[str, Any]:
    """
    An app for the tool results.

    :param app:
    :return: {"id", "label", "name", "status", "sign_on_mode"}, None values dropped.
    """

    return _drop_none({"id": app.id, "label": app.label, "name": app.name, "status": app.status,
                       "sign_on_mode": app.sign_on_mode})


def summarize_app_detail(app: OktaApplication) -> dict[str, Any]:
    """
    summarize_app and the OAuth client settings. Never a secret.

    :param app:
    :return: + {"client_id", "token_endpoint_auth_method", "oauth_client"}
    """

    return sanitize({**summarize_app(app), **_drop_none({"client_id": app.client_id,
                                                         "token_endpoint_auth_method": app.token_endpoint_auth_method,
                                                         "oauth_client": dict(app.oauth_client) or None})})


def _principal(principal: dict[str, Any]) -> dict[str, Any]:
    """
    A System Log actor or target without its id.

    :param principal:
    :return: {"type", "alternate_id", "display_name"}, None values dropped.
    """

    return _drop_none({"type": principal.get("type"), "alternate_id": principal.get("alternate_id"),
                       "display_name": principal.get("display_name")})


def summarize_log_event(event: OktaLogEvent) -> dict[str, Any]:
    """
    A System Log event for the tool results.

    :param event:
    :return: {"published", "event_type", "severity", "outcome", "reason", "message", "actor", "client_ip",
        "targets" (the first 5)}, None values dropped.
    """

    return sanitize(_drop_none({"published": event.published, "event_type": event.event_type,
                                "severity": event.severity, "outcome": event.outcome_result,
                                "reason": _text(event.outcome_reason), "message": _text(event.display_message),
                                "actor": _principal(event.actor) or None, "client_ip": event.client_ip,
                                "targets": [_principal(target) for target in event.targets[:MAX_LOG_TARGETS]] or None}))
