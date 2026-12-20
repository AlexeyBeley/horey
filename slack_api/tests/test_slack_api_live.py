"""
Testing horey.slack_api against the real Slack API: sends a message to the test channel, then reads it back.
Never part of -m unit: run it explicitly with -m slack_live, only against a test channel.
Uses the ignore directory configuration, read inside the test, as test_slack_api.py does.

"""

import os
import uuid

import pytest

from horey.common_utils.common_utils import CommonUtils
from horey.slack_api.mcp_formatting import summarize_message
from horey.slack_api.slack_api import SlackAPI
from horey.slack_api.slack_api_configuration_policy import SlackAPIConfigurationPolicy
from horey.slack_api.slack_message import SlackMessage

# pylint: disable= missing-function-docstring

IGNORE_DIR_PATH = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "ignore"))


@pytest.mark.slack_live
def test_send_message_then_get_message(request):
    if "slack_live" not in (request.config.option.markexpr or ""):
        pytest.skip("Calls the real Slack API: run it explicitly with -m slack_live, only against a test channel")

    configuration_file_path = os.path.join(IGNORE_DIR_PATH, "slack_api_configuration_values.py")
    mock_values_file_path = os.path.join(IGNORE_DIR_PATH, "slack_api_mock_values.py")
    if not os.path.isfile(configuration_file_path) or not os.path.isfile(mock_values_file_path):
        pytest.skip(f"Needs slack_api_configuration_values.py and slack_api_mock_values.py in {IGNORE_DIR_PATH}")

    configuration = SlackAPIConfigurationPolicy()
    configuration.configuration_file_full_path = configuration_file_path
    configuration.init_from_file()
    if not configuration.bearer_token:
        pytest.skip("Needs bearer_token: a webhook returns no ts to read the message back")
    dst_channel = CommonUtils.load_object_from_module(mock_values_file_path, "main")["dst_channel"]
    # Only the test channel is readable, whatever the configuration file says.
    configuration.readable_channels = [dst_channel]
    slack_api = SlackAPI(configuration=configuration)

    header_text = f"horey.slack_api live test {uuid.uuid4()}"
    message = SlackMessage(SlackMessage.Types.INFO)
    block = SlackMessage.HeaderBlock()
    block.text = header_text
    message.add_block(block)
    message.src_username = "slack_api"
    message.dst_channel = dst_channel

    sent = slack_api.send_message(message)
    assert sent["channel"] and sent["ts"]

    found = slack_api.get_message(sent["channel"], sent["ts"])
    assert found is not None, sent
    summary = summarize_message(found, sent["channel"], slack_api.auth_test()["url"])
    assert header_text in summary["text"]
    assert summary["permalink"] == slack_api.permalink(sent["channel"], sent["ts"])
