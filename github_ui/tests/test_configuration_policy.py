"""
GithubUIConfigurationPolicy tests.
"""

# pylint: disable=missing-function-docstring

import logging

import pytest

from horey.github_ui.github_ui_configuration_policy import GithubUIConfigurationPolicy

PAT = "pat-horey-secret-value"
TOKEN = "control-token-horey-secret"


def set_required(monkeypatch):
    monkeypatch.setenv("GITHUB_UI_GITHUB_OWNER", "org-horey")
    monkeypatch.setenv("GITHUB_UI_GITHUB_PAT", PAT)
    monkeypatch.setenv("GITHUB_UI_CONTROL_TOKEN", TOKEN)


@pytest.mark.unit
def test_all_variables_loaded(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.setenv("GITHUB_UI_HOST", "127.0.0.1")
    monkeypatch.setenv("GITHUB_UI_PORT", "9090")
    monkeypatch.setenv("GITHUB_UI_ALLOWED_HOSTS", "127.0.0.1, LocalHost ,horey.local")
    monkeypatch.setenv("GITHUB_UI_REFRESH_INTERVAL_SECONDS", "15")
    monkeypatch.setenv("GITHUB_UI_GITHUB_TIMEOUT_SECONDS", "7")
    monkeypatch.setenv("GITHUB_UI_MAX_PARALLEL_REQUESTS", "4")
    monkeypatch.setenv("GITHUB_UI_PAGE_POLL_SECONDS", "3")
    monkeypatch.setenv("GITHUB_UI_MAX_ITEMS", "50")
    monkeypatch.setenv("GITHUB_UI_HOST_PORT", "8081")  # Makefile only variable: ignored
    configuration = GithubUIConfigurationPolicy()
    configuration.init_from_environ()
    configuration.validate()
    assert configuration.github_owner == "org-horey"
    assert configuration.github_pat == PAT
    assert configuration.control_token == TOKEN
    assert configuration.host == "127.0.0.1"
    assert configuration.port == 9090
    assert configuration.allowed_hosts == ["127.0.0.1", "localhost", "horey.local"]
    assert configuration.refresh_interval_seconds == 15
    assert configuration.github_timeout_seconds == 7
    assert configuration.max_parallel_requests == 4
    assert configuration.page_poll_seconds == 3
    assert configuration.max_items == 50


@pytest.mark.unit
def test_defaults():
    configuration = GithubUIConfigurationPolicy()
    assert configuration.host == "0.0.0.0"
    assert configuration.port == 8080
    assert configuration.allowed_hosts == ["127.0.0.1", "localhost"]
    assert configuration.refresh_interval_seconds == 10
    assert configuration.max_items == 200


@pytest.mark.unit
def test_missing_required_names_variable_without_value(monkeypatch):
    for name in ("GITHUB_UI_GITHUB_OWNER", "GITHUB_UI_GITHUB_PAT", "GITHUB_UI_CONTROL_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_UI_GITHUB_OWNER", "org-horey")
    monkeypatch.setenv("GITHUB_UI_CONTROL_TOKEN", TOKEN)
    configuration = GithubUIConfigurationPolicy()
    configuration.init_from_environ()
    with pytest.raises(ValueError) as error:
        configuration.validate()
    assert "GITHUB_UI_GITHUB_PAT" in str(error.value)
    assert "GITHUB_UI_CONTROL_TOKEN" not in str(error.value)
    assert TOKEN not in str(error.value)


@pytest.mark.unit
def test_refresh_interval_below_minimum_rejected():
    configuration = GithubUIConfigurationPolicy()
    with pytest.raises(ValueError):
        configuration.refresh_interval_seconds = "4"


@pytest.mark.unit
def test_short_control_token_rejected_without_value():
    configuration = GithubUIConfigurationPolicy()
    with pytest.raises(ValueError) as error:
        configuration.control_token = "short-horey"
    assert "short-horey" not in str(error.value)


@pytest.mark.unit
def test_secrets_not_in_repr_str_print_or_logs(monkeypatch, capsys, caplog):
    set_required(monkeypatch)
    configuration = GithubUIConfigurationPolicy()
    with caplog.at_level(logging.DEBUG):
        configuration.init_from_environ()
    configuration.print()
    output = repr(configuration) + str(configuration) + capsys.readouterr().out + caplog.text
    assert PAT not in output
    assert TOKEN not in output
    assert "org-horey" in repr(configuration)


@pytest.mark.unit
def test_make_github_api_configuration(monkeypatch):
    set_required(monkeypatch)
    configuration = GithubUIConfigurationPolicy()
    configuration.init_from_environ()
    github_configuration = configuration.make_github_api_configuration()
    assert github_configuration.owner == "org-horey"
    assert github_configuration.pat == PAT
