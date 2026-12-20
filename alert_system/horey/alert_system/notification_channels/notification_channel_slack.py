"""
Notification Channel to send slack messages.

"""

import traceback

from horey.alert_system.lambda_package.notification import Notification
from horey.slack_api.slack_message import SlackMessage
from horey.slack_api.slack_api import SlackAPI, SlackAPIError
from horey.h_logger import get_logger

from horey.slack_api.slack_api_configuration_policy import SlackAPIConfigurationPolicy

logger = get_logger()

# pylint: disable= missing-function-docstring
class NotificationChannelSlackConfigurationPolicy(SlackAPIConfigurationPolicy):
    """
    Main class

    """

    def __init__(self):
        super().__init__()
        self._tag_to_channel_mapping = None
        self._notification_type = None

    @property
    def notification_type(self):
        return self._notification_type

    @notification_type.setter
    def notification_type(self, value):
        if isinstance(value, Notification.Types):
            value = value.value

        values = [val.value for val in Notification.Types.__members__.values()]
        if value not in values:
            raise ValueError(f"message_type must be one of {values}, received: {value}")
        self._notification_type = value

    @property
    def alert_system_monitoring_destination(self):
        return self.tag_to_channel_mapping.get(Notification.ALERT_SYSTEM_SELF_MONITORING_ROUTING_TAG)

    @property
    def tag_to_channel_mapping(self):
        return self._tag_to_channel_mapping

    @tag_to_channel_mapping.setter
    def tag_to_channel_mapping(self, value):
        if not isinstance(value, dict):
            raise ValueError(value)

        if not isinstance(value.get(Notification.ALERT_SYSTEM_SELF_MONITORING_ROUTING_TAG), str):
            raise ValueError(
                f"Key {Notification.ALERT_SYSTEM_SELF_MONITORING_ROUTING_TAG} is incorrect in mappings: {value}"
            )
        self._tag_to_channel_mapping = value


class NotificationChannelSlack:
    """
    Main class.

    """
    CONFIGURATION_FILE_NAME = "notification_channel_slack_configs.json"

    def __init__(self, configuration: NotificationChannelSlackConfigurationPolicy):
        config = SlackAPIConfigurationPolicy()
        config.init_from_policy(configuration, ignore_undefined=True)
        self.configuration = configuration
        self.slack_api = SlackAPI(configuration=config)

    def notify(self, notification: Notification):
        """
        Send the notification to relevant channels.

        @param notification:
        @return:
        """

        # Replace critical alerts to something lower if needed.
        # Save the heartattack to your Ops team!
        if notification.type == notification.Types.CRITICAL:
            notification_type_value = self.configuration.notification_type or notification.type.value
        else:
            notification_type_value = notification.type.value

        notification_type_possible_values = [val.value for val in Notification.Types.__members__.values()]
        if notification_type_value not in notification_type_possible_values:
            notification.text = (
                f"Error in notification type. Auto set to CRITICAL: "
                f"received {str(notification_type_value)} must be one of {notification_type_possible_values}.\n"
                f"Original message {notification.text}"
            )
            notification_type_value = Notification.Types.CRITICAL.value
        elif notification_type_value == Notification.Types.DEBUG.value:
            logger.info(f"Notification channel slack ignoring debug type notification: {notification.header}")
            return True

        base_text = notification.text
        if not notification.routing_tags:
            notification.routing_tags = [Notification.ALERT_SYSTEM_SELF_MONITORING_ROUTING_TAG]
            notification.text = (
                    "Warning: Routing tags were not set. Using system monitoring.\n"
                    + base_text
            )

        # A failing channel does not stop the others: the first failure is raised after all the channels were tried.
        errors = []
        for routing_tag in notification.routing_tags:
            try:
                dst_channels = self.map_routing_tag_to_channels(routing_tag)
            except self.UnknownTagError:
                dst_channels = self.map_routing_tag_to_channels(
                    Notification.ALERT_SYSTEM_SELF_MONITORING_ROUTING_TAG
                )
                notification.text = (
                        f"!!!WARNING!!!:\n Routing tag '{routing_tag}' has no mapping.\n"
                        f" Using system monitoring routing tag.\n\n" + base_text
                )

            for dst_channel in dst_channels:
                slack_message_type = getattr(
                    SlackMessage.Types, notification_type_value
                )
                slack_message = self.generate_slack_message(
                    slack_message_type,
                    notification.header,
                    notification.text,
                    notification.link,
                    notification.link_href,
                    dst_channel,
                )
                try:
                    self.send(slack_message)
                except Exception as exception_inst:
                    logger.error(f"Failed to send the notification to Slack channel '{dst_channel}': "
                                 f"{type(exception_inst).__name__}: {exception_inst}")
                    errors.append(exception_inst)

        if errors:
            raise errors[0]

        return True

    def map_routing_tag_to_channels(self, tag):
        """
        Find matching channels to this routing tag.

        @param tag:
        @return:
        """
        routes = self.configuration.tag_to_channel_mapping.get(tag)
        if routes is None:
            raise self.UnknownTagError(tag)

        if isinstance(routes, str):
            routes = [routes]

        return routes

    def notify_alert_system_error(self, notification: Notification):
        """
        Notify self monitoring problem.

        @param notification:
        @return:
        """

        slack_message = self.generate_slack_message(
            SlackMessage.Types.CRITICAL,
            notification.header,
            notification.text,
            notification.link,
            notification.link_href,
            self.configuration.alert_system_monitoring_destination,
        )
        # Not notifying again on failure: a failing monitoring channel would recurse forever.
        self.send(slack_message, notify_on_error=False)

    def send(self, slack_message, notify_on_error=True):
        """
        Send slack message to slack.
        On failure, report it to the alert system monitoring channel and raise the original exception.

        @param slack_message:
        @param notify_on_error: report a failure to the monitoring channel. False for the monitoring message itself.
        @return:
        """

        logger.info("Sending message to slack")
        try:
            self.slack_api.send_message(slack_message)
        except Exception as exception_inst:
            traceback_str = "".join(traceback.format_tb(exception_inst.__traceback__))
            logger.exception(traceback_str)

            if notify_on_error:
                try:
                    self.notify_alert_system_error(self.generate_send_error_notification(slack_message, exception_inst))
                except Exception:
                    logger.exception("Failed to report the Slack error to the alert system monitoring channel")
            raise

    @staticmethod
    def generate_send_error_notification(slack_message, exception_inst):
        """
        The monitoring channel notification of a failed send. A SlackAPIError adds the Slack error code, the
        destination channel and what to do. SlackAPIError messages never contain the token.

        @param slack_message:
        @param exception_inst:
        @return:
        """

        notification = Notification()
        notification.header = (
            "Alert system was not able to proceed the slack message"
        )
        if isinstance(exception_inst, SlackAPIError):
            notification.text = (f"Slack error: {exception_inst.error}, channel: {slack_message.dst_channel}\n"
                                 f"{exception_inst}\n"
                                 "See logs for more information")
        else:
            notification.text = (f"Error: {type(exception_inst).__name__}, channel: {slack_message.dst_channel}\n"
                                 "See logs for more information")
        return notification

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    @staticmethod
    def generate_slack_message(
            slack_message_type, header, text, link, link_href, dst_channel
    ):
        """
        Generate slack message to be sent.

        @param slack_message_type:
        @param header:
        @param text:
        @param link:
        @param link_href:
        @param dst_channel:
        @return:
        """

        if text is None:
            raise RuntimeError("Text param can not be None")

        message = SlackMessage(message_type=slack_message_type)
        block = SlackMessage.HeaderBlock()
        block.text = f"{slack_message_type.value}: {header}"
        message.add_block(block)

        attachment = SlackMessage.Attachment()
        attachment.text = text
        if link is not None:
            attachment.add_link(link_href, link)

        message.add_attachment(attachment)

        message.src_username = "alert_system"
        message.dst_channel = dst_channel
        return message

    class UnknownTagError(ValueError):
        """
        Can not find the tag in the routes mapping.

        """

def main():
    """
    Entrypoint used by NotificationChannels Factory to generate notification channels.

    :return:
    """

    config = NotificationChannelSlackConfigurationPolicy()
    config.init_from_file(NotificationChannelSlack.CONFIGURATION_FILE_NAME)

    return NotificationChannelSlack(config)
