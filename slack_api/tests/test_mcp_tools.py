"""
Testing horey.slack_api MCP tools through MCPServer. Offline: requests and time.sleep are the fake Slack of conftest.py.

"""

import asyncio
import datetime
import json
import time
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.slack_api.mcp_tools import register_mcp_tools
from horey.slack_api.slack_message import SlackMessage

# pylint: disable= missing-function-docstring

TOKEN = "xoxb-token-horey"
TS = "1767225600.000100"
CONFIGURATION = {"bearer_token": TOKEN, "readable_channels": ["channel-horey", "C0HOREY0002"]}
READ_TOOLS = ("check_connection", "list_channels", "get_channel_messages", "get_message", "get_thread_replies")
CHANNEL = {"id": "C0HOREY0001", "name": "channel-horey"}


def server(tmp_path: Path, configuration: dict[str, Any]) -> MCPServer:
    (tmp_path / "slack_api_configuration.json").write_text(json.dumps(configuration))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "slack_api", tmp_path))
    return mcp_server


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, http) -> MCPServer:
    del http
    return server(tmp_path, CONFIGURATION)


def call(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"slack_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


def call_error(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> str:
    """
    The tool error text Claude sees after the SDK prefix: "<ExceptionType>: <message>".
    """

    with pytest.raises(ToolError) as error_info:
        asyncio.run(mcp_server.call_tool(f"slack_api_{tool_name}", arguments))
    prefix = f"Error executing tool slack_api_{tool_name}: "
    assert str(error_info.value).startswith(prefix), error_info.value
    return str(error_info.value).removeprefix(prefix)


def page(messages: list[dict[str, Any]], next_cursor: str = "") -> dict[str, Any]:
    return {"ok": True, "messages": messages, "has_more": bool(next_cursor),
            "response_metadata": {"next_cursor": next_cursor}}


def alert(ts: str, header: str = "[FIRING:1] SIMULATION disk-horey", body: str = "body-horey") -> dict[str, Any]:
    """
    A message as conversations.history returns what horey.alert_system posted with SlackMessage.
    """

    message = SlackMessage(SlackMessage.Types.CRITICAL)
    block = SlackMessage.HeaderBlock()
    block.text = header
    message.add_block(block)
    attachment = SlackMessage.Attachment()
    attachment.text = body
    message.add_attachment(attachment)
    message.src_username = "alert_system"
    message.dst_channel = "#channel-horey"
    posted = json.loads(message.generate_send_request())
    return {"type": "message", "subtype": "bot_message", "ts": ts, "bot_id": "B0HOREY0001", "username": "alert_system",
            "text": "", "blocks": posted["blocks"], "attachments": posted["attachments"]}


def person(ts: str, text: str) -> dict[str, Any]:
    return {"type": "message", "ts": ts, "user": "U0HOREY0002", "text": text,
            "blocks": [{"type": "rich_text", "elements": [{"type": "rich_text_section",
                                                           "elements": [{"type": "text", "text": text}]}]}]}


def ts_of(minute: int) -> str:
    return f"{1767225600 + minute * 60}.000100"


def before(ts: str) -> str:
    seconds, micros = ts.split(".")
    return (datetime.datetime.fromtimestamp(int(seconds), datetime.timezone.utc)
            + datetime.timedelta(microseconds=int(micros) - 1)).isoformat()


def history_calls(http) -> list[dict[str, Any]]:
    return [call_["params"] for call_ in http.calls_of("conversations.history")]


# region registration


@pytest.mark.unit
def test_tools_registered_with_read_only_hints(mcp_server):
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    for name in READ_TOOLS:
        annotations = tools[f"slack_api_{name}"].annotations
        assert annotations.read_only_hint is True, name
        assert annotations.destructive_hint is False, name
        assert "configuration_name" in tools[f"slack_api_{name}"].input_schema["properties"], name
    assert tools["slack_api_send_message"].annotations.read_only_hint is False
    assert "slack_api_list_configurations" in tools


# endregion

# region connection and readable_channels


@pytest.mark.unit
def test_check_connection(mcp_server, http):
    http.add_auth()
    assert call(mcp_server, "check_connection") == {
        "team": "team-horey", "team_id": "T0HOREY0001", "url": "https://horey.slack.com/", "user_id": "U0HOREY0001",
        "bot_id": "B0HOREY0001", "readable_channels": ["channel-horey", "C0HOREY0002"]}


@pytest.mark.unit
def test_reading_disabled_but_check_connection_works(tmp_path, http):
    mcp_server = server(tmp_path, {"bearer_token": TOKEN})
    http.add_auth()
    assert call(mcp_server, "check_connection")["readable_channels"] == "disabled"
    for tool_name, arguments in (("list_channels", {}),
                                 ("get_channel_messages", {"channel": "#channel-horey"}),
                                 ("get_message", {"channel": "C0HOREY0001", "ts": TS}),
                                 ("get_thread_replies", {"channel": "C0HOREY0001", "thread_ts": TS})):
        assert call_error(mcp_server, tool_name, **arguments) == (
            'ValueError: Reading Slack is disabled: set readable_channels in the slack_api configuration, '
            'e.g. ["channel-horey"] or ["*"]'), tool_name
    assert [call_["api_method"] for call_ in http.calls] == ["auth.test"]


@pytest.mark.unit
def test_check_connection_bad_token(mcp_server, http):
    http.add("auth.test", {"ok": False, "error": "invalid_auth"})
    error = call_error(mcp_server, "check_connection")
    assert error.startswith("SlackAPIError: Slack auth.test failed: invalid_auth. Check bearer_token")
    assert TOKEN not in error


@pytest.mark.unit
def test_star_allows_member_channels_only(tmp_path, http):
    mcp_server = server(tmp_path, {"bearer_token": TOKEN, "readable_channels": "*"})
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([person(TS, "text-horey")]))
    assert call(mcp_server, "get_message", channel="C0HOREY0003", ts=TS)["found"] is True
    assert "is not a public or private channel the Slack app is a member of. Invite the app to it" in \
        call_error(mcp_server, "get_message", channel="C0HOREY0009", ts=TS)
    assert len(http.calls_of("conversations.history")) == 1


@pytest.mark.unit
def test_channel_allowed_by_name_and_by_id_denied_otherwise(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([person(TS, "text-horey")]))
    assert call(mcp_server, "get_message", channel="CHANNEL-HOREY", ts=TS)["channel"] == CHANNEL
    assert call(mcp_server, "get_message", channel="C0HOREY0002", ts=TS)["channel"] == \
        {"id": "C0HOREY0002", "name": "channel-horey-private"}
    assert call_error(mcp_server, "get_message", channel="#channel-horey-other", ts=TS) == \
        "ValueError: Channel channel-horey-other is not in readable_channels of this configuration"
    assert call_error(mcp_server, "get_message", channel="#channel-horey-missing", ts=TS) == (
        "ValueError: Channel '#channel-horey-missing' not found among the channels the Slack app is a member of. "
        "Invite the app to it, or pass the channel id.")
    assert len(http.calls_of("conversations.history")) == 2


@pytest.mark.unit
def test_slack_errors_reach_the_tool_result(mcp_server, http):
    http.add_channels()
    http.add("conversations.history", {"ok": False, "error": "missing_scope", "needed": "groups:history",
                                       "provided": "chat:write,channels:history"})
    assert call_error(mcp_server, "get_message", channel="C0HOREY0002", ts=TS) == (
        "SlackAPIError: Slack conversations.history failed: missing_scope (needed: groups:history, provided: "
        "chat:write,channels:history). Add the scope to the Slack app and reinstall it to the workspace.")


# endregion

# region list_channels


@pytest.mark.unit
def test_list_channels(mcp_server, http):
    http.add_channels()
    public = {"id": "C0HOREY0001", "name": "channel-horey", "is_private": False, "is_archived": False}
    private = {"id": "C0HOREY0002", "name": "channel-horey-private", "is_private": True, "is_archived": False}
    assert call(mcp_server, "list_channels") == {"channels": [public, private]}
    assert call(mcp_server, "list_channels", name_contains="#PRIVATE") == {"channels": [private]}
    assert call(mcp_server, "list_channels", limit=1) == {"channels": [public], "truncated": True}
    assert call_error(mcp_server, "list_channels", limit=1001) == \
        "ValueError: limit must be between 1 and 1000, got 1001"


@pytest.mark.unit
def test_list_channels_star_sorted_by_name(tmp_path, http):
    mcp_server = server(tmp_path, {"bearer_token": TOKEN, "readable_channels": ["*"]})
    # users.conversations answers channel-horey, channel-horey-private, channel-horey-other, channel-horey-archived.
    http.add_channels()
    assert [channel["name"] for channel in call(mcp_server, "list_channels")["channels"]] == \
        ["channel-horey", "channel-horey-other", "channel-horey-private"]
    assert [channel["name"] for channel in call(mcp_server, "list_channels", include_archived=True)["channels"]] == \
        ["channel-horey", "channel-horey-archived", "channel-horey-other", "channel-horey-private"]


# endregion

# region get_channel_messages


@pytest.mark.unit
def test_get_channel_messages_relative_start_time(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([alert(TS)]))
    started = time.time()
    result = call(mcp_server, "get_channel_messages", channel="#channel-horey", start_time="15m",
                  text_contains="SIMULATION")
    finished = time.time()

    params = history_calls(http)[0]
    assert started - 900 - 1 <= float(params["oldest"]) <= finished - 900 + 1
    assert started - 1 <= float(params["latest"]) <= finished + 1
    assert (params["channel"], params["inclusive"], params["limit"]) == ("C0HOREY0001", "true", 200)
    assert datetime.datetime.fromisoformat(result["start_time"]).timestamp() == pytest.approx(float(params["oldest"]))
    assert datetime.datetime.fromisoformat(result["end_time"]).timestamp() == pytest.approx(float(params["latest"]))
    assert result["channel"] == CHANNEL
    assert result["messages"] == [{
        "ts": TS, "time": "2026-01-01T00:00:00.000100+00:00", "author": "alert_system", "is_bot": True,
        "subtype": "bot_message", "text": ":red_circle:[FIRING:1] SIMULATION disk-horey\n:exclamation:body-horey",
        "permalink": "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"}]
    assert (result["scanned"], result["complete"]) == (1, True)
    assert "next_end_time" not in result and "truncated" not in result


@pytest.mark.unit
def test_get_channel_messages_iso_times(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([]))
    result = call(mcp_server, "get_channel_messages", channel="C0HOREY0001", start_time="2026-01-01T00:00:00Z",
                  end_time="2026-01-01T02:00:00+01:00", limit=10)
    assert history_calls(http)[0] == {"channel": "C0HOREY0001", "inclusive": "true", "limit": 10,
                                      "oldest": "1767225600.000000", "latest": "1767229200.000000"}
    assert (result["start_time"], result["end_time"]) == ("2026-01-01T00:00:00+00:00", "2026-01-01T01:00:00+00:00")
    assert (result["messages"], result["scanned"], result["complete"]) == ([], 0, True)


@pytest.mark.unit
@pytest.mark.parametrize("arguments, error", [
    ({"start_time": "2026-01-02", "end_time": "2026-01-01"},
     "ValueError: start_time 2026-01-02T00:00:00+00:00 is after end_time 2026-01-01T00:00:00+00:00"),
    ({"start_time": "yesterday-horey"}, "ValueError: Time expected as a duration (15m, 2h, 7d) or ISO 8601"),
    ({"limit": 201}, "ValueError: limit must be between 1 and 200, got 201"),
])
def test_get_channel_messages_invalid_arguments(mcp_server, http, arguments, error):
    assert call_error(mcp_server, "get_channel_messages", channel="#channel-horey", **arguments).startswith(error)
    assert not http.calls


@pytest.mark.unit
def test_get_channel_messages_text_contains_is_case_insensitive(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([alert(ts_of(3), "[RESOLVED] SIMULATION disk-horey"),
                                            person(ts_of(2), "deploy-horey done"),
                                            alert(ts_of(1), "[FIRING:1] simulation disk-horey"),
                                            person(ts_of(0), "Simulation-horey drill")]))
    result = call(mcp_server, "get_channel_messages", channel="#channel-horey", start_time="2026-01-01",
                  end_time="2026-01-02", text_contains=" Simulation ")
    assert [message["ts"] for message in result["messages"]] == [ts_of(3), ts_of(1), ts_of(0)]
    assert [message["is_bot"] for message in result["messages"]] == [True, True, False]
    assert (result["scanned"], result["complete"]) == (4, True)


@pytest.mark.unit
def test_get_channel_messages_limit(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([alert(ts_of(minute)) for minute in (5, 4, 3)], "cursor-horey"),
             page([alert(ts_of(minute)) for minute in (2, 1)]))
    result = call(mcp_server, "get_channel_messages", channel="#channel-horey", start_time="2026-01-01",
                  end_time="2026-01-02", text_contains="firing", limit=2)
    assert [message["ts"] for message in result["messages"]] == [ts_of(5), ts_of(4)]
    assert (result["scanned"], result["complete"], result["next_end_time"]) == (2, False, before(ts_of(4)))
    assert len(history_calls(http)) == 1


@pytest.mark.unit
def test_get_channel_messages_scan_budget(mcp_server, http, monkeypatch):
    monkeypatch.setattr("horey.slack_api.mcp_tools.MAX_SCAN_MESSAGES", 3)
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([alert(ts_of(minute)) for minute in (5, 4, 3, 2, 1)]))
    result = call(mcp_server, "get_channel_messages", channel="#channel-horey", start_time="2026-01-01",
                  end_time="2026-01-02", text_contains="missing-horey")
    assert (result["messages"], result["scanned"], result["complete"]) == ([], 3, False)
    assert result["next_end_time"] == before(ts_of(3))
    assert history_calls(http)[0]["limit"] == 3

    # The continuation: end_time=next_end_time.
    http.responses["conversations.history"] = [page([alert(ts_of(minute)) for minute in (2, 1)])]
    result = call(mcp_server, "get_channel_messages", channel="#channel-horey", start_time="2026-01-01",
                  end_time=result["next_end_time"], text_contains="missing-horey")
    # 1 microsecond before the last message read (minute 3): the inclusive bound does not read it again.
    assert history_calls(http)[1]["latest"] == "1767225780.000099"
    assert (result["scanned"], result["complete"]) == (2, True)


@pytest.mark.unit
def test_get_channel_messages_size_cap(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([alert(ts_of(minute), body="x" * 1400) for minute in range(30, 0, -1)]))
    result = call(mcp_server, "get_channel_messages", channel="#channel-horey", start_time="2026-01-01",
                  end_time="2026-01-02", limit=30)
    assert result["truncated"] is True
    assert result["scanned"] == 30
    assert 0 < len(result["messages"]) < 30
    assert len(json.dumps(result)) < 21000
    assert result["complete"] is False
    assert result["next_end_time"] == before(result["messages"][-1]["ts"])


# endregion

# region get_message


@pytest.mark.unit
def test_get_message_found(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.history", page([alert(TS)]))
    result = call(mcp_server, "get_message", channel="C0HOREY0001", ts=TS)
    assert result == {"found": True, "channel": CHANNEL, "message": {
        "ts": TS, "time": "2026-01-01T00:00:00.000100+00:00", "author": "alert_system", "is_bot": True,
        "subtype": "bot_message", "text": ":red_circle:[FIRING:1] SIMULATION disk-horey\n:exclamation:body-horey",
        "permalink": "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"}}
    assert history_calls(http) == [{"channel": "C0HOREY0001", "oldest": TS, "latest": TS, "inclusive": "true",
                                    "limit": 1}]


@pytest.mark.unit
def test_get_message_not_found(mcp_server, http):
    http.add_channels()
    http.add("conversations.history", page([]))
    assert call(mcp_server, "get_message", channel="#channel-horey", ts=TS) == {
        "found": False, "channel": CHANNEL,
        "hint": "not in the channel history: a deleted message, a thread reply (use slack_api_get_thread_replies "
                "with the parent ts) or a wrong ts"}


@pytest.mark.unit
@pytest.mark.parametrize("ts", ["1767225600.0001", "1767225600", "ts-horey", ""])
def test_get_message_invalid_ts(mcp_server, http, ts):
    assert call_error(mcp_server, "get_message", channel="C0HOREY0001", ts=ts).startswith(
        "ValueError: ts must be a Slack message ts like 1767225600.000100")
    assert not http.calls


# endregion

# region get_thread_replies


@pytest.mark.unit
def test_get_thread_replies(mcp_server, http):
    http.add_channels()
    http.add_auth()
    parent = dict(person(TS, "parent-horey"), thread_ts=TS, reply_count=2)
    replies = [dict(person(ts_of(minute), f"reply-horey-{minute}"), thread_ts=TS) for minute in (1, 2)]
    http.add("conversations.replies", page([parent, replies[0]], "cursor-horey"), page([parent, replies[1]]))
    result = call(mcp_server, "get_thread_replies", channel="#channel-horey", thread_ts=TS, limit=10)
    assert [message["text"] for message in result["messages"]] == ["parent-horey", "reply-horey-1", "reply-horey-2"]
    assert result["messages"][0]["reply_count"] == 2
    assert result["messages"][1]["permalink"] == \
        f"https://horey.slack.com/archives/C0HOREY0001/p{ts_of(1).replace('.', '')}?thread_ts={TS}&cid=C0HOREY0001"
    assert (result["channel"], result["complete"]) == (CHANNEL, True)
    assert [call_["params"] for call_ in http.calls_of("conversations.replies")] == [
        {"channel": "C0HOREY0001", "ts": TS, "limit": 10},
        {"channel": "C0HOREY0001", "ts": TS, "limit": 10, "cursor": "cursor-horey"}]


@pytest.mark.unit
def test_get_thread_replies_limit(mcp_server, http):
    http.add_channels()
    http.add_auth()
    http.add("conversations.replies", page([dict(person(ts_of(minute), "text-horey"), thread_ts=TS)
                                            for minute in range(3)], "cursor-horey"))
    result = call(mcp_server, "get_thread_replies", channel="#channel-horey", thread_ts=TS, limit=2)
    assert (len(result["messages"]), result["complete"]) == (2, False)
    assert call_error(mcp_server, "get_thread_replies", channel="#channel-horey", thread_ts=TS, limit=501) == \
        "ValueError: limit must be between 1 and 500, got 501"
    assert call_error(mcp_server, "get_thread_replies", channel="#channel-horey", thread_ts="ts-horey").startswith(
        "ValueError: thread_ts must be a Slack message ts")


# endregion

# region send_message


@pytest.mark.unit
def test_send_message_then_get_message(mcp_server, http):
    http.add("chat.postMessage", {"ok": True, "channel": "C0HOREY0001", "ts": TS, "message": {"ts": TS}})
    http.add_auth()
    sent = call(mcp_server, "send_message", channel="#channel-horey", header="header-horey", text="text-horey",
                links={"Runbook": "https://horey.com/runbook-horey"}, message_type="WARNING")
    assert sent == {"channel": "C0HOREY0001", "ts": TS,
                    "permalink": "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"}
    body = http.calls_of("chat.postMessage")[0]["body"]
    assert (body["channel"], body["username"], body["icon_emoji"]) == ("#channel-horey", "horey", ":warning:")
    assert body["blocks"][1] == {"type": "section", "text": {"type": "mrkdwn",
                                                             "text": "<https://horey.com/runbook-horey|Runbook>"}}

    # The delivery proof: the returned channel and ts.
    http.add_channels()
    http.add("conversations.history", page([{"type": "message", "subtype": "bot_message", "ts": TS,
                                             "bot_id": "B0HOREY0001", "username": "horey", "text": "",
                                             "blocks": body["blocks"], "attachments": body["attachments"]}]))
    found = call(mcp_server, "get_message", channel=sent["channel"], ts=sent["ts"])
    assert found["found"] is True
    assert found["message"]["text"] == (":large_yellow_circle:header-horey\nRunbook (https://horey.com/runbook-horey)\n"
                                        ":mega:text-horey")


@pytest.mark.unit
def test_send_message_failure_raises(mcp_server, http):
    http.add("chat.postMessage", {"ok": False, "error": "not_in_channel"})
    assert call_error(mcp_server, "send_message", channel="#channel-horey", header="header-horey") == \
        "SlackAPIError: Slack chat.postMessage failed: not_in_channel. Invite the app to the channel (/invite @<app>)."


@pytest.mark.unit
def test_send_message_without_permalink(mcp_server, http):
    http.add("chat.postMessage", {"ok": True, "channel": "C0HOREY0001", "ts": TS})
    http.add("auth.test", {"ok": False, "error": "internal_error"})
    assert call(mcp_server, "send_message", channel="#channel-horey", header="header-horey") == \
        {"channel": "C0HOREY0001", "ts": TS, "permalink": None}


@pytest.mark.unit
def test_send_message_webhook(tmp_path, http):
    mcp_server = server(tmp_path, {"webhook_url": "https://hooks.horey.com/services/webhook-horey"})
    http.add("webhook", http.response(text="ok"))
    assert call(mcp_server, "send_message", channel="#channel-horey", header="header-horey") == \
        {"sent": True, "channel": None, "ts": None}


# endregion
