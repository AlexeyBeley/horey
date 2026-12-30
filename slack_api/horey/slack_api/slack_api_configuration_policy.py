"""
Slack API config.

"""

from enum import Enum
from horey.configuration_policy.configuration_policy import ConfigurationPolicy

# pylint: disable= missing-function-docstring


class SlackAPIConfigurationPolicy(ConfigurationPolicy):
    """
    Main class

    """

    def __init__(self):
        self._webhook_url = None
        self._bearer_token = None
        self._readable_channels = None

        super().__init__()

    @property
    def webhook_url(self):
        return self._webhook_url

    @webhook_url.setter
    def webhook_url(self, value):
        if value is None:
            return

        if not isinstance(value, str):
            raise ValueError(
                f"webhook_url must be string received {value} of type: {type(value)}"
            )

        self._webhook_url = value

    @property
    def bearer_token(self):
        return self._bearer_token

    @bearer_token.setter
    def bearer_token(self, value):
        if not isinstance(value, str):
            raise ValueError(
                f"bearer_token must be string received {value} of type: {type(value)}"
            )

        self._bearer_token = value

    @property
    def readable_channels(self) -> list[str] | None:
        """
        Channels the read methods and MCP tools may read: names (without "#") or ids, ["*"] for every channel
        the Slack app is a member of. None (the default) disables reading.

        :return:
        """

        return self._readable_channels

    @readable_channels.setter
    def readable_channels(self, value):
        if value is None:
            self._readable_channels = None
            return

        if isinstance(value, str):
            value = [value]

        if not isinstance(value, (list, tuple)):
            raise ValueError(
                f"readable_channels must be a list of channel names or ids, received {value} of type: {type(value)}"
            )

        channels = []
        for entry in value:
            channel = entry.strip().removeprefix("#").strip() if isinstance(entry, str) else ""
            if not channel:
                raise ValueError(
                    f"readable_channels entries must be non empty channel names or ids, received: {entry!r}"
                )
            channels.append(channel)

        self._readable_channels = channels

    class Types(Enum):
        """
        Message types.

        """

        STABLE = 0
        WARNING = 1
        CRITICAL = 2
