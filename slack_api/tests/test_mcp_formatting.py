"""
Testing horey.slack_api.mcp_formatting and horey.slack_api.time_utils: pure functions, offline.

"""

import datetime
import json
from typing import Any

import pytest

from horey.slack_api.mcp_formatting import (MESSAGE_TEXT_LENGTH, check_limit, fit_to_size, flatten_message,
                                            redact_message, simplify_mrkdwn, summarize_message, truncate)
from horey.slack_api.slack_api import build_permalink
from horey.slack_api.slack_message import SlackMessage
from horey.slack_api.time_utils import check_ts, datetime_to_ts, parse_time, ts_to_datetime, ts_to_iso

# pylint: disable= missing-function-docstring

TS = "1767225600.000100"
WORKSPACE_URL = "https://horey.slack.com/"


def history_message(slack_message: SlackMessage, **fields: Any) -> dict[str, Any]:
    """
    A message as conversations.history returns what SlackMessage posted: its blocks and attachments, no top level
    text, the bot fields.
    """

    posted = json.loads(slack_message.generate_send_request())
    return {"type": "message", "subtype": "bot_message", "ts": TS, "bot_id": "B0HOREY0001",
            "username": posted["username"], "text": "", "blocks": posted["blocks"],
            "attachments": [dict(attachment, id=index + 1, fallback="[no preview available]")
                            for index, attachment in enumerate(posted["attachments"])], **fields}


def alert_message() -> SlackMessage:
    """
    Built as horey.alert_system NotificationChannelSlack and the slack_api_send_message tool build messages.
    """

    message = SlackMessage(SlackMessage.Types.CRITICAL)
    header = SlackMessage.HeaderBlock()
    header.text = "CRITICAL: [FIRING:1] SIMULATION disk-horey"
    message.add_block(header)

    attachment = SlackMessage.Attachment()
    attachment.text = "Disk latency on host-horey-1 &amp; host-horey-2"
    attachment.add_link("Dashboard", "https://horey.com/d/dashboard-horey")
    message.add_attachment(attachment)

    for label, url in (("Runbook", "https://horey.com/runbook-horey"), ("Silence", "https://horey.com/silence-horey")):
        block = SlackMessage.SectionBlock()
        block.text = label
        block.link = url
        message.add_block(block)

    message.src_username = "alert_system"
    message.dst_channel = "#channel-horey"
    return message


RICH_TEXT_MESSAGE = {
    "type": "message", "ts": TS, "user": "U0HOREY0001",
    "text": "Deploy <https://horey.com/build-horey|build> *done* :tada:\n• item one <@U0HOREY0002>\n• item two in <#C0HOREY0001|>",
    "blocks": [{"type": "rich_text", "block_id": "block-horey", "elements": [
        {"type": "rich_text_section", "elements": [
            {"type": "text", "text": "Deploy "},
            {"type": "link", "url": "https://horey.com/build-horey", "text": "build"},
            {"type": "text", "text": " "},
            {"type": "text", "text": "done", "style": {"bold": True}},
            {"type": "text", "text": " "},
            {"type": "emoji", "name": "tada", "unicode": "1f389"}]},
        {"type": "rich_text_list", "style": "bullet", "indent": 0, "elements": [
            {"type": "rich_text_section", "elements": [{"type": "text", "text": "item one "},
                                                       {"type": "user", "user_id": "U0HOREY0002"}]},
            {"type": "rich_text_section", "elements": [{"type": "text", "text": "item two in "},
                                                       {"type": "channel", "channel_id": "C0HOREY0001"}]}]},
        {"type": "rich_text_list", "style": "ordered", "indent": 1, "elements": [
            {"type": "rich_text_section", "elements": [{"type": "text", "text": "nested "},
                                                       {"type": "link", "url": "https://horey.com/nested-horey"}]}]},
        {"type": "rich_text_quote", "elements": [{"type": "text", "text": "quoted "},
                                                 {"type": "broadcast", "range": "here"},
                                                 {"type": "usergroup", "usergroup_id": "S0HOREY0001"}]},
        {"type": "rich_text_preformatted", "elements": [{"type": "text", "text": "code-horey\n"}]}]}],
}


# region flatten


@pytest.mark.unit
def test_flatten_slack_message_output():
    assert flatten_message(history_message(alert_message())) == (
        ":red_circle:CRITICAL: [FIRING:1] SIMULATION disk-horey\n"
        "Runbook (https://horey.com/runbook-horey)\n"
        "Silence (https://horey.com/silence-horey)\n"
        ":exclamation:Disk latency on host-horey-1 & host-horey-2\n"
        "Dashboard (https://horey.com/d/dashboard-horey)")


@pytest.mark.unit
def test_flatten_rich_text_does_not_repeat_the_top_level_text():
    assert flatten_message(RICH_TEXT_MESSAGE) == (
        "Deploy build (https://horey.com/build-horey) done :tada:\n"
        "- item one @U0HOREY0002\n"
        "- item two in #C0HOREY0001\n"
        "  - nested https://horey.com/nested-horey\n"
        "quoted @here@group\n"
        "code-horey")


@pytest.mark.unit
def test_flatten_section_fields_context_and_markdown():
    message = {"ts": TS, "text": "fallback-horey", "blocks": [
        {"type": "section", "text": {"type": "mrkdwn", "text": "*Alert* <!channel>"},
         "fields": [{"type": "mrkdwn", "text": "*Host:* host-horey"}, {"type": "plain_text", "text": "a &lt; b"}],
         "accessory": {"type": "image", "image_url": "https://horey.com/image.png", "alt_text": "image-horey"}},
        {"type": "divider"},
        {"type": "image", "image_url": "https://horey.com/image.png", "alt_text": "image-horey"},
        {"type": "context", "elements": [{"type": "image", "image_url": "https://horey.com/icon.png", "alt_text": "x"},
                                         {"type": "mrkdwn", "text": "env: <https://horey.com/env|env-horey>"},
                                         {"type": "plain_text", "text": "region-horey"}]},
        {"type": "markdown", "text": "**markdown-horey**"},
        {"type": "unknown-horey", "text": {"type": "mrkdwn", "text": "skipped"}}]}
    assert flatten_message(message) == ("*Alert* @channel\n*Host:* host-horey\na < b\n"
                                        "env: env-horey (https://horey.com/env) region-horey\n**markdown-horey**\n"
                                        "fallback-horey")


@pytest.mark.unit
def test_flatten_attachments():
    message = {"ts": TS, "attachments": [
        {"pretext": "pretext-horey", "title": "title-horey", "text": "text-horey <mailto:user-horey@horey.com|user-horey@horey.com>",
         "fields": [{"title": "Severity", "value": "critical"}, {"title": "", "value": "value-horey"}],
         "fallback": "fallback-horey-1"},
        {"blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "attachment-block-horey"}}],
         "fallback": "fallback-horey-2"},
        {"fallback": "fallback-horey-3", "color": "danger"}]}
    assert flatten_message(message) == ("pretext-horey\ntitle-horey\ntext-horey user-horey@horey.com\n"
                                        "Severity: critical\nvalue-horey\nattachment-block-horey\nfallback-horey-3")


@pytest.mark.unit
@pytest.mark.parametrize("message, expected", [
    ({"text": "text &lt;only&gt; <https://horey.com>"}, "text <only> https://horey.com"),
    ({"text": "", "blocks": [{"type": "divider"}]}, ""),
    ({}, ""),
    # The top level text is kept when it adds content the blocks do not have.
    ({"text": "extra-horey", "blocks": [{"type": "header", "text": {"type": "plain_text", "text": "header-horey"}}]},
     "header-horey\nextra-horey"),
    # A fallback repeating the blocks with mrkdwn marks is not repeated.
    ({"text": "*header-horey* done", "blocks": [{"type": "section", "text": {"type": "plain_text",
                                                                           "text": "header-horey done"}}]},
     "header-horey done"),
])
def test_flatten_top_level_text(message, expected):
    assert flatten_message(message) == expected


@pytest.mark.unit
@pytest.mark.parametrize("text, expected", [
    ("<https://horey.com/a?b=1&amp;c=2|label-horey>", "label-horey (https://horey.com/a?b=1&c=2)"),
    ("<https://horey.com>", "https://horey.com"),
    ("<https://horey.com|https://horey.com>", "https://horey.com"),
    ("<mailto:user-horey@horey.com|user-horey@horey.com>", "user-horey@horey.com"),
    ("<@U0HOREY0001> and <@U0HOREY0002|user-horey>", "@U0HOREY0001 and @U0HOREY0002"),
    ("<#C0HOREY0001|channel-horey> <#C0HOREY0002|> <#C0HOREY0003>", "#channel-horey #C0HOREY0002 #C0HOREY0003"),
    ("<!here> <!channel> <!everyone> <!here|here>", "@here @channel @everyone @here"),
    ("<!subteam^S0HOREY0001|@team-horey> <!subteam^S0HOREY0002>", "@team-horey @group"),
    ("<!date^1767225600^{date_short}|Jan 1, 2026>", "Jan 1, 2026"),
    ("a &lt;b&gt; &amp;amp; &amp;lt;", "a <b> &amp; &lt;"),
    (None, ""),
])
def test_simplify_mrkdwn(text, expected):
    assert simplify_mrkdwn(text) == expected


# endregion

# region redaction and size


@pytest.mark.unit
def test_redact_emails():
    assert redact_message("contact user-horey@horey.com now") == "contact [email redacted] now"


@pytest.mark.unit
def test_redact_url_credentials_and_secret_parameters_keeps_urls():
    text = ("https://user-horey:password-horey@horey.com/path "
            "https://horey.com/d/dashboard-horey?orgId=1&token=token-horey&api_key=key-horey "
            "Password=password-horey")
    assert redact_message(text) == ("https://[redacted]@horey.com/path "
                                    "https://horey.com/d/dashboard-horey?orgId=1&token=[redacted]&api_key=[redacted] "
                                    "Password=[redacted]")


@pytest.mark.unit
def test_redact_slack_tokens_and_webhook_urls():
    assert redact_message("xoxb-token-horey https://hooks.slack.com/services/T0HOREY/B0HOREY/webhook-horey.") == \
        "[redacted] https://hooks.slack.com/[redacted]"


@pytest.mark.unit
def test_truncate():
    assert truncate("horey", 5) == "horey"
    assert truncate("horey-horey", 5) == "horey...[truncated]"
    assert redact_message("x" * (MESSAGE_TEXT_LENGTH + 1)) == "x" * MESSAGE_TEXT_LENGTH + "...[truncated]"


@pytest.mark.unit
def test_fit_to_size_sets_truncated():
    result = {"messages": [{"text": "x" * 100} for _ in range(100)]}
    fit_to_size(result, "messages", 2000)
    assert result["truncated"] is True
    assert 0 < len(result["messages"]) < 100
    assert len(json.dumps(result)) <= 2000

    small = {"messages": [{"text": "x"}]}
    assert fit_to_size(small, "messages") == {"messages": [{"text": "x"}]}


@pytest.mark.unit
@pytest.mark.parametrize("limit", [0, 201, -1, True, "10", 1.5])
def test_check_limit_rejects(limit):
    with pytest.raises(ValueError, match="limit must be between 1 and 200"):
        check_limit(limit, 200)


# endregion

# region summary


@pytest.mark.unit
def test_summarize_bot_message():
    message = history_message(alert_message(), files=[{"id": "F0HOREY0001", "name": "file-horey"}],
                              reactions=[{"name": "eyes", "users": ["U0HOREY0001"], "count": 1}],
                              bot_profile={"name": "app-horey"})
    summary = summarize_message(message, "C0HOREY0001", WORKSPACE_URL)
    assert summary == {"ts": TS, "time": "2026-01-01T00:00:00.000100+00:00", "author": "alert_system", "is_bot": True,
                       "subtype": "bot_message", "text": flatten_message(message),
                       "permalink": "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"}


@pytest.mark.unit
def test_summarize_thread_messages():
    parent = {"ts": TS, "user": "U0HOREY0001", "text": "parent user-horey@horey.com", "thread_ts": TS,
              "reply_count": 2, "reply_users": ["U0HOREY0002"], "edited": {"user": "U0HOREY0001"}}
    assert summarize_message(parent, "C0HOREY0001", WORKSPACE_URL) == {
        "ts": TS, "time": "2026-01-01T00:00:00.000100+00:00", "author": "U0HOREY0001", "is_bot": False,
        "text": "parent [email redacted]", "thread_ts": TS, "reply_count": 2,
        "permalink": "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"}

    reply = {"ts": "1767225660.000200", "bot_id": "B0HOREY0001", "bot_profile": {"name": "app-horey"},
             "text": "reply-horey", "thread_ts": TS, "reply_count": 0}
    assert summarize_message(reply, "C0HOREY0001", WORKSPACE_URL) == {
        "ts": "1767225660.000200", "time": "2026-01-01T00:01:00.000200+00:00", "author": "app-horey", "is_bot": True,
        "text": "reply-horey", "thread_ts": TS,
        "permalink": f"https://horey.slack.com/archives/C0HOREY0001/p1767225660000200?thread_ts={TS}&cid=C0HOREY0001"}


@pytest.mark.unit
def test_summarize_message_without_workspace_url_has_no_permalink():
    assert "permalink" not in summarize_message({"ts": TS, "user": "U0HOREY0001"}, "C0HOREY0001", None)


@pytest.mark.unit
def test_permalink_format():
    assert build_permalink(WORKSPACE_URL, "C0HOREY0001", TS) == \
        "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"
    assert build_permalink("https://horey.slack.com", "C0HOREY0001", TS, TS) == \
        "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"
    assert build_permalink(WORKSPACE_URL, "C0HOREY0001", "1767225660.000200", TS) == \
        f"https://horey.slack.com/archives/C0HOREY0001/p1767225660000200?thread_ts={TS}&cid=C0HOREY0001"
    assert build_permalink(None, "C0HOREY0001", TS) is None


# endregion

# region time


@pytest.mark.unit
def test_ts_iso_conversion():
    assert ts_to_iso(TS) == "2026-01-01T00:00:00.000100+00:00"
    assert ts_to_iso("1767225600") == "2026-01-01T00:00:00+00:00"
    assert ts_to_datetime(TS) == datetime.datetime(2026, 1, 1, 0, 0, 0, 100, tzinfo=datetime.timezone.utc)
    assert datetime_to_ts(datetime.datetime(2026, 1, 1, 0, 0, 0, 100, tzinfo=datetime.timezone.utc)) == TS
    assert datetime_to_ts(datetime.datetime(2026, 1, 1, 0, 0, 0, 999999)) == "1767225600.999999"
    assert datetime_to_ts(ts_to_datetime("1767225659.123456")) == "1767225659.123456"
    with pytest.raises(ValueError, match="Slack ts expected"):
        ts_to_datetime("ts-horey")


@pytest.mark.unit
@pytest.mark.parametrize("value, expected", [
    ("15m", datetime.timedelta(minutes=15)),
    ("30s", datetime.timedelta(seconds=30)),
    ("2h", datetime.timedelta(hours=2)),
    ("7d", datetime.timedelta(days=7)),
    ("1w", datetime.timedelta(weeks=1)),
    ("now", datetime.timedelta(0)),
    ("", datetime.timedelta(0)),
])
def test_parse_time_durations(value, expected):
    now = datetime.datetime(2026, 1, 31, 12, 0, tzinfo=datetime.timezone.utc)
    assert now - parse_time(value, now) == expected


@pytest.mark.unit
@pytest.mark.parametrize("value", ["2026-01-31T10:00:00Z", "2026-01-31T10:00:00", "2026-01-31T12:00:00+02:00"])
def test_parse_time_iso(value):
    assert parse_time(value) == datetime.datetime(2026, 1, 31, 10, 0, tzinfo=datetime.timezone.utc)


@pytest.mark.unit
def test_parse_time_rejects():
    with pytest.raises(ValueError, match="Time expected as a duration"):
        parse_time("yesterday-horey")


@pytest.mark.unit
@pytest.mark.parametrize("value", ["1767225600.0001", "1767225600", "ts-horey", f"{TS}\n", 1767225600.0001])
def test_check_ts_rejects(value):
    with pytest.raises(ValueError, match="thread_ts must be a Slack message ts like 1767225600.000100"):
        check_ts(value, "thread_ts")


@pytest.mark.unit
def test_check_ts():
    assert check_ts(TS) == TS


# endregion
