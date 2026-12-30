"""
JFrog API configuration policy.

"""

from horey.configuration_policy.configuration_policy import ConfigurationPolicy


class JFrogAPIConfigurationPolicy(ConfigurationPolicy):
    """
    Configuration of the JFrog Artifactory API client. One configuration per Artifactory instance.

    """

    DEFAULT_DOCKER_V2_URL_TEMPLATE = "{url}/artifactory/api/docker/{repo_key}/v2"

    def __init__(self):
        self._url = None
        self._token = None
        self._user = None
        self._docker_v2_url_template = None
        self._timeout = None
        self._no_check_certificate = None

        super().__init__()

    @property
    def url(self):
        if self._url is None:
            raise ValueError("url was not set")
        return self._url

    @url.setter
    def url(self, value):
        """
        Artifactory instance base url, without the /artifactory context, e.g. https://artifactory.horey.com

        @param value:
        @return:
        """

        if not isinstance(value, str):
            raise ValueError(
                f"url must be string received {value} of type: {type(value)}"
            )

        value = value.rstrip("/")
        if value.endswith("/artifactory"):
            value = value[:-len("/artifactory")]
        self._url = value

    @property
    def token(self):
        if self._token is None:
            raise ValueError("token was not set")
        return self._token

    @token.setter
    def token(self, value):
        """
        Access token (identity or scoped token), sent as "Authorization: Bearer <token>".

        @param value:
        @return:
        """

        if not isinstance(value, str):
            raise ValueError(
                f"token must be string received {value} of type: {type(value)}"
            )

        self._token = value

    @property
    def user(self):
        return self._user

    @user.setter
    def user(self, value):
        """
        Optional. User name for the Docker registry token exchange (basic auth user + token),
        used only when the registry rejects the Bearer access token with a Docker token challenge.

        @param value:
        @return:
        """

        if value is not None and not isinstance(value, str):
            raise ValueError(
                f"user must be string received {value} of type: {type(value)}"
            )

        self._user = value

    @property
    def docker_v2_url_template(self):
        if self._docker_v2_url_template is None:
            return self.DEFAULT_DOCKER_V2_URL_TEMPLATE
        return self._docker_v2_url_template

    @docker_v2_url_template.setter
    def docker_v2_url_template(self, value):
        """
        Docker registry v2 API base url template, formatted with url and repo_key.
        Default: {url}/artifactory/api/docker/{repo_key}/v2 (repository path method).
        Subdomain method: e.g. https://{repo_key}.artifactory.horey.com/v2

        @param value:
        @return:
        """

        if value is not None and not isinstance(value, str):
            raise ValueError(
                f"docker_v2_url_template must be string received {value} of type: {type(value)}"
            )

        self._docker_v2_url_template = value.rstrip("/") if value else value

    @property
    def timeout(self):
        if self._timeout is None:
            return 60
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        """
        Requests timeout in seconds. Default 60.

        @param value:
        @return:
        """

        if value is not None and not isinstance(value, (int, float)):
            raise ValueError(
                f"timeout must be a number received {value} of type: {type(value)}"
            )

        self._timeout = value

    @property
    def no_check_certificate(self):
        if self._no_check_certificate is None:
            return False
        return self._no_check_certificate

    @no_check_certificate.setter
    def no_check_certificate(self, value):
        """
        Optional. True - do not validate the TLS certificate of the server (like curl -k / wget --no-check-certificate),
        e.g. when the url is artifactory.horey.com but the certificate was issued for another host name.
        Default False.

        @param value:
        @return:
        """

        if value is not None and not isinstance(value, bool):
            raise ValueError(
                f"no_check_certificate must be bool received {value} of type: {type(value)}"
            )

        self._no_check_certificate = value
