"""
Okta API config.

Two auth modes, exactly one of them configured:
* api_token: an Okta API token, sent as "Authorization: SSWS <token>".
* service_app: an OAuth 2.0 API service app, client credentials with private_key_jwt client authentication:
  client_id and exactly one of private_key / private_key_file_path.

Error messages name the configuration keys, never their values: the token and the private key are secrets.
"""

import re
from urllib.parse import urlsplit

from horey.configuration_policy.configuration_policy import ConfigurationPolicy

# pylint: disable= missing-function-docstring

DEFAULT_SCOPES = ["okta.users.read", "okta.groups.read", "okta.apps.read", "okta.logs.read"]
DEFAULT_REQUEST_TIMEOUT_SECONDS = 60
AUTH_MODE_API_TOKEN = "api_token"
AUTH_MODE_SERVICE_APP = "service_app"
SERVICE_APP_KEYS = ("client_id", "private_key", "private_key_file_path", "private_key_id")
PRIVATE_KEY_KEYS = ("private_key", "private_key_file_path")
ORG_URL_FORMAT = "org_url must be https://<host>[:<port>] without a path, query or fragment, e.g. https://org-horey.okta.com"


class OktaAPIConfigurationPolicy(ConfigurationPolicy):
    """
    Main class

    """

    ENVIRON_ATTRIBUTE_PREFIX = "horey_okta_api_"

    def __init__(self):
        self._org_url = None
        self._api_token = None
        self._client_id = None
        self._private_key = None
        self._private_key_file_path = None
        self._private_key_id = None
        self._scopes = list(DEFAULT_SCOPES)
        self._request_timeout_seconds = DEFAULT_REQUEST_TIMEOUT_SECONDS

        super().__init__()

    @staticmethod
    def _optional_string(name: str, value: object) -> str | None:
        """
        A string setting: stripped, "" is not set. The error names the key and the type, never the value.

        :param name: the configuration key.
        :param value:
        :return:
        """

        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"{name} must be a string, received type: {type(value).__name__}")
        return value.strip() or None

    @property
    def org_url(self) -> str:
        """
        The Okta org URL, e.g. "https://org-horey.okta.com". Required.

        :return:
        """

        if self._org_url is None:
            raise ValueError("org_url was not set")
        return self._org_url

    @org_url.setter
    def org_url(self, value):
        if not isinstance(value, str):
            raise ValueError(f"{ORG_URL_FORMAT}, received type: {type(value).__name__}")

        value = value.strip().rstrip("/")
        if not value.startswith("https://"):
            raise ValueError(ORG_URL_FORMAT)

        parts = urlsplit(value)
        try:
            port = parts.port
        except ValueError:
            port = -1
        if (not parts.hostname or port == -1 or parts.username is not None or parts.password is not None
                or value != f"https://{parts.netloc}"):
            raise ValueError(ORG_URL_FORMAT)

        self._org_url = value

    @property
    def api_token(self) -> str | None:
        """
        Okta API token, sent as "Authorization: SSWS <token>". A secret: never logged.

        :return:
        """

        return self._api_token

    @api_token.setter
    def api_token(self, value):
        self._api_token = self._optional_string("api_token", value)

    @property
    def client_id(self) -> str | None:
        """
        Client ID of the OAuth 2.0 API service app (client credentials + private_key_jwt).

        :return:
        """

        return self._client_id

    @client_id.setter
    def client_id(self, value):
        self._client_id = self._optional_string("client_id", value)

    @property
    def private_key(self) -> str | None:
        """
        PEM private key text of the service app. A secret: never logged.

        :return:
        """

        return self._private_key

    @private_key.setter
    def private_key(self, value):
        self._private_key = self._optional_string("private_key", value)

    @property
    def private_key_file_path(self) -> str | None:
        """
        Path to the PEM private key file of the service app. Alternative to private_key, read on the first token
        request.

        :return:
        """

        return self._private_key_file_path

    @private_key_file_path.setter
    def private_key_file_path(self, value):
        self._private_key_file_path = self._optional_string("private_key_file_path", value)

    @property
    def private_key_id(self) -> str | None:
        """
        "kid" of the service app public key registered in Okta. Sent in the client assertion header when set.

        :return:
        """

        return self._private_key_id

    @private_key_id.setter
    def private_key_id(self, value):
        self._private_key_id = self._optional_string("private_key_id", value)

    @property
    def scopes(self) -> list[str]:
        """
        The scopes the service app token is requested with.

        :return:
        """

        return self._scopes

    @scopes.setter
    def scopes(self, value):
        if value is None:
            self._scopes = list(DEFAULT_SCOPES)
            return

        if isinstance(value, str):
            value = re.split(r"[\s,]+", value.strip())

        if not isinstance(value, (list, tuple)):
            raise ValueError(f"scopes must be a list of strings or a comma or space separated string, "
                             f"received type: {type(value).__name__}")

        scopes = []
        for entry in value:
            if not isinstance(entry, str):
                raise ValueError(f"scopes entries must be strings, received type: {type(entry).__name__}")
            if entry.strip():
                scopes.append(entry.strip())

        if not scopes:
            raise ValueError("scopes must not be empty")
        self._scopes = scopes

    @property
    def request_timeout_seconds(self) -> int:
        """
        Timeout of every HTTP request.

        :return:
        """

        return self._request_timeout_seconds

    @request_timeout_seconds.setter
    def request_timeout_seconds(self, value):
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())

        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError(f"request_timeout_seconds must be a positive integer, received: {value!r}")

        self._request_timeout_seconds = value

    def validate(self) -> None:
        """
        org_url is set and exactly one auth mode is configured: api_token, or client_id with exactly one of
        private_key / private_key_file_path.

        :return: None, raises ValueError naming the keys, never their values.
        """

        _ = self.org_url

        service_app_keys = [name for name in SERVICE_APP_KEYS if getattr(self, f"_{name}") is not None]
        if self._api_token is not None:
            if service_app_keys:
                raise ValueError(f"Configure exactly one auth mode: api_token, or client_id with private_key or "
                                 f"private_key_file_path. Both are set: api_token and {', '.join(service_app_keys)}")
            return

        if self._client_id is None:
            if service_app_keys:
                raise ValueError(f"{', '.join(service_app_keys)} set without client_id: the service app auth mode "
                                 f"needs client_id with private_key or private_key_file_path")
            raise ValueError("No auth mode configured: set api_token, or client_id with private_key or "
                             "private_key_file_path")

        key_sources = [name for name in PRIVATE_KEY_KEYS if getattr(self, f"_{name}") is not None]
        if len(key_sources) != 1:
            raise ValueError(f"client_id needs exactly one of private_key / private_key_file_path, "
                             f"{'both are' if key_sources else 'none is'} set")

    def auth_mode(self) -> str:
        """
        The configured auth mode.

        :return: "api_token" or "service_app". Raises ValueError when the configuration is not valid.
        """

        self.validate()
        return AUTH_MODE_API_TOKEN if self._api_token is not None else AUTH_MODE_SERVICE_APP
