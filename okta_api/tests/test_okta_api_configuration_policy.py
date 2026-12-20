"""
Testing OktaAPIConfigurationPolicy: org_url, the auth mode matrix, scopes, files and environment variables.

"""

import json

import pytest

from horey.okta_api.okta_api_configuration_policy import DEFAULT_SCOPES, OktaAPIConfigurationPolicy

# pylint: disable= missing-function-docstring

pytestmark = pytest.mark.unit

ORG_URL = "https://org-horey.okta.com"
TOKEN = "token-horey"
PRIVATE_KEY = "-----BEGIN PRIVATE KEY-----\nprivate-key-horey\n-----END PRIVATE KEY-----\n"


def policy(**values) -> OktaAPIConfigurationPolicy:
    configuration = OktaAPIConfigurationPolicy()
    configuration.org_url = ORG_URL
    for key, value in values.items():
        setattr(configuration, key, value)
    return configuration


@pytest.mark.parametrize("value, expected", [
    ("https://org-horey.okta.com", "https://org-horey.okta.com"),
    ("https://org-horey.okta.com/", "https://org-horey.okta.com"),
    (" https://org-horey.okta.com// ", "https://org-horey.okta.com"),
    ("https://org-horey.okta.com:8443", "https://org-horey.okta.com:8443"),
])
def test_org_url_valid(value, expected):
    configuration = OktaAPIConfigurationPolicy()
    configuration.org_url = value
    assert configuration.org_url == expected


@pytest.mark.parametrize("value", [
    "http://org-horey.okta.com", "org-horey.okta.com", "https://org-horey.okta.com/oauth2/default",
    "https://org-horey.okta.com?x=1", "https://org-horey.okta.com#fragment", "https://user-horey:pass@org-horey.okta.com",
    "https://", "https://org-horey.okta.com:port", 42, None,
])
def test_org_url_invalid(value):
    configuration = OktaAPIConfigurationPolicy()
    with pytest.raises(ValueError, match="org_url must be https://"):
        configuration.org_url = value


def test_org_url_not_set():
    with pytest.raises(ValueError, match="org_url was not set"):
        _ = OktaAPIConfigurationPolicy().org_url
    with pytest.raises(ValueError, match="org_url was not set"):
        OktaAPIConfigurationPolicy().validate()


def test_auth_mode_api_token():
    assert policy(api_token=TOKEN).auth_mode() == "api_token"


@pytest.mark.parametrize("key_values", [{"private_key": PRIVATE_KEY}, {"private_key_file_path": "/horey/key.pem"},
                                        {"private_key": PRIVATE_KEY, "private_key_id": "kid-horey"}])
def test_auth_mode_service_app(key_values):
    assert policy(client_id="0oaHOREY000000000009", **key_values).auth_mode() == "service_app"


@pytest.mark.parametrize("values, error", [
    ({"api_token": TOKEN, "client_id": "0oaHOREY000000000009", "private_key": PRIVATE_KEY},
     "Both are set: api_token and client_id, private_key"),
    ({"api_token": TOKEN, "private_key_id": "kid-horey"}, "Both are set: api_token and private_key_id"),
    ({}, "No auth mode configured"),
    ({"client_id": "0oaHOREY000000000009"}, "client_id needs exactly one of private_key / private_key_file_path, none"),
    ({"client_id": "0oaHOREY000000000009", "private_key": PRIVATE_KEY, "private_key_file_path": "/horey/key.pem"},
     "client_id needs exactly one of private_key / private_key_file_path, both"),
    ({"private_key": PRIVATE_KEY}, "private_key set without client_id"),
])
def test_auth_mode_invalid(values, error):
    configuration = policy(**values)
    with pytest.raises(ValueError, match=error) as error_info:
        configuration.validate()
    assert TOKEN not in str(error_info.value)
    assert "private-key-horey" not in str(error_info.value)
    with pytest.raises(ValueError):
        configuration.auth_mode()


@pytest.mark.parametrize("key", ["api_token", "client_id", "private_key", "private_key_file_path", "private_key_id"])
def test_string_setters_reject_other_types_without_the_value(key):
    configuration = OktaAPIConfigurationPolicy()
    with pytest.raises(ValueError, match=f"{key} must be a string, received type: list") as error_info:
        setattr(configuration, key, ["secret-horey"])
    assert "secret-horey" not in str(error_info.value)


def test_empty_string_is_not_set():
    configuration = policy(api_token="  ", client_id="0oaHOREY000000000009", private_key=PRIVATE_KEY)
    assert configuration.api_token is None
    assert configuration.auth_mode() == "service_app"


@pytest.mark.parametrize("value, expected", [
    (None, DEFAULT_SCOPES),
    ("okta.users.read okta.groups.read", ["okta.users.read", "okta.groups.read"]),
    ("okta.users.read,okta.groups.read", ["okta.users.read", "okta.groups.read"]),
    (" okta.users.read, okta.groups.read ", ["okta.users.read", "okta.groups.read"]),
    (["okta.logs.read"], ["okta.logs.read"]),
])
def test_scopes(value, expected):
    configuration = OktaAPIConfigurationPolicy()
    configuration.scopes = value
    assert configuration.scopes == expected


def test_scopes_default_and_invalid():
    assert OktaAPIConfigurationPolicy().scopes == DEFAULT_SCOPES
    configuration = OktaAPIConfigurationPolicy()
    for value in ("", [], 42, [1]):
        with pytest.raises(ValueError):
            configuration.scopes = value


@pytest.mark.parametrize("value, expected", [(30, 30), ("45", 45), (" 5 ", 5)])
def test_request_timeout_seconds(value, expected):
    configuration = OktaAPIConfigurationPolicy()
    assert configuration.request_timeout_seconds == 60
    configuration.request_timeout_seconds = value
    assert configuration.request_timeout_seconds == expected


@pytest.mark.parametrize("value", [0, -1, "0", "1.5", "x", True, 1.5, None])
def test_request_timeout_seconds_invalid(value):
    with pytest.raises(ValueError, match="request_timeout_seconds must be a positive integer"):
        OktaAPIConfigurationPolicy().request_timeout_seconds = value


def test_init_from_json_file(tmp_path):
    file_path = tmp_path / "okta_api_configuration.json"
    file_path.write_text(json.dumps({"org_url": "https://org-horey.okta.com/", "api_token": TOKEN,
                                     "request_timeout_seconds": 30}))
    configuration = OktaAPIConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    configuration.init_from_file()
    assert (configuration.org_url, configuration.api_token, configuration.request_timeout_seconds) == (
        ORG_URL, TOKEN, 30)
    assert configuration.auth_mode() == "api_token"


def test_init_from_python_file(tmp_path):
    file_path = tmp_path / "okta_api_configuration_horey.py"
    file_path.write_text('''
class ConfigValues:
    def __init__(self):
        self.org_url = "https://org-horey.okta.com"
        self.client_id = "0oaHOREY000000000009"
        self.private_key_file_path = "/horey/key.pem"
        self.private_key_id = "kid-horey"
        self.scopes = "okta.users.read okta.groups.read"


def main():
    return ConfigValues()
''')
    configuration = OktaAPIConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    configuration.init_from_file()
    assert configuration.auth_mode() == "service_app"
    assert configuration.private_key_id == "kid-horey"
    assert configuration.scopes == ["okta.users.read", "okta.groups.read"]


def test_unknown_key_rejected(tmp_path):
    file_path = tmp_path / "okta_api_configuration.json"
    file_path.write_text(json.dumps({"org_url": ORG_URL, "api_token": TOKEN, "token": TOKEN}))
    configuration = OktaAPIConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    with pytest.raises(ValueError, match="No attribute found with name _token"):
        configuration.init_from_file()


def test_invalid_value_in_file_does_not_leak(tmp_path):
    file_path = tmp_path / "okta_api_configuration.json"
    file_path.write_text(json.dumps({"org_url": ORG_URL, "api_token": ["token-horey"]}))
    configuration = OktaAPIConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    with pytest.raises(ValueError) as error_info:
        configuration.init_from_file()
    assert TOKEN not in str(error_info.value)


def test_init_from_environ(monkeypatch):
    monkeypatch.setenv("HOREY_OKTA_API_ORG_URL", "https://org-horey.okta.com/")
    monkeypatch.setenv("HOREY_OKTA_API_API_TOKEN", TOKEN)
    monkeypatch.setenv("HOREY_OKTA_API_REQUEST_TIMEOUT_SECONDS", "15")
    configuration = OktaAPIConfigurationPolicy()
    configuration.init_from_environ()
    assert (configuration.org_url, configuration.api_token, configuration.request_timeout_seconds) == (
        ORG_URL, TOKEN, 15)
    assert configuration.auth_mode() == "api_token"
