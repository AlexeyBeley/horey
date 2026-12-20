"""
Testing okta_api_actor.py: each action parses its arguments and prints JSON. Offline: the fake Okta of conftest.py.

"""

import json
import sys

import pytest

from horey.okta_api.okta_api_actor import action_manager, str_to_bool
from conftest import APP_ID, GROUP_ID, LOGIN, ORG_URL, TOKEN, USER_ID, app, group, log_event, user

# pylint: disable= missing-function-docstring

pytestmark = pytest.mark.unit


@pytest.fixture(name="configuration_file_path")
def fixture_configuration_file_path(tmp_path) -> str:
    file_path = tmp_path / "okta_api_configuration.json"
    file_path.write_text(json.dumps({"org_url": ORG_URL, "api_token": TOKEN}))
    return str(file_path)


def run_action(monkeypatch, capsys, configuration_file_path: str, action: str, *arguments: str) -> dict:
    monkeypatch.setattr(sys, "argv", ["okta_api_actor.py", "--action", action, "--configuration_file_path",
                                      configuration_file_path, *arguments])
    returned = action_manager.call_action()
    output = capsys.readouterr().out
    assert TOKEN not in output
    printed = json.loads(output)
    assert printed == returned
    return printed


def test_check_connection(monkeypatch, capsys, http, configuration_file_path):
    http.add("GET", "/api/v1/groups", [group()])
    assert run_action(monkeypatch, capsys, configuration_file_path, "check_connection") == {
        "org_url": ORG_URL, "auth_mode": "api_token", "ok": True}


def test_list_users(monkeypatch, capsys, http, configuration_file_path):
    http.add("GET", "/api/v1/users", [user()])
    result = run_action(monkeypatch, capsys, configuration_file_path, "list_users", "--search",
                        'status eq "ACTIVE"', "--limit", "5")
    assert result["users"][0]["login"] == LOGIN
    assert "mobilePhone" not in json.dumps(result)
    assert http.calls[0]["params"] == {"search": 'status eq "ACTIVE"', "limit": 6}


def test_get_user_and_user_groups(monkeypatch, capsys, http, configuration_file_path):
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    http.add("GET", f"/api/v1/users/{USER_ID}/groups", [group()])
    assert run_action(monkeypatch, capsys, configuration_file_path, "get_user", "--user", LOGIN)["user"]["id"] == USER_ID
    result = run_action(monkeypatch, capsys, configuration_file_path, "user_groups", "--user", LOGIN)
    assert result["groups"][0]["id"] == GROUP_ID


def test_list_groups(monkeypatch, capsys, http, configuration_file_path):
    http.add("GET", "/api/v1/groups", [group()])
    result = run_action(monkeypatch, capsys, configuration_file_path, "list_groups", "--query", "group-horey")
    assert result == {"groups": [{"id": GROUP_ID, "name": "group-horey", "type": "OKTA_GROUP",
                                  "description": "description-horey"}], "count": 1}
    run_action(monkeypatch, capsys, configuration_file_path, "list_groups", "--search", 'type eq "OKTA_GROUP"')
    assert http.calls[0]["params"] == {"q": "group-horey", "limit": 101}
    assert http.calls[1]["params"] == {"search": 'type eq "OKTA_GROUP"', "limit": 101}


def test_group_members_and_check_membership(monkeypatch, capsys, http, configuration_file_path):
    http.add("GET", "/api/v1/groups", [group()])
    http.add("GET", f"/api/v1/groups/{GROUP_ID}/users", [user()])
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    http.add("GET", f"/api/v1/users/{USER_ID}/groups", [group()])
    result = run_action(monkeypatch, capsys, configuration_file_path, "group_members", "--group", "group-horey")
    assert result["members"][0]["id"] == USER_ID
    result = run_action(monkeypatch, capsys, configuration_file_path, "check_membership", "--user", LOGIN, "--group",
                        "group-horey")
    assert result["is_member"] is True


def test_list_apps_and_app_assignments(monkeypatch, capsys, http, configuration_file_path):
    http.add("GET", "/api/v1/apps", [app()])
    http.add("GET", f"/api/v1/apps/{APP_ID}", app())
    http.add("GET", f"/api/v1/apps/{APP_ID}/groups", [{"id": GROUP_ID, "priority": 0}])
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", group())
    http.add("GET", f"/api/v1/apps/{APP_ID}/users", [{"id": USER_ID, "scope": "USER", "status": "ACTIVE",
                                                      "credentials": {"userName": LOGIN}}])
    result = run_action(monkeypatch, capsys, configuration_file_path, "list_apps", "--include_inactive", "true")
    assert result["apps"][0]["id"] == APP_ID
    assert http.calls[0]["params"] == {"limit": 200}
    result = run_action(monkeypatch, capsys, configuration_file_path, "app_assignments", "--app", APP_ID)
    assert result["users"] == [{"id": USER_ID, "user_name": LOGIN, "status": "ACTIVE"}]
    assert "client-secret-horey" not in json.dumps(result)


def test_logs(monkeypatch, capsys, http, configuration_file_path):
    http.add("GET", "/api/v1/logs", [log_event()])
    result = run_action(monkeypatch, capsys, configuration_file_path, "logs", "--since", "2026-06-01T10:00:00Z",
                        "--until", "2026-06-01T11:00:00Z", "--filter", 'eventType eq "user.session.start"',
                        "--limit", "3")
    assert result["events"][0]["event_type"] == "user.session.start"
    assert http.calls[0]["params"]["filter"] == 'eventType eq "user.session.start"'
    assert http.calls[0]["params"]["limit"] == 4


def test_missing_configuration_file_path(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["okta_api_actor.py", "--action", "check_connection"])
    with pytest.raises(SystemExit):
        action_manager.call_action()


@pytest.mark.parametrize("value, expected", [("true", True), ("False", False), ("1", True), ("no", False)])
def test_str_to_bool(value, expected):
    assert str_to_bool(value) is expected
