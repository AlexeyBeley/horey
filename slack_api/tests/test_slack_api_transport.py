"""
Testing horey.slack_api SlackAPI offline: the transport, sending, channels, readable_channels and the read methods.
requests and time.sleep are replaced by the fake Slack of conftest.py.

"""

import json
import logging
import pickle
import re
import traceback
from typing import Any

import pytest
import requests

from horey.slack_api.slack_api import CHANNELS_CACHE_SECONDS, READING_DISABLED, SlackAPI, SlackAPIError
from horey.slack_api.slack_api_configuration_policy import SlackAPIConfigurationPolicy
from horey.slack_api.slack_message import SlackMessage

# pylint: disable= missing-function-docstring

TOKEN = "xoxb-token-horey"
WEBHOOK_URL = "https://hooks.horey.com/services/webhook-horey"
TS = "1767225600.000100"
HISTORY_PARAMETERS = {"channel": "C0HOREY0001"}
CHANNELS_FIRST = [{"id": "C0HOREY0001", "name": "channel-horey"}]
CHANNELS_ALL = CHANNELS_FIRST + [{"id": "C0HOREY0005", "name": "channel-horey-joined"}]


def slack_api(bearer_token: str | None = TOKEN, webhook_url: str | None = None,
              readable_channels: Any = None) -> SlackAPI:
    configuration = SlackAPIConfigurationPolicy()
    if bearer_token is not None:
        configuration.bearer_token = bearer_token
    configuration.webhook_url = webhook_url
    configuration.readable_channels = readable_channels
    return SlackAPI(configuration)


def slack_message(channel: str = "#channel-horey") -> SlackMessage:
    message = SlackMessage(SlackMessage.Types.INFO)
    block = SlackMessage.HeaderBlock()
    block.text = "header-horey"
    message.add_block(block)
    message.src_username = "horey"
    message.dst_channel = channel
    return message


def page(items: list[dict[str, Any]], next_cursor: str | None = "", key: str = "messages") -> dict[str, Any]:
    ret: dict[str, Any] = {"ok": True, key: items}
    if next_cursor is not None:
        ret["response_metadata"] = {"next_cursor": next_cursor}
    return ret


def messages(*numbers: int) -> list[dict[str, Any]]:
    return [{"type": "message", "ts": f"17672256{number:02d}.000100", "text": f"text-horey-{number}"} for number in numbers]


# region transport


@pytest.mark.unit
def test_ok_false_raises_with_method_error_and_hint(http):
    http.add("conversations.history", {"ok": False, "error": "not_in_channel"})
    with pytest.raises(SlackAPIError) as error_info:
        slack_api()._call("conversations.history", HISTORY_PARAMETERS)
    error = error_info.value
    assert (error.method, error.error, error.status_code) == ("conversations.history", "not_in_channel", 200)
    assert str(error) == ("Slack conversations.history failed: not_in_channel. "
                          "Invite the app to the channel (/invite @<app>).")
    assert http.calls == [{"http_method": "GET", "api_method": "conversations.history", "params": HISTORY_PARAMETERS,
                           "headers": {"Authorization": f"Bearer {TOKEN}"}, "timeout": 60}]


@pytest.mark.unit
def test_missing_scope_carries_needed_and_provided(http):
    http.add("conversations.history", {"ok": False, "error": "missing_scope", "needed": "channels:history",
                                       "provided": "chat:write"})
    with pytest.raises(SlackAPIError) as error_info:
        slack_api()._call("conversations.history", HISTORY_PARAMETERS)
    assert (error_info.value.needed, error_info.value.provided) == ("channels:history", "chat:write")
    assert str(error_info.value) == (
        "Slack conversations.history failed: missing_scope (needed: channels:history, provided: chat:write). "
        "Add the scope to the Slack app and reinstall it to the workspace.")


@pytest.mark.unit
@pytest.mark.parametrize("error", ["channel_not_found", "invalid_auth", "not_authed", "token_revoked",
                                   "account_inactive", "ratelimited"])
def test_errors_have_hints(http, error):
    http.add("conversations.history", {"ok": False, "error": error})
    with pytest.raises(SlackAPIError) as error_info:
        slack_api()._call("conversations.history", HISTORY_PARAMETERS)
    assert error_info.value.hint()
    assert str(error_info.value).endswith(error_info.value.hint())


@pytest.mark.unit
def test_token_is_never_in_errors_nor_logs(http, caplog):
    caplog.set_level(logging.DEBUG, logger="horey")
    http.add("chat.postMessage", {"ok": False, "error": "invalid_auth", "warning": "missing_charset"})
    http.add("conversations.history", http.response({"ok": False, "error": "ratelimited"}, 429, {"Retry-After": "1"}))
    http.add("users.conversations", requests.exceptions.ConnectionError("connection-horey"))
    api = slack_api(readable_channels=["*"])
    errors = []
    for call in (lambda: api.send_message(slack_message()),
                 lambda: api._call("conversations.history", HISTORY_PARAMETERS),
                 lambda: api.resolve_channel("channel-horey")):
        with pytest.raises(SlackAPIError) as error_info:
            call()
        errors.append(error_info.value)
    assert "Check bearer_token in the slack_api configuration" in str(errors[0])
    for text in [str(error) for error in errors] + ["".join(traceback.format_exception(error)) for error in errors]:
        assert TOKEN not in text
    assert TOKEN not in caplog.text
    assert {call["headers"]["Authorization"] for call in http.calls} == {f"Bearer {TOKEN}"}


@pytest.mark.unit
def test_non_200_raises_http_status(http):
    http.add("conversations.history", http.response({"error": "not found"}, 404))
    with pytest.raises(SlackAPIError, match=r"^Slack conversations.history failed: http_404\.$") as error_info:
        slack_api()._call("conversations.history", HISTORY_PARAMETERS)
    assert error_info.value.status_code == 404
    assert len(http.calls) == 1
    assert not http.sleeps


@pytest.mark.unit
def test_invalid_json_raises(http):
    http.add("auth.test", http.response(text="<html>horey</html>"))
    with pytest.raises(SlackAPIError, match="auth.test failed: invalid_response"):
        slack_api().auth_test()


@pytest.mark.unit
def test_warning_is_logged_at_debug_and_ignored(http, caplog):
    caplog.set_level(logging.DEBUG, logger="horey")
    http.add("auth.test", {"ok": True, "url": "https://horey.slack.com/", "warning": "missing_charset"})
    assert slack_api().auth_test()["url"] == "https://horey.slack.com/"
    assert [record.levelno for record in caplog.records if "missing_charset" in record.getMessage()] == [logging.DEBUG]


@pytest.mark.unit
def test_rate_limited_sleeps_retry_after_then_succeeds(http):
    http.add("conversations.history", http.response({"ok": False, "error": "ratelimited"}, 429, {"Retry-After": "2"}),
             page([]))
    assert slack_api()._call("conversations.history", HISTORY_PARAMETERS)["ok"] is True
    assert http.sleeps == [2]
    assert len(http.calls) == 2


@pytest.mark.unit
def test_rate_limited_three_times_raises_with_capped_sleeps(http):
    http.add("conversations.history",
             http.response({"ok": False, "error": "ratelimited"}, 429, {"Retry-After": "120"}))
    with pytest.raises(SlackAPIError) as error_info:
        slack_api()._call("conversations.history", HISTORY_PARAMETERS)
    assert (error_info.value.error, error_info.value.status_code, error_info.value.retry_after) == ("ratelimited", 429, 120)
    assert str(error_info.value) == ("Slack conversations.history failed: ratelimited (retry after 120s). "
                                     "Slack rate limit: retry later.")
    assert http.sleeps == [30, 30]
    assert len(http.calls) == 3


@pytest.mark.unit
def test_rate_limited_post_is_retried(http):
    # Slack did not process a request it answered with 429: posting it again can not duplicate the message.
    http.add("chat.postMessage", http.response({"ok": False, "error": "ratelimited"}, 429),
             {"ok": True, "channel": "C0HOREY0001", "ts": TS})
    assert slack_api().send_message(slack_message()) == {"channel": "C0HOREY0001", "ts": TS}
    assert http.sleeps == [1]
    assert len(http.calls) == 2


@pytest.mark.unit
def test_read_retries_connection_errors_and_5xx(http):
    http.add("conversations.history", requests.exceptions.ConnectionError("connection-horey"),
             http.response({"ok": False}, 503), page([]))
    assert slack_api()._call("conversations.history", HISTORY_PARAMETERS)["ok"] is True
    assert http.sleeps == [1, 2]
    assert len(http.calls) == 3


@pytest.mark.unit
def test_read_gives_up_after_two_retries(http):
    http.add("conversations.history", requests.exceptions.ReadTimeout("timeout-horey"))
    with pytest.raises(SlackAPIError) as error_info:
        slack_api()._call("conversations.history", HISTORY_PARAMETERS)
    assert error_info.value.error == "timeout"
    assert str(error_info.value) == ("Slack conversations.history failed: timeout. "
                                     "Slack could not be reached or failed: retry later.")
    assert http.sleeps == [1, 2]
    assert len(http.calls) == 3


@pytest.mark.unit
def test_post_message_is_not_retried_on_timeout_nor_5xx(http):
    api = slack_api()
    http.add("chat.postMessage", requests.exceptions.ReadTimeout("timeout-horey"))
    with pytest.raises(SlackAPIError, match="The message may have been posted: check the channel") as error_info:
        api.send_message(slack_message())
    assert error_info.value.error == "timeout"

    http.responses["chat.postMessage"] = [http.response({"ok": False}, 500)]
    with pytest.raises(SlackAPIError, match="The message may have been posted: check the channel") as error_info:
        api.send_message(slack_message())
    assert error_info.value.error == "http_500"
    assert len(http.calls_of("chat.postMessage")) == 2
    assert not http.sleeps


@pytest.mark.unit
@pytest.mark.parametrize("max_items, max_pages, expected, complete", [
    (10, 10, [1, 2, 3, 4, 5], True),
    (3, 10, [1, 2, 3], False),
    (4, 10, [1, 2, 3, 4], False),
    (5, 10, [1, 2, 3, 4, 5], True),
    (10, 2, [1, 2, 3, 4], False),
])
def test_paginate(http, max_items, max_pages, expected, complete):
    # Pages of 2 items: no page is fetched beyond the one holding the last expected item.
    http.add("conversations.history", page(messages(1, 2), "cursor-horey-1"), page(messages(3, 4), "cursor-horey-2"),
             page(messages(5), ""))
    items, items_complete = slack_api()._paginate("conversations.history", {"channel": "C0HOREY0001", "limit": 2},
                                                  "messages", max_items, max_pages)
    assert [item["text"] for item in items] == [f"text-horey-{number}" for number in expected]
    assert items_complete is complete
    pages = (len(expected) + 1) // 2
    assert [call["params"].get("cursor") for call in http.calls] == [None, "cursor-horey-1", "cursor-horey-2"][:pages]
    assert all(call["params"]["limit"] == 2 for call in http.calls)


@pytest.mark.unit
def test_paginate_without_response_metadata_is_one_page(http):
    http.add("users.conversations", page([{"id": "C0HOREY0001"}], None, key="channels"))
    assert slack_api()._paginate("users.conversations", {}, "channels", 10, 10) == ([{"id": "C0HOREY0001"}], True)


@pytest.mark.unit
def test_read_without_bearer_token_raises(http):
    api = slack_api(bearer_token=None, webhook_url=WEBHOOK_URL, readable_channels=["*"])
    for read in (api.auth_test, lambda: api.get_history("C0HOREY0001")):
        with pytest.raises(ValueError, match="bearer_token is not configured: reading needs a Slack app bot token"):
            read()
    assert not http.calls


@pytest.mark.unit
def test_slack_api_error_pickles():
    error = pickle.loads(pickle.dumps(SlackAPIError("conversations.history", "missing_scope", 200, "channels:history",
                                                    "chat:write")))
    assert (error.method, error.error, error.needed, error.provided) == ("conversations.history", "missing_scope",
                                                                         "channels:history", "chat:write")


# endregion

# region send


@pytest.mark.unit
def test_send_message_app_returns_channel_and_ts(http, caplog):
    caplog.set_level(logging.INFO, logger="horey")
    http.add("chat.postMessage", {"ok": True, "channel": "C0HOREY0001", "ts": TS, "message": {"ts": TS}})
    assert slack_api().send_message(slack_message()) == {"channel": "C0HOREY0001", "ts": TS}
    call = http.calls[0]
    assert (call["http_method"], call["api_method"], call["timeout"]) == ("POST", "chat.postMessage", 60)
    assert call["headers"] == {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json; charset=utf-8"}
    assert call["body"] == json.loads(slack_message().generate_send_request())
    assert "Sending message using Slack APP to '#channel-horey' from 'horey'" in caplog.messages
    assert f"Sent message using Slack APP to channel 'C0HOREY0001', ts '{TS}'" in caplog.messages


@pytest.mark.unit
def test_send_message_app_not_in_channel_raises(http):
    http.add("chat.postMessage", {"ok": False, "error": "not_in_channel"})
    with pytest.raises(SlackAPIError, match=re.escape("Slack chat.postMessage failed: not_in_channel. Invite the app")):
        slack_api().send_message(slack_message())


@pytest.mark.unit
def test_send_message_webhook(http):
    http.add("webhook", http.response(text="ok"))
    assert slack_api(bearer_token=None, webhook_url=WEBHOOK_URL).send_message(slack_message()) is True
    assert http.calls[0]["headers"] == {"Content-Type": "application/json"}
    assert http.calls[0]["body"]["channel"] == "#channel-horey"


@pytest.mark.unit
def test_send_message_webhook_error_hides_the_url(http, caplog):
    caplog.set_level(logging.DEBUG, logger="horey")
    http.add("webhook", http.response(status_code=404, text="channel_not_found"))
    with pytest.raises(SlackAPIError) as error_info:
        slack_api(bearer_token=None, webhook_url=WEBHOOK_URL).send_message(slack_message())
    error = error_info.value
    assert (error.method, error.error, error.status_code) == ("webhook", "channel_not_found", 404)
    assert str(error).startswith("Slack webhook failed: channel_not_found (HTTP 404). Check the channel id or name")
    assert WEBHOOK_URL not in str(error)
    assert WEBHOOK_URL not in caplog.text


@pytest.mark.unit
def test_send_message_webhook_error_body_is_cut(http):
    http.add("webhook", http.response(status_code=400, text="invalid_payload\n" + "x" * 500))
    with pytest.raises(SlackAPIError) as error_info:
        slack_api(bearer_token=None, webhook_url=WEBHOOK_URL).send_message(slack_message())
    assert error_info.value.error == "invalid_payload " + "x" * 184
    assert "\n" not in str(error_info.value)


@pytest.mark.unit
def test_send_message_webhook_connection_error_hides_the_url(http):
    http.add("webhook", requests.exceptions.ConnectionError(f"Max retries exceeded with url: {WEBHOOK_URL}"))
    with pytest.raises(SlackAPIError) as error_info:
        slack_api(bearer_token=None, webhook_url=WEBHOOK_URL).send_message(slack_message())
    assert error_info.value.error == "connection_error"
    assert "may have been posted" in str(error_info.value)
    assert WEBHOOK_URL not in "".join(traceback.format_exception(error_info.value))
    assert len(http.calls) == 1
    assert not http.sleeps


@pytest.mark.unit
def test_send_message_webhook_invalid_url_hides_the_url(http):
    http.add("webhook", requests.exceptions.InvalidURL(f"Invalid URL {WEBHOOK_URL}"))
    with pytest.raises(SlackAPIError) as error_info:
        slack_api(bearer_token=None, webhook_url=WEBHOOK_URL).send_message(slack_message())
    assert str(error_info.value) == ("Slack webhook failed: invalid_url. "
                                     "Check webhook_url in the slack_api configuration: it is not a valid URL.")
    assert WEBHOOK_URL not in "".join(traceback.format_exception(error_info.value))


@pytest.mark.unit
def test_send_message_without_token_nor_webhook_raises(http):
    with pytest.raises(ValueError, match="Neither bearer_token nor webhook_url is configured"):
        slack_api(bearer_token=None).send_message(slack_message())
    assert not http.calls


# endregion

# region channels


@pytest.mark.unit
@pytest.mark.parametrize("channel, expected", [
    ("C0HOREY0002", {"id": "C0HOREY0002", "name": "channel-horey-private"}),
    ("#channel-horey", {"id": "C0HOREY0001", "name": "channel-horey"}),
    ("Channel-Horey", {"id": "C0HOREY0001", "name": "channel-horey"}),
    (" #CHANNEL-HOREY-OTHER ", {"id": "C0HOREY0003", "name": "channel-horey-other"}),
    ("channel-horey-archived", {"id": "C0HOREY0004", "name": "channel-horey-archived"}),
])
def test_resolve_channel(http, channel, expected):
    http.add_channels()
    assert slack_api().resolve_channel(channel) == expected
    assert http.calls == [{"http_method": "GET", "api_method": "users.conversations",
                           "params": {"types": "public_channel,private_channel", "exclude_archived": "false",
                                      "limit": 999},
                           "headers": {"Authorization": f"Bearer {TOKEN}"}, "timeout": 60}]


@pytest.mark.unit
def test_resolve_channel_id_without_membership(http):
    http.add_channels()
    api = slack_api()
    assert api.resolve_channel("C0HOREY0009") == {"id": "C0HOREY0009", "name": None}
    assert len(http.calls) == 1


@pytest.mark.unit
def test_unknown_channel_name_refreshes_the_cache_once(http):
    http.add_channels()
    api = slack_api()
    api.resolve_channel("channel-horey")
    message = ("Channel 'channel-horey-missing' not found among the channels the Slack app is a member of. "
               "Invite the app to it, or pass the channel id.")
    with pytest.raises(ValueError, match=re.escape(message)):
        api.resolve_channel("channel-horey-missing")
    assert len(http.calls_of("users.conversations")) == 2


@pytest.mark.unit
def test_channel_joined_after_the_cache_load_is_found(http):
    http.add("users.conversations", page(CHANNELS_FIRST, key="channels"), page(CHANNELS_ALL, key="channels"))
    api = slack_api()
    assert api.resolve_channel("channel-horey")["id"] == "C0HOREY0001"
    assert api.resolve_channel("channel-horey-joined")["id"] == "C0HOREY0005"
    assert len(http.calls_of("users.conversations")) == 2


@pytest.mark.unit
@pytest.mark.parametrize("channel", ["D0HOREY0001", "#D0HOREY0001"])
def test_direct_message_ids_are_rejected(http, channel):
    with pytest.raises(ValueError, match="is a direct message: only public and private channels can be read"):
        slack_api().resolve_channel(channel)
    assert not http.calls


@pytest.mark.unit
def test_channel_cache_is_reused_then_expires(http):
    http.add_channels()
    api = slack_api()
    assert api.resolve_channel("#channel-horey")["id"] == "C0HOREY0001"
    assert api.resolve_channel("channel-horey-private")["id"] == "C0HOREY0002"
    assert api.resolve_channel("C0HOREY0003")["name"] == "channel-horey-other"
    assert len(http.calls_of("users.conversations")) == 1

    loaded_at, channels = api._channels_cache
    api._channels_cache = (loaded_at - CHANNELS_CACHE_SECONDS - 1, channels)
    api.resolve_channel("#channel-horey")
    assert len(http.calls_of("users.conversations")) == 2


@pytest.mark.unit
def test_list_member_channels(http):
    http.add_channels()
    channels = slack_api().list_member_channels()
    assert channels[0] == {"id": "C0HOREY0001", "name": "channel-horey", "is_private": False, "is_archived": False,
                           "num_members": 3, "topic": "topic-horey"}
    assert channels[1] == {"id": "C0HOREY0002", "name": "channel-horey-private", "is_private": True,
                           "is_archived": False}
    assert http.calls[0]["params"] == {"types": "public_channel,private_channel", "exclude_archived": "true",
                                       "limit": 999}


@pytest.mark.unit
def test_auth_test_is_cached(http):
    http.add_auth()
    api = slack_api()
    expected = {"team": "team-horey", "team_id": "T0HOREY0001", "url": "https://horey.slack.com/",
                "user_id": "U0HOREY0001", "bot_id": "B0HOREY0001"}
    assert api.auth_test() == expected
    assert api.auth_test() == expected
    assert len(http.calls) == 1


@pytest.mark.unit
def test_permalink(http):
    http.add_auth()
    api = slack_api()
    assert api.permalink("C0HOREY0001", TS) == "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"
    assert api.permalink("C0HOREY0001", TS, thread_ts=TS) == \
        "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"
    assert api.permalink("C0HOREY0001", TS, thread_ts="1767225500.000200") == (
        "https://horey.slack.com/archives/C0HOREY0001/p1767225600000100"
        "?thread_ts=1767225500.000200&cid=C0HOREY0001")
    assert len(http.calls) == 1


# endregion

# region readable_channels


@pytest.mark.unit
@pytest.mark.parametrize("value, expected", [
    (None, None),
    ("#channel-horey", ["channel-horey"]),
    ([" #channel-horey ", "C0HOREY0002", "*"], ["channel-horey", "C0HOREY0002", "*"]),
    (("channel-horey",), ["channel-horey"]),
    ([], []),
])
def test_readable_channels_configuration(value, expected):
    configuration = SlackAPIConfigurationPolicy()
    configuration.readable_channels = value
    assert configuration.readable_channels == expected


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", " # ", [""], ["channel-horey", 1], ["channel-horey", None],
                                   {"channel-horey": True}, 1])
def test_readable_channels_configuration_rejects_invalid_values(value):
    with pytest.raises(ValueError, match="readable_channels"):
        SlackAPIConfigurationPolicy().readable_channels = value


@pytest.mark.unit
def test_readable_channels_configuration_file(tmp_path):
    file_path = tmp_path / "slack_api_configuration.json"
    file_path.write_text(json.dumps({"bearer_token": TOKEN, "readable_channels": "#channel-horey"}))
    configuration = SlackAPIConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    configuration.init_from_file()
    assert configuration.readable_channels == ["channel-horey"]

    # Existing configuration files, without readable_channels, keep working: reading is disabled.
    file_path.write_text(json.dumps({"bearer_token": TOKEN, "webhook_url": WEBHOOK_URL}))
    configuration = SlackAPIConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    configuration.init_from_file()
    assert (configuration.bearer_token, configuration.webhook_url, configuration.readable_channels) == \
        (TOKEN, WEBHOOK_URL, None)


@pytest.mark.unit
def test_reading_is_disabled_by_default(http):
    api = slack_api()
    for read in (lambda: api.get_history("C0HOREY0001"), lambda: api.get_message("C0HOREY0001", TS),
                 lambda: api.get_replies("C0HOREY0001", TS), api.list_readable_channels,
                 lambda: api.resolve_readable_channel("#channel-horey"),
                 lambda: api.scan_history("C0HOREY0001", None, None, lambda _: True, 10)):
        with pytest.raises(ValueError, match=re.escape(READING_DISABLED)):
            read()
    assert not http.calls


@pytest.mark.unit
@pytest.mark.parametrize("readable_channels, channel_id", [
    (["*"], "C0HOREY0003"),
    (["Channel-Horey"], "C0HOREY0001"),
    (["C0HOREY0002"], "C0HOREY0002"),
    # Listed by id: allowed without membership, conversations.history answers not_in_channel.
    (["C0HOREY0009"], "C0HOREY0009"),
])
def test_check_channel_readable_allows(http, readable_channels, channel_id):
    http.add_channels()
    slack_api(readable_channels=readable_channels).check_channel_readable(channel_id)


@pytest.mark.unit
@pytest.mark.parametrize("readable_channels, channel_id, message", [
    (["channel-horey"], "C0HOREY0003", "Channel channel-horey-other is not in readable_channels of this configuration"),
    (["channel-horey"], "C0HOREY0009", "Channel C0HOREY0009 is not in readable_channels of this configuration"),
    (["C0horey0001"], "C0HOREY0001", "Channel channel-horey is not in readable_channels of this configuration"),
    (["*"], "C0HOREY0009", "Channel C0HOREY0009 is not a public or private channel the Slack app is a member of. "
                           "Invite the app to it (/invite @<app>)."),
])
def test_check_channel_readable_denies(http, readable_channels, channel_id, message):
    http.add_channels()
    with pytest.raises(ValueError, match=re.escape(message)):
        slack_api(readable_channels=readable_channels).check_channel_readable(channel_id)


@pytest.mark.unit
def test_read_methods_enforce_readable_channels(http):
    http.add_channels()
    api = slack_api(readable_channels=["channel-horey"])
    for read in (lambda: api.get_history("C0HOREY0003"), lambda: api.get_message("C0HOREY0003", TS),
                 lambda: api.get_replies("C0HOREY0003", TS),
                 lambda: api.scan_history("C0HOREY0003", None, None, lambda _: True, 10),
                 lambda: api.resolve_readable_channel("#channel-horey-other")):
        with pytest.raises(ValueError, match="Channel channel-horey-other is not in readable_channels"):
            read()
    assert {call["api_method"] for call in http.calls} == {"users.conversations"}


@pytest.mark.unit
def test_list_readable_channels(http):
    http.add_channels()
    api = slack_api(readable_channels=["channel-horey", "C0HOREY0002", "channel-horey-archived"])
    assert [channel["id"] for channel in api.list_readable_channels()] == ["C0HOREY0001", "C0HOREY0002"]
    assert [channel["id"] for channel in api.list_readable_channels(include_archived=True)] == \
        ["C0HOREY0001", "C0HOREY0002", "C0HOREY0004"]
    api.readable_channels = ["*"]
    assert len(api.list_readable_channels(include_archived=True)) == 4


# endregion

# region read


@pytest.mark.unit
def test_get_history(http):
    http.add("conversations.history", page(messages(3, 2), "cursor-horey"), page(messages(1), ""))
    api = slack_api(readable_channels=["C0HOREY0001"])
    history, complete = api.get_history("C0HOREY0001", oldest="1767225600.000000", latest="1767225900.000000",
                                        limit_per_page=2)
    assert [message["text"] for message in history] == ["text-horey-3", "text-horey-2", "text-horey-1"]
    assert complete is True
    assert http.calls[0]["params"] == {"channel": "C0HOREY0001", "inclusive": "true", "limit": 2,
                                       "oldest": "1767225600.000000", "latest": "1767225900.000000"}
    assert http.calls[1]["params"]["cursor"] == "cursor-horey"


@pytest.mark.unit
def test_get_history_stops_at_max_messages(http):
    http.add("conversations.history", page(messages(4, 3), "cursor-horey"), page(messages(2, 1), ""))
    history, complete = slack_api(readable_channels=["C0HOREY0001"]).get_history("C0HOREY0001", max_messages=1)
    assert [message["text"] for message in history] == ["text-horey-4"]
    assert complete is False
    assert len(http.calls_of("conversations.history")) == 1


@pytest.mark.unit
def test_scan_history_stops_at_the_limit_without_fetching_more_pages(http):
    http.add("conversations.history", page(messages(6, 5, 4), "cursor-horey"), page(messages(3, 2, 1), ""))
    scan = slack_api(readable_channels=["C0HOREY0001"]).scan_history(
        "C0HOREY0001", None, None, lambda message: message["text"] in ("text-horey-5", "text-horey-4"), limit=2)
    assert [message["text"] for message in scan.messages] == ["text-horey-5", "text-horey-4"]
    assert (scan.scanned, scan.complete, scan.oldest_scanned_ts) == (3, False, "1767225604.000100")
    assert len(http.calls) == 1
    assert http.calls[0]["params"]["limit"] == 200


@pytest.mark.unit
def test_scan_history_stops_at_the_scan_budget(http):
    http.add("conversations.history", page(messages(6, 5, 4), "cursor-horey"), page(messages(3, 2, 1), ""))
    scan = slack_api(readable_channels=["C0HOREY0001"]).scan_history(
        "C0HOREY0001", None, None, lambda message: message["text"] == "text-horey-1", limit=10, max_scan=4)
    assert (scan.messages, scan.scanned, scan.complete, scan.oldest_scanned_ts) == ([], 4, False, "1767225603.000100")
    assert http.calls[0]["params"]["limit"] == 4


@pytest.mark.unit
def test_scan_history_reaches_the_start_of_the_range(http):
    http.add("conversations.history", page(messages(3, 2), "cursor-horey"), page(messages(1), ""))
    api = slack_api(readable_channels=["C0HOREY0001"])
    scan = api.scan_history("C0HOREY0001", "1767225600.000000", None, lambda message: True, limit=3)
    assert ([message["text"] for message in scan.messages], scan.scanned, scan.complete) == \
        (["text-horey-3", "text-horey-2", "text-horey-1"], 3, True)
    http.responses["conversations.history"] = [page([], "")]
    assert api.scan_history("C0HOREY0001", None, None, lambda message: True, limit=3).complete is True


@pytest.mark.unit
def test_get_replies_parent_first_without_duplicates(http):
    parent = {"ts": "1767225600.000100", "thread_ts": "1767225600.000100", "reply_count": 2, "text": "parent-horey"}
    replies = [{"ts": f"17672256{number}.000100", "thread_ts": "1767225600.000100", "text": f"reply-horey-{number}"}
               for number in (10, 20)]
    http.add("conversations.replies", page([parent, replies[0]], "cursor-horey"), page([parent, replies[1]], ""))
    thread, complete = slack_api(readable_channels=["C0HOREY0001"]).get_replies("C0HOREY0001", "1767225600.000100")
    assert [message["text"] for message in thread] == ["parent-horey", "reply-horey-10", "reply-horey-20"]
    assert complete is True
    assert http.calls[0]["params"] == {"channel": "C0HOREY0001", "ts": "1767225600.000100", "limit": 200}


@pytest.mark.unit
def test_get_message(http):
    http.add("conversations.history", page([{"ts": TS, "text": "text-horey"}]), page([]),
             page([{"ts": "1767225600.000200"}]))
    api = slack_api(readable_channels=["C0HOREY0001"])
    assert api.get_message("C0HOREY0001", TS) == {"ts": TS, "text": "text-horey"}
    assert http.calls[0]["params"] == {"channel": "C0HOREY0001", "oldest": TS, "latest": TS, "inclusive": "true",
                                       "limit": 1}
    assert api.get_message("C0HOREY0001", TS) is None
    assert api.get_message("C0HOREY0001", TS) is None


# endregion
