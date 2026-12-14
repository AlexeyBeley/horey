"""
Confluence API configuration policy.

"""

from horey.configuration_policy.configuration_policy import ConfigurationPolicy


class ConfluenceAPIConfigurationPolicy(ConfigurationPolicy):
    """
    Configuration of the Confluence API client.

    """

    def __init__(self):
        self._url = None
        self._user = None
        self._token = None

        super().__init__()

    @property
    def url(self):
        if self._url is None:
            raise ValueError("url was not set")
        return self._url

    @url.setter
    def url(self, value):
        """
        Confluence site url, e.g. https://org-horey.atlassian.net

        @param value:
        @return:
        """

        if not isinstance(value, str):
            raise ValueError(
                f"url must be string received {value} of type: {type(value)}"
            )

        self._url = value.rstrip("/")

    @property
    def user(self):
        if self._user is None:
            raise ValueError("user was not set")
        return self._user

    @user.setter
    def user(self, value):
        """
        Atlassian account email, e.g. user-horey@horey.com

        @param value:
        @return:
        """

        if not isinstance(value, str):
            raise ValueError(
                f"user must be string received {value} of type: {type(value)}"
            )

        self._user = value

    @property
    def token(self):
        if self._token is None:
            raise ValueError("token was not set")
        return self._token

    @token.setter
    def token(self, value):
        """
        Atlassian API token.

        @param value:
        @return:
        """

        if not isinstance(value, str):
            raise ValueError(
                f"token must be string received {value} of type: {type(value)}"
            )

        self._token = value
