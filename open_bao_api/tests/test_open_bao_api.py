"""
Testing horey OpenBao API
"""

from typing import Any

import httpx
import pytest

from horey.open_bao_api.open_bao_api import OpenBaoAPI, OpenBaoAPIError
from horey.open_bao_api.open_bao_api_configuration_policy import OpenBaoAPIConfigurationPolicy

# pylint: disable= missing-function-docstring


def make_api() -> OpenBaoAPI:
    configuration = OpenBaoAPIConfigurationPolicy()
    configuration.address = "http://127.0.0.1:8200/"
    configuration.token = "token-horey"
    return OpenBaoAPI(configuration)


def mock_get(monkeypatch: pytest.MonkeyPatch, status_code: int, body: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_get(url: str, **kwargs: Any) -> httpx.Response:
        calls.append({"url": url, **kwargs})
        return httpx.Response(status_code, json=body)

    monkeypatch.setattr(httpx, "get", fake_get)
    return calls


@pytest.mark.unit
def test_get_kv_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = mock_get(monkeypatch, 200, {"data": {"data": {"token": "token_horey"}, "metadata": {"version": 1}}})
    assert make_api().get_kv_secret("/project_horey") == {"token": "token_horey"}
    assert calls[0]["url"] == "http://127.0.0.1:8200/v1/secret/data/project_horey"
    assert calls[0]["headers"] == {"X-Vault-Token": "token-horey"}


@pytest.mark.unit
@pytest.mark.parametrize("status_code, reason", [(403, "permission denied"), (404, "not found"), (503, "sealed")])
def test_get_kv_secret_errors(monkeypatch: pytest.MonkeyPatch, status_code: int, reason: str) -> None:
    mock_get(monkeypatch, status_code, {"errors": []})
    with pytest.raises(OpenBaoAPIError, match=reason) as error_info:
        make_api().get_kv_secret("project_horey")
    assert "token-horey" not in str(error_info.value)


@pytest.mark.unit
def test_get_kv_secret_deleted(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_get(monkeypatch, 200, {"data": {"data": None, "metadata": {"deletion_time": "2026-01-01T00:00:00Z"}}})
    with pytest.raises(OpenBaoAPIError, match="deleted"):
        make_api().get_kv_secret("project_horey")


@pytest.mark.unit
def test_get_kv_secret_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(url: str, **_kwargs: Any) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    with pytest.raises(OpenBaoAPIError, match="not reachable"):
        make_api().get_kv_secret("project_horey")


@pytest.mark.unit
def test_token_required() -> None:
    with pytest.raises(ValueError, match="token"):
        _ = OpenBaoAPIConfigurationPolicy().token
