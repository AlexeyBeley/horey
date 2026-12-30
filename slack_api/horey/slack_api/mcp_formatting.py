"""
Formatting of the horey.slack_api MCP tool results: Slack messages flattened to compact summaries, redacted and cut,
results kept under MAX_OUTPUT_CHARACTERS. Pure functions, no I/O.

truncate, redact_message, fit_to_size, check_limit and their regexes are copied from horey.grafana_api.mcp_formatting.
"""

import json
import re
from collections.abc import Callable
from typing import Any

from horey.slack_api.slack_api import build_permalink
from horey.slack_api.time_utils import ts_to_iso

MAX_OUTPUT_CHARACTERS = 20000
MESSAGE_TEXT_LENGTH = 1500
EMAIL_REGEX = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
URL_CREDENTIALS_REGEX = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")
SECRET_PARAMETER_REGEX = re.compile(r"(?i)\b((?:access_?)?token|api_?key|key|secret|password|passwd|signature|sig|auth)=[^&\s\"']+")
# Slack tokens and incoming webhook URLs pasted into messages.
SLACK_TOKEN_REGEX = re.compile(r"\b(?:xox[a-z]|xapp)-[0-9A-Za-z-]+")
SLACK_WEBHOOK_REGEX = re.compile(r"(https://hooks\.slack\.com/)[^\s\"'<>()]+")
EMAIL_REDACTED = "[email redacted]"
REDACTED = "[redacted]"
# "<https://horey.com|label>", "<@U0HOREY0001>", "<#C0HOREY0001|channel-horey>", "<!here>": literal < and > are escaped.
MRKDWN_ENTITY_REGEX = re.compile(r"<([^<>]*)>")
RICH_TEXT_CONTAINERS = ("rich_text_section", "rich_text_list", "rich_text_quote", "rich_text_preformatted")
BROADCASTS = ("here", "channel", "everyone")


def truncate(text: str, length: int) -> str:
    """
    Cut a text, marking the cut.

    :param text:
    :param length:
    :return:
    """

    return text if len(text) <= length else text[:length] + "...[truncated]"


def redact_message(value: Any, length: int = MESSAGE_TEXT_LENGTH) -> str:
    """
    Message texts: email addresses, credentials in URLs, secret URL parameters, Slack tokens and webhook URLs
    replaced, cut. Ordinary URLs are kept: alert links are the useful part.

    :param value:
    :param length:
    :return:
    """

    # URL credentials first: "https://user-horey:password-horey@horey.com" would otherwise look like an email address.
    text = URL_CREDENTIALS_REGEX.sub(rf"\1{REDACTED}@", "" if value is None else str(value))
    text = SECRET_PARAMETER_REGEX.sub(lambda match: f"{match.group(1)}={REDACTED}", EMAIL_REGEX.sub(EMAIL_REDACTED, text))
    text = SLACK_WEBHOOK_REGEX.sub(rf"\1{REDACTED}", SLACK_TOKEN_REGEX.sub(REDACTED, text))
    return truncate(text, length)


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


def unescape(text: str) -> str:
    """
    Slack escapes &, < and > in message texts. &amp; last: "&amp;lt;" is a literal "&lt;".

    :param text:
    :return:
    """

    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def link_text(url: str, label: str) -> str:
    """
    A link as "label (url)", or the url alone when the label repeats it.

    :param url:
    :param label:
    :return:
    """

    if not label or label == url or url == f"mailto:{label}":
        return url.removeprefix("mailto:")
    return f"{label} ({url})"


def _special_mention(target: str, label: str) -> str:
    """
    "<!here>", "<!subteam^S0HOREY0001|@team-horey>", "<!date^1767225600^{date}|fallback>"...

    :param target: without the "!"
    :param label:
    :return:
    """

    keyword = target.split("^")[0]
    if keyword in BROADCASTS:
        return f"@{keyword}"
    if keyword == "subteam":
        return label if label.startswith("@") else (f"@{label}" if label else "@group")
    return label or f"@{keyword}"


def _mrkdwn_entity(match: re.Match[str]) -> str:
    """
    One "<...>" of a mrkdwn text.

    :param match:
    :return:
    """

    target, _, label = match.group(1).partition("|")
    if target.startswith("@"):
        return target
    if target.startswith("#"):
        return f"#{label or target[1:]}"
    if target.startswith("!"):
        return _special_mention(target[1:], label)
    return link_text(target, label)


def simplify_mrkdwn(text: Any) -> str:
    """
    Slack mrkdwn as plain text: "<url|label>" -> "label (url)", "<url>" -> "url", "<@U123>" -> "@U123",
    "<#C123|name>" -> "#name", "<!here>" / "<!channel>" -> "@here" / "@channel", &amp; &lt; &gt; unescaped.

    :param text:
    :return:
    """

    return unescape(MRKDWN_ENTITY_REGEX.sub(_mrkdwn_entity, "" if text is None else str(text)))


def _dicts(value: Any) -> list[dict[str, Any]]:
    """
    The dict items of a list from a Slack payload, nothing for anything else.

    :param value:
    :return:
    """

    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def text_object_text(text_object: Any) -> str:
    """
    A Block Kit text object: mrkdwn simplified, plain_text unescaped.

    :param text_object: {"type": "mrkdwn" | "plain_text", "text": ...}
    :return:
    """

    if not isinstance(text_object, dict):
        return ""
    text = str(text_object.get("text") or "")
    return simplify_mrkdwn(text) if text_object.get("type") == "mrkdwn" else unescape(text)


RICH_TEXT_LEAVES: dict[str, Callable[[dict[str, Any]], str]] = {
    "text": lambda leaf: str(leaf.get("text") or ""),
    "link": lambda leaf: link_text(str(leaf.get("url") or ""), str(leaf.get("text") or "")),
    "user": lambda leaf: f"@{leaf.get('user_id')}",
    "channel": lambda leaf: f"#{leaf.get('channel_id')}",
    "emoji": lambda leaf: f":{leaf.get('name')}:",
    "usergroup": lambda leaf: "@group",
    "broadcast": lambda leaf: f"@{leaf.get('range')}",
    "date": lambda leaf: str(leaf.get("fallback") or leaf.get("timestamp") or ""),
}


def _rich_text_inline(elements: Any) -> str:
    """
    The leaves of a section, quote or preformatted block, concatenated: they carry their own spaces and newlines.

    :param elements:
    :return:
    """

    return "".join(rich_text([element]) if element.get("type") in RICH_TEXT_CONTAINERS
                   else RICH_TEXT_LEAVES.get(str(element.get("type")), RICH_TEXT_LEAVES["text"])(element)
                   for element in _dicts(elements))


def rich_text(elements: Any) -> str:
    """
    The elements of a rich_text block, walked recursively: sections, quotes and preformatted blocks are lines,
    list items are "- " lines indented by the list indent, leaves are inline.

    :param elements:
    :return:
    """

    lines: list[str] = []
    for element in _dicts(elements):
        element_type = element.get("type")
        if element_type == "rich_text_list":
            prefix = "  " * (element["indent"] if isinstance(element.get("indent"), int) else 0) + "- "
            lines.extend(prefix + _rich_text_inline(item.get("elements") if item.get("type") in RICH_TEXT_CONTAINERS
                                                    else [item]).strip()
                         for item in _dicts(element.get("elements")))
        elif element_type in RICH_TEXT_CONTAINERS:
            lines.append(_rich_text_inline(element.get("elements")).rstrip())
        else:
            lines.append(_rich_text_inline([element]))
    return "\n".join(line for line in lines if line.strip())


def blocks_text(blocks: Any) -> list[str]:
    """
    The texts of Block Kit blocks, in order. Dividers, images and unknown blocks have none.

    :param blocks:
    :return:
    """

    parts: list[str] = []
    for block in _dicts(blocks):
        block_type = block.get("type")
        if block_type in ("header", "section"):
            parts.append(text_object_text(block.get("text")))
            parts.extend(text_object_text(field) for field in _dicts(block.get("fields")))
        elif block_type == "context":
            parts.append(" ".join(text for text in (text_object_text(element) for element in _dicts(block.get("elements"))
                                                    if element.get("type") != "image") if text))
        elif block_type == "rich_text":
            parts.append(rich_text(block.get("elements")))
        elif block_type == "markdown":
            parts.append(str(block.get("text") or ""))
    return parts


def attachment_text(attachment: dict[str, Any]) -> list[str]:
    """
    The texts of a legacy attachment: pretext, title, text, fields as "title: value" and its blocks.
    The fallback only when there is nothing else.

    :param attachment:
    :return:
    """

    parts = [simplify_mrkdwn(attachment.get(key)) for key in ("pretext", "title", "text")]
    for field in _dicts(attachment.get("fields")):
        title, value = simplify_mrkdwn(field.get("title")), simplify_mrkdwn(field.get("value"))
        parts.append(f"{title}: {value}" if title and value else title or value)
    parts.extend(blocks_text(attachment.get("blocks")))
    if not any(part.strip() for part in parts):
        parts = [simplify_mrkdwn(attachment.get("fallback"))]
    return parts


def _comparable(text: str) -> str:
    """
    A text without the formatting marks and whitespace that differ between the top level text and the blocks.

    :param text:
    :return:
    """

    return " ".join(re.sub(r"[*_~`>•-]", " ", text).split()).casefold()


def flatten_message(message: dict[str, Any]) -> str:
    """
    The readable text of a Slack message: its blocks in order, then its attachments, then the top level text when it
    adds something. The top level text is usually a fallback repeating the blocks, and empty for block only bot
    messages, e.g. the ones SlackMessage builds.

    :param message: a conversations.history / conversations.replies message.
    :return: the parts joined with newlines.
    """

    parts = blocks_text(message.get("blocks"))
    for attachment in _dicts(message.get("attachments")):
        parts.extend(attachment_text(attachment))
    parts = [part.strip() for part in parts if part and part.strip()]

    text = simplify_mrkdwn(message.get("text")).strip()
    if text and (not parts or _comparable(text) not in _comparable("\n".join(parts))):
        parts.append(text)
    return "\n".join(parts)


def is_bot_message(message: dict[str, Any]) -> bool:
    """
    Posted by an app or an integration.

    :param message:
    :return:
    """

    return bool(message.get("bot_id")) or message.get("subtype") == "bot_message"


def message_author(message: dict[str, Any]) -> str | None:
    """
    The user id, or for a bot message the posting username (e.g. "alert_system"), the app name or the bot id.

    :param message:
    :return:
    """

    if is_bot_message(message):
        return (message.get("username") or (message.get("bot_profile") or {}).get("name") or message.get("user")
                or message.get("bot_id"))
    return message.get("user")


def summarize_message(message: dict[str, Any], channel_id: str, workspace_url: str | None) -> dict[str, Any]:
    """
    A message for the tool results: never the raw blocks, attachments, files, reactions nor user profiles.

    :param message: a conversations.history / conversations.replies message.
    :param channel_id:
    :param workspace_url: auth.test url, for the permalink.
    :return: {"ts", "time", "author", "is_bot", "subtype"?, "text", "thread_ts"?, "reply_count"?, "permalink"}
    """

    ts = str(message.get("ts") or "")
    try:
        time_iso: str | None = ts_to_iso(ts)
    except ValueError:
        time_iso = None
    ret: dict[str, Any] = {"ts": ts, "time": time_iso, "author": message_author(message),
                           "is_bot": is_bot_message(message)}
    if message.get("subtype"):
        ret["subtype"] = message["subtype"]
    ret["text"] = redact_message(flatten_message(message), MESSAGE_TEXT_LENGTH)
    thread_ts = message.get("thread_ts")
    if thread_ts:
        ret["thread_ts"] = thread_ts
    reply_count = message.get("reply_count")
    if isinstance(reply_count, int) and reply_count > 0:
        ret["reply_count"] = reply_count
    permalink = build_permalink(workspace_url, channel_id, ts, thread_ts) if ts else None
    if permalink:
        ret["permalink"] = permalink
    return ret
