"""
OpenBao API configuration policy
"""

from horey.configuration_policy.configuration_policy import ConfigurationPolicy

# pylint: disable= missing-function-docstring


class OpenBaoAPIConfigurationPolicy(ConfigurationPolicy):
    """
    Main class.

    Environment variables are prefixed with HOREY_OPEN_BAO_, e.g. HOREY_OPEN_BAO_TOKEN.
    """

    ENVIRON_ATTRIBUTE_PREFIX: str = "horey_open_bao_"

    def __init__(self) -> None:
        super().__init__()
        self._address: str = "http://127.0.0.1:8200"
        self._token: str | None = None
        self._kv_mount: str = "secret"
        self._timeout_seconds: int = 10

    @property
    def address(self) -> str:
        """
        OpenBao API address, e.g. http://127.0.0.1:8200.

        :return:
        """

        return self._address

    @address.setter
    def address(self, value: str) -> None:
        self._address = value.rstrip("/")

    @property
    def token(self) -> str:
        """
        OpenBao token. Use a token with a read only policy on the needed paths, not the root token.

        :return:
        """

        if not self._token:
            raise ValueError("token was not set")
        return self._token

    @token.setter
    def token(self, value: str | None) -> None:
        self._token = value or None

    @property
    def kv_mount(self) -> str:
        """
        Mount path of the KV v2 secrets engine, e.g. "secret".

        :return:
        """

        return self._kv_mount

    @kv_mount.setter
    def kv_mount(self, value: str) -> None:
        self._kv_mount = value.strip("/")

    @property
    def timeout_seconds(self) -> int:
        return self._timeout_seconds

    @timeout_seconds.setter
    def timeout_seconds(self, value: int | str) -> None:
        self._timeout_seconds = int(value)
