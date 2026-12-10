"""
OpenBao API: read secrets from an OpenBao (open source fork of HashiCorp Vault) KV v2 secrets engine.
"""

from typing import Any

import httpx

from horey.open_bao_api.open_bao_api_configuration_policy import OpenBaoAPIConfigurationPolicy


class OpenBaoAPIError(RuntimeError):
    """
    OpenBao request failed. The message never contains the token or the secret values.
    """


class OpenBaoAPI:
    """
    Main class.

    """

    # Status code -> likely reason, for readable errors.
    ERROR_REASONS: dict[int, str] = {
        403: "permission denied: the token is invalid, expired or its policy does not allow reading the path",
        404: "secret not found: check the path and the KV mount",
        503: "OpenBao is sealed or not initialized: unseal it",
    }

    def __init__(self, configuration: OpenBaoAPIConfigurationPolicy) -> None:
        self.configuration: OpenBaoAPIConfigurationPolicy = configuration

    def get_kv_secret(self, path: str) -> dict[str, Any]:
        """
        Read the latest version of a KV v2 secret.

        :param path: secret path inside the KV mount, e.g. "project_horey".
        :return: the secret key/value data, e.g. {"token": "token_horey"}.
        """

        path = path.strip("/")
        url = f"{self.configuration.address}/v1/{self.configuration.kv_mount}/data/{path}"
        try:
            response = httpx.get(url, headers={"X-Vault-Token": self.configuration.token},
                                 timeout=self.configuration.timeout_seconds)
        except httpx.HTTPError as error_instance:
            raise OpenBaoAPIError(f"OpenBao is not reachable at {self.configuration.address}: "
                                  f"{error_instance}") from error_instance

        if response.status_code != 200:
            reason = self.ERROR_REASONS.get(response.status_code, "unexpected response")
            raise OpenBaoAPIError(f"Reading OpenBao secret '{self.configuration.kv_mount}/{path}' failed with "
                                  f"status {response.status_code}: {reason}")

        data = (response.json().get("data") or {}).get("data")
        if data is None:
            # KV v2 returns data null for a deleted or destroyed latest version.
            raise OpenBaoAPIError(f"OpenBao secret '{self.configuration.kv_mount}/{path}' has no data: "
                                  f"its latest version was deleted")
        return data
