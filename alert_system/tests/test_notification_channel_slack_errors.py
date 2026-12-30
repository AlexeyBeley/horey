"""
Testing NotificationChannelSlack error handling offline: SlackAPI.send_message is replaced, nothing is sent.
Not using the conftest fixtures: they need the ignore directory.

"""

import logging

import pytest

from horey.alert_system.lambda_package.notification import Notification
from horey.alert_system.notification_channels.notification_channel_slack import (
    NotificationChannelSlack, NotificationChannelSlackConfigurationPolicy)
from horey.slack_api.slack_api import SlackAPIError
from horey.slack_api.slack_message import SlackMessage

# pylint: disable= missing-function-docstring

TOKEN = "xoxb-token-horey"
MONITORING_CHANNEL = "#channel-horey-monitoring"
CHANNELS = ["#channel-horey-1", "#channel-horey-2"]


class FakeSendMessage:
    """
    Replaces SlackAPI.send_message: records the messages, raises the error configured for their channel.

    """

    def __init__(self, errors: dict[str, Exception]) -> None:
        self.errors = errors
        self.messages: list[SlackMessage] = []

    def __call__(self, message: SlackMessage) -> dict[str, str]:
        self.messages.append(message)
        error = self.errors.get(message.dst_channel, self.errors.get("*"))
        if error is not None:
            raise error
        return {"channel": "C0HOREY0001", "ts": "1767225600.000100"}

    @property
    def channels(self) -> list[str]:
        return [message.dst_channel for message in self.messages]


def notification_channel(errors: dict[str, Exception]) -> tuple[NotificationChannelSlack, FakeSendMessage]:
    configuration = NotificationChannelSlackConfigurationPolicy()
    configuration.bearer_token = TOKEN
    configuration.tag_to_channel_mapping = {Notification.ALERT_SYSTEM_SELF_MONITORING_ROUTING_TAG: MONITORING_CHANNEL,
                                            "tag-horey": CHANNELS}
    channel = NotificationChannelSlack(configuration)
    fake = FakeSendMessage(errors)
    channel.slack_api.send_message = fake
    return channel, fake


def notification() -> Notification:
    ret = Notification()
    ret.type = Notification.Types.WARNING
    ret.header = "header-horey"
    ret.text = "text-horey"
    ret.routing_tags = ["tag-horey"]
    return ret


def slack_message(dst_channel: str = CHANNELS[0]) -> SlackMessage:
    return NotificationChannelSlack.generate_slack_message(SlackMessage.Types.WARNING, "header-horey", "text-horey",
                                                           None, None, dst_channel)


@pytest.mark.unit
def test_send_raises_the_original_exception_and_reports_it_once(caplog):
    error = SlackAPIError("chat.postMessage", "invalid_auth")
    channel, fake = notification_channel({"*": error})
    with pytest.raises(SlackAPIError) as error_info:
        channel.send(slack_message())
    assert error_info.value is error
    # The monitoring channel post fails too: attempted once, no recursion.
    assert fake.channels == [CHANNELS[0], MONITORING_CHANNEL]
    assert "Failed to report the Slack error to the alert system monitoring channel" in caplog.messages


@pytest.mark.unit
def test_send_reports_to_the_monitoring_channel():
    channel, fake = notification_channel({CHANNELS[0]: SlackAPIError("chat.postMessage", "not_in_channel")})
    with pytest.raises(SlackAPIError):
        channel.send(slack_message())
    assert fake.channels == [CHANNELS[0], MONITORING_CHANNEL]
    assert fake.messages[1].message_type == SlackMessage.Types.CRITICAL


@pytest.mark.unit
def test_notify_alert_system_error_does_not_report_its_own_failure():
    error = SlackAPIError("chat.postMessage", "channel_not_found")
    channel, fake = notification_channel({"*": error})
    with pytest.raises(SlackAPIError) as error_info:
        channel.notify_alert_system_error(notification())
    assert error_info.value is error
    assert fake.channels == [MONITORING_CHANNEL]


@pytest.mark.unit
def test_notify_tries_every_channel_and_raises_the_first_error(caplog):
    error = SlackAPIError("chat.postMessage", "not_in_channel")
    channel, fake = notification_channel({CHANNELS[0]: error})
    with pytest.raises(SlackAPIError) as error_info:
        channel.notify(notification())
    assert error_info.value is error
    assert fake.channels == [CHANNELS[0], MONITORING_CHANNEL, CHANNELS[1]]
    assert any(record.levelno == logging.ERROR and "Failed to send the notification to Slack channel "
               "'#channel-horey-1': SlackAPIError: Slack chat.postMessage failed: not_in_channel" in record.getMessage()
               for record in caplog.records)


@pytest.mark.unit
def test_notify_raises_the_first_of_several_errors():
    errors = {CHANNELS[0]: SlackAPIError("chat.postMessage", "not_in_channel"),
              CHANNELS[1]: SlackAPIError("chat.postMessage", "is_archived")}
    channel, fake = notification_channel(errors)
    with pytest.raises(SlackAPIError) as error_info:
        channel.notify(notification())
    assert error_info.value is errors[CHANNELS[0]]
    assert fake.channels == [CHANNELS[0], MONITORING_CHANNEL, CHANNELS[1], MONITORING_CHANNEL]


@pytest.mark.unit
def test_notify_succeeds():
    channel, fake = notification_channel({})
    assert channel.notify(notification()) is True
    assert fake.channels == CHANNELS


@pytest.mark.unit
def test_monitoring_text_has_the_slack_error_and_not_the_token(caplog):
    channel, fake = notification_channel({CHANNELS[0]: SlackAPIError("chat.postMessage", "not_in_channel")})
    with pytest.raises(SlackAPIError):
        channel.notify(notification())
    monitoring_request = fake.messages[1].generate_send_request()
    assert "Slack error: not_in_channel, channel: #channel-horey-1" in monitoring_request
    assert "Invite the app to the channel" in monitoring_request
    assert TOKEN not in monitoring_request
    assert TOKEN not in caplog.text


@pytest.mark.unit
def test_monitoring_text_of_other_errors():
    channel, fake = notification_channel({CHANNELS[0]: RuntimeError("error-horey")})
    with pytest.raises(RuntimeError):
        channel.send(slack_message())
    assert "Error: RuntimeError, channel: #channel-horey-1" in fake.messages[1].generate_send_request()
