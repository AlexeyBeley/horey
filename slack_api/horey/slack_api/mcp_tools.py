"""
MCP tools of horey.slack_api. Loaded by horey.mcp, see mcp/README.md.

The read tools are read-only and limited to readable_channels of the configuration, enforced by SlackAPI.
"""

import datetime
from typing import TYPE_CHECKING, Any

from horey.h_logger import get_logger
from horey.slack_api.mcp_formatting import check_limit, fit_to_size, flatten_message, summarize_message
from horey.slack_api.slack_api import MAX_SCAN_MESSAGES, SlackAPI, SlackAPIError
from horey.slack_api.slack_api_configuration_policy import SlackAPIConfigurationPolicy
from horey.slack_api.slack_message import SlackMessage
from horey.slack_api.time_utils import check_ts, datetime_to_ts, parse_time, ts_to_datetime, utc_now

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

logger = get_logger()

MAX_CHANNELS_LIMIT = 1000
MAX_MESSAGES_LIMIT = 200
MAX_THREAD_LIMIT = 500
CHANNEL_FIELDS = ("id", "name", "is_private", "is_archived")
MESSAGE_NOT_FOUND_HINT = ("not in the channel history: a deleted message, a thread reply (use "
                          "slack_api_get_thread_replies with the parent ts) or a wrong ts")


# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def build_message(channel: str, header: str, text: str, message_type: str, links: dict[str, str] | None,
                  username: str) -> SlackMessage:
    """
    A header block, the text as an attachment, a section block per link.

    :return:
    """

    message = SlackMessage(SlackMessage.Types(message_type))

    header_block = SlackMessage.HeaderBlock()
    header_block.text = header
    message.add_block(header_block)

    if text:
        attachment = SlackMessage.Attachment()
        attachment.text = text
        message.add_attachment(attachment)

    for link_text, link in (links or {}).items():
        link_block = SlackMessage.SectionBlock()
        link_block.text = link_text
        link_block.link = link
        message.add_block(link_block)

    message.src_username = username
    message.dst_channel = channel
    return message


def send_result(api: SlackAPI, sent: dict[str, Any] | bool) -> dict[str, Any]:
    """
    The send_message tool result.

    :param api:
    :param sent: SlackAPI.send_message result.
    :return: {"channel", "ts", "permalink"}, or {"sent": True, "channel": None, "ts": None} with a webhook.
    """

    if not isinstance(sent, dict):
        return {"sent": True, "channel": None, "ts": None}

    permalink = None
    if sent.get("channel") and sent.get("ts"):
        try:
            permalink = api.permalink(sent["channel"], sent["ts"])
        except SlackAPIError as error_inst:
            # The message was posted: its channel and ts are the delivery proof, the permalink is a convenience.
            logger.warning(f"Slack message sent, the permalink failed: {error_inst}")
    return {"channel": sent.get("channel"), "ts": sent.get("ts"), "permalink": permalink}


def connection(api: SlackAPI) -> dict[str, Any]:
    """
    The check_connection tool result.

    :param api:
    :return:
    """

    readable_channels = api.readable_channels
    return {**api.auth_test(),
            "readable_channels": list(readable_channels) if readable_channels is not None else "disabled"}


def readable_channels_list(api: SlackAPI, name_contains: str, include_archived: bool, limit: int) -> dict[str, Any]:
    """
    The list_channels tool result.

    :return:
    """

    check_limit(limit, MAX_CHANNELS_LIMIT)
    needle = name_contains.strip().removeprefix("#").casefold()
    channels = sorted((channel for channel in api.list_readable_channels(include_archived)
                       if needle in str(channel["name"]).casefold()), key=lambda channel: str(channel["name"]).casefold())
    result: dict[str, Any] = {"channels": [{key: channel[key] for key in CHANNEL_FIELDS} for channel in channels[:limit]]}
    if len(channels) > limit:
        result["truncated"] = True
    return fit_to_size(result, "channels")


def before(ts: str) -> str:
    """
    The ISO time just before a message: the end_time continuing below it, the bounds being inclusive.

    :param ts:
    :return:
    """

    return (ts_to_datetime(ts) - datetime.timedelta(microseconds=1)).isoformat()


# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def channel_messages(api: SlackAPI, channel: str, start_time: str, end_time: str, text_contains: str,
                     limit: int) -> dict[str, Any]:
    """
    The get_channel_messages tool result.

    :return:
    """

    check_limit(limit, MAX_MESSAGES_LIMIT)
    now = utc_now()
    start, end = parse_time(start_time, now), parse_time(end_time, now)
    if start > end:
        raise ValueError(f"start_time {start.isoformat()} is after end_time {end.isoformat()}")

    resolved = api.resolve_readable_channel(channel)
    needle = text_contains.strip().casefold()
    scan = api.scan_history(resolved["id"], datetime_to_ts(start), datetime_to_ts(end),
                            lambda message: needle in flatten_message(message).casefold(), limit,
                            max_scan=MAX_SCAN_MESSAGES if needle else limit)
    workspace_url = api.auth_test()["url"]
    result: dict[str, Any] = {
        "channel": resolved, "start_time": start.isoformat(), "end_time": end.isoformat(),
        "messages": [summarize_message(message, resolved["id"], workspace_url) for message in scan.messages],
        "scanned": scan.scanned, "complete": scan.complete}
    fit_to_size(result, "messages")

    # Continue below the last message read, or below the last one returned when the size cap dropped some.
    continue_below = scan.oldest_scanned_ts
    if result.get("truncated"):
        result["complete"] = False
        continue_below = result["messages"][-1]["ts"] if result["messages"] else None
    if not result["complete"] and continue_below:
        result["next_end_time"] = before(continue_below)
    return result


def message_by_ts(api: SlackAPI, channel: str, ts: str) -> dict[str, Any]:
    """
    The get_message tool result.

    :return:
    """

    check_ts(ts, "ts")
    resolved = api.resolve_readable_channel(channel)
    message = api.get_message(resolved["id"], ts)
    if message is None:
        return {"found": False, "channel": resolved, "hint": MESSAGE_NOT_FOUND_HINT}
    return {"found": True, "channel": resolved,
            "message": summarize_message(message, resolved["id"], api.auth_test()["url"])}


def thread_replies(api: SlackAPI, channel: str, thread_ts: str, limit: int) -> dict[str, Any]:
    """
    The get_thread_replies tool result.

    :return:
    """

    check_limit(limit, MAX_THREAD_LIMIT)
    check_ts(thread_ts, "thread_ts")
    resolved = api.resolve_readable_channel(channel)
    messages, complete = api.get_replies(resolved["id"], thread_ts, max_messages=limit)
    workspace_url = api.auth_test()["url"]
    return fit_to_size({"channel": resolved,
                        "messages": [summarize_message(message, resolved["id"], workspace_url) for message in messages],
                        "complete": complete}, "messages")


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def slack_api(configuration_name: str | None) -> SlackAPI:
        return SlackAPI(registry.get_configuration(SlackAPIConfigurationPolicy, configuration_name))

    # The tool parameters are the MCP input schema.
    @registry.tool()
    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def send_message(channel: str, header: str, text: str = "", message_type: str = "INFO",
                     links: dict[str, str] | None = None, username: str = "horey",
                     configuration_name: str | None = None) -> dict[str, Any]:
        """
        Send a message to a Slack channel: a header, an optional text (Slack mrkdwn) and optional links {text: url}.
        message_type sets the icon and the color: INFO, STABLE, WARNING, CRITICAL or PARTY.
        Returns the channel id and message ts: pass them to slack_api_get_message to confirm the message is in the
        channel. Returns sent=true without channel and ts when the configuration has a webhook only.
        """
        api = slack_api(configuration_name)
        return send_result(api, api.send_message(build_message(channel, header, text, message_type, links, username)))

    @registry.tool(read_only=True)
    def check_connection(configuration_name: str | None = None) -> dict[str, Any]:
        """
        Check the Slack connection: the bot token (auth.test) and which channels may be read. Works when reading is
        disabled: use it to diagnose token and readable_channels problems.
        Returns team, team_id, url (the workspace), user_id and bot_id (the app's bot), and readable_channels: the
        allowed channel names and ids, ["*"] for every channel the app is a member of, or "disabled".
        """
        return connection(slack_api(configuration_name))

    @registry.tool(read_only=True)
    def list_channels(name_contains: str = "", include_archived: bool = False, limit: int = 200,
                      configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the Slack channels that can be read: the public and private channels the app is a member of, allowed by
        readable_channels. name_contains: case-insensitive substring of the name. Sorted by name, limit 1-1000.
        Returns channels [{id, name, is_private, is_archived}], and truncated=true when more matched.
        """
        return readable_channels_list(slack_api(configuration_name), name_contains, include_archived, limit)

    @registry.tool(read_only=True)
    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def get_channel_messages(channel: str, start_time: str = "1h", end_time: str = "", text_contains: str = "",
                             limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Read the messages of a Slack channel (an id like C0HOREY0001, or #name), newest first. E.g. did the alert reach
        Slack: start_time="15m", text_contains="FIRING".
        start_time, end_time: durations before now ("15m", "2h", "7d") or ISO 8601 (UTC without an offset); end_time
        "" is now. text_contains: case-insensitive filter on the message text. limit: 1-200 messages. Thread replies
        are not included: read them with slack_api_get_thread_replies.
        Returns channel {id, name}, start_time, end_time, messages [{ts, time, author, is_bot, subtype, text, thread_ts,
        reply_count, permalink}], scanned (messages read, at most 2000 per call) and complete.
        complete=false: the limit, the scan budget or the size cap stopped before start_time. To continue, call again
        with end_time=next_end_time: the time just before the last message read.
        """
        return channel_messages(slack_api(configuration_name), channel, start_time, end_time, text_contains, limit)

    @registry.tool(read_only=True)
    def get_message(channel: str, ts: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Read one Slack message by its ts ("1767225600.000100", as slack_api_send_message returns it) in a channel (an
        id like C0HOREY0001, or #name): proves that the message reached the channel.
        Returns found=true, channel {id, name} and message {ts, time, author, is_bot, subtype, text, thread_ts,
        reply_count, permalink}, or found=false with a hint.
        """
        return message_by_ts(slack_api(configuration_name), channel, ts)

    @registry.tool(read_only=True)
    def get_thread_replies(channel: str, thread_ts: str, limit: int = 100,
                           configuration_name: str | None = None) -> dict[str, Any]:
        """
        Read a Slack thread in a channel (an id like C0HOREY0001, or #name): thread_ts is the ts of the parent message.
        limit: 1-500 messages, the parent included.
        Returns channel {id, name}, messages: the parent first, then the replies oldest first ({ts, time, author,
        is_bot, subtype, text, thread_ts, reply_count, permalink}), and complete (false when the limit stopped before
        the last reply).
        """
        return thread_replies(slack_api(configuration_name), channel, thread_ts, limit)
