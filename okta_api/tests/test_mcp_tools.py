"""
Testing horey.okta_api MCP tools through MCPServer. Offline: requests and time.sleep are the fake Okta of conftest.py.

"""

import asyncio
import datetime
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.okta_api.mcp_tools import register_mcp_tools
from conftest import (APP_ID, CLIENT_SECRET, GROUP_ID, GROUP_ID_2, LOGIN, LOGIN_2, ORG_URL, TOKEN, USER_ID, USER_ID_2,
                      FakeResponse, app, group, log_event, next_link, okta_error, user)

# pylint: disable= missing-function-docstring

pytestmark = pytest.mark.unit

CONFIGURATION = {"org_url": ORG_URL, "api_token": TOKEN}
TOOLS = ("check_connection", "list_users", "get_user", "list_user_groups", "list_groups", "list_group_members",
         "check_user_in_group", "list_apps", "get_app", "list_app_assignments", "search_system_log")


def server(tmp_path: Path, *configurations: tuple[str, dict[str, Any]]) -> MCPServer:
    for file_name, configuration in configurations or (("okta_api_configuration.json", CONFIGURATION),):
        (tmp_path / file_name).write_text(json.dumps(configuration))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "okta_api", tmp_path))
    return mcp_server


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, http) -> MCPServer:
    del http
    return server(tmp_path)


@pytest.fixture(name="results", autouse=True)
def fixture_results() -> list[str]:
    """
    Every tool result and error text of the test: none may contain the token.
    """

    texts: list[str] = []
    yield texts
    for text in texts:
        assert TOKEN not in text
        assert CLIENT_SECRET not in text


def call(mcp_server: MCPServer, results: list[str], tool_name: str, **arguments: Any) -> Any:
    result = asyncio.run(mcp_server.call_tool(f"okta_api_{tool_name}", arguments))
    assert not result.is_error, result  # type: ignore[union-attr]
    content = result.structured_content  # type: ignore[union-attr]
    results.append(json.dumps(content, default=str))
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


def call_error(mcp_server: MCPServer, results: list[str], tool_name: str, **arguments: Any) -> str:
    """
    The tool error text Claude sees after the SDK prefix: "<ExceptionType>: <message>".
    """

    with pytest.raises(ToolError) as error_info:
        asyncio.run(mcp_server.call_tool(f"okta_api_{tool_name}", arguments))
    prefix = f"Error executing tool okta_api_{tool_name}: "
    assert str(error_info.value).startswith(prefix), error_info.value
    results.append(str(error_info.value))
    return str(error_info.value).removeprefix(prefix)


def test_tools_registered_with_read_only_hints(mcp_server):
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    assert set(tools) == {f"okta_api_{name}" for name in TOOLS} | {"okta_api_list_configurations"}
    for name in TOOLS:
        tool = tools[f"okta_api_{name}"]
        assert tool.annotations.read_only_hint is True, name
        assert tool.annotations.destructive_hint is False, name
        assert "configuration_name" in tool.input_schema["properties"], name
        assert "Returns" in tool.description, name


def test_check_connection(mcp_server, http, results):
    http.add("GET", "/api/v1/groups", [group()])
    assert call(mcp_server, results, "check_connection") == {"org_url": ORG_URL, "auth_mode": "api_token", "ok": True}
    assert http.calls[0]["headers"]["Authorization"] == f"SSWS {TOKEN}"


def test_okta_errors_reach_the_tool_result(mcp_server, http, results):
    http.add("GET", "/api/v1/groups", okta_error(403, "E0000006", "You do not have permission to perform the "
                                                                    "requested action"))
    assert call_error(mcp_server, results, "check_connection") == (
        "OktaAPIError: Okta GET /api/v1/groups failed: E0000006 You do not have permission to perform the requested "
        "action (HTTP 403). The token lacks the permission or scope: Okta admin role / service app scopes "
        "(okta.users.read, okta.groups.read, okta.apps.read, okta.logs.read).")


# region users


def test_list_users(mcp_server, http, results):
    http.add("GET", "/api/v1/users", [user(), user(USER_ID_2, LOGIN_2)])
    result = call(mcp_server, results, "list_users", query="user-horey", limit=5)
    assert result == {"users": [
        {"id": USER_ID, "login": LOGIN, "email": LOGIN, "name": "User Horey", "status": "ACTIVE", "title": "Engineer",
         "department": "department-horey", "last_login": "2026-06-01T10:00:00.000Z"},
        {"id": USER_ID_2, "login": LOGIN_2, "email": LOGIN_2, "name": "User Horey", "status": "ACTIVE",
         "title": "Engineer", "department": "department-horey", "last_login": "2026-06-01T10:00:00.000Z"}],
        "count": 2}
    assert http.calls[0]["params"] == {"q": "user-horey", "limit": 6}
    assert "+1-555-0100" not in results[-1]


def test_list_users_status_and_search(mcp_server, http, results):
    http.add("GET", "/api/v1/users", [user()])
    call(mcp_server, results, "list_users", status="suspended")
    call(mcp_server, results, "list_users", search='profile.department eq "department-horey"', status="ACTIVE")
    assert http.calls[0]["params"]["search"] == 'status eq "SUSPENDED"'
    assert http.calls[1]["params"]["search"] == '(profile.department eq "department-horey") and status eq "ACTIVE"'


def test_list_users_truncated(mcp_server, http, results):
    http.add("GET", "/api/v1/users", FakeResponse([user(), user(USER_ID_2, LOGIN_2)],
                                                  headers=next_link("/api/v1/users", "cursor-horey")))
    result = call(mcp_server, results, "list_users", limit=1)
    assert (len(result["users"]), result["count"], result["truncated"]) == (1, 1, True)


@pytest.mark.parametrize("arguments, error", [
    ({"query": "user-horey", "status": "ACTIVE"}, "ValueError: query can not be combined with search or status"),
    ({"query": "user-horey", "search": 'status eq "ACTIVE"'}, "ValueError: query can not be combined"),
    ({"status": 'ACTIVE" or "1" eq "1'}, "ValueError: status must be one of"),
    ({"limit": 0}, "ValueError: limit must be between 1 and 500, got 0"),
    ({"limit": 501}, "ValueError: limit must be between 1 and 500, got 501"),
])
def test_list_users_invalid_arguments(mcp_server, http, results, arguments, error):
    assert call_error(mcp_server, results, "list_users", **arguments).startswith(error)
    assert not http.calls


def test_get_user(mcp_server, http, results):
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    result = call(mcp_server, results, "get_user", user=LOGIN)
    assert result["user"]["id"] == USER_ID
    assert result["user"]["password_changed"] == "2026-02-01T00:00:00.000Z"
    assert "streetAddress" not in results[-1]


def test_get_user_not_found(mcp_server, http, results):
    http.add("GET", "/api/v1/users/user-horey-missing%40horey.com",
             okta_error(404, "E0000007", "Not found: Resource not found: user-horey-missing@horey.com (User)"))
    assert call_error(mcp_server, results, "get_user", user="user-horey-missing@horey.com").endswith(
        "(HTTP 404). Check the id, login or name.")


def test_list_user_groups(mcp_server, http, results):
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    http.add("GET", f"/api/v1/users/{USER_ID}/groups", [group(), group(GROUP_ID_2, "group-horey-readers")])
    result = call(mcp_server, results, "list_user_groups", user=LOGIN)
    assert result == {"user": {"id": USER_ID, "login": LOGIN}, "groups": [
        {"id": GROUP_ID, "name": "group-horey", "type": "OKTA_GROUP", "description": "description-horey"},
        {"id": GROUP_ID_2, "name": "group-horey-readers", "type": "OKTA_GROUP", "description": "description-horey"}],
        "count": 2}
    assert call_error(mcp_server, results, "list_user_groups", user=LOGIN, limit=1001).startswith(
        "ValueError: limit must be between 1 and 1000")


# endregion

# region groups


def test_list_groups(mcp_server, http, results):
    http.add("GET", "/api/v1/groups", [group()])
    assert call(mcp_server, results, "list_groups", query="group-horey")["groups"][0]["id"] == GROUP_ID
    call(mcp_server, results, "list_groups", group_type="app_group", limit=10)
    assert http.calls[0]["params"] == {"q": "group-horey", "limit": 101}
    assert http.calls[1]["params"] == {"search": 'type eq "APP_GROUP"', "limit": 11}


@pytest.mark.parametrize("arguments, error", [
    ({"query": "group-horey", "group_type": "OKTA_GROUP"}, "ValueError: query (a group name prefix) can not be combined"),
    ({"group_type": "SECURITY"}, "ValueError: group_type must be one of ['OKTA_GROUP', 'APP_GROUP', 'BUILT_IN']"),
    ({"limit": 1001}, "ValueError: limit must be between 1 and 1000"),
])
def test_list_groups_invalid_arguments(mcp_server, http, results, arguments, error):
    assert call_error(mcp_server, results, "list_groups", **arguments).startswith(error)
    assert not http.calls


def test_list_group_members(mcp_server, http, results):
    http.add("GET", "/api/v1/groups", [group()])
    http.add("GET", f"/api/v1/groups/{GROUP_ID}/users", [user(), user(USER_ID_2, LOGIN_2, status="SUSPENDED")])
    result = call(mcp_server, results, "list_group_members", group="group-horey", status="active")
    assert result["group"] == {"id": GROUP_ID, "name": "group-horey", "type": "OKTA_GROUP",
                               "description": "description-horey"}
    assert [member["id"] for member in result["members"]] == [USER_ID]
    assert result["count"] == 1 and "truncated" not in result


def test_list_group_members_duplicate_name(mcp_server, http, results):
    http.add("GET", "/api/v1/groups", [group(), group(GROUP_ID_2)])
    assert call_error(mcp_server, results, "list_group_members", group="group-horey") == (
        f"ValueError: 2 groups are named group-horey, pass the group id instead: {GROUP_ID}, {GROUP_ID_2}")


@pytest.mark.parametrize("groups, expected", [([group()], True), ([group(GROUP_ID_2, "group-horey-readers")], False)])
def test_check_user_in_group(mcp_server, http, results, groups, expected):
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", group())
    http.add("GET", f"/api/v1/users/{USER_ID}/groups", groups)
    assert call(mcp_server, results, "check_user_in_group", user=LOGIN, group=GROUP_ID) == {
        "user": {"id": USER_ID, "login": LOGIN, "status": "ACTIVE"},
        "group": {"id": GROUP_ID, "name": "group-horey", "type": "OKTA_GROUP"}, "is_member": expected}


# endregion

# region applications


def test_list_apps(mcp_server, http, results):
    http.add("GET", "/api/v1/apps", [app()])
    assert call(mcp_server, results, "list_apps") == {"apps": [
        {"id": APP_ID, "label": "App Horey", "name": "oidc_client", "status": "ACTIVE",
         "sign_on_mode": "OPENID_CONNECT"}], "count": 1}
    call(mcp_server, results, "list_apps", query="App", include_inactive=True)
    assert http.calls[0]["params"] == {"filter": 'status eq "ACTIVE"', "limit": 101}
    assert http.calls[1]["params"] == {"q": "App", "limit": 101}
    assert call_error(mcp_server, results, "list_apps", limit=501).startswith("ValueError: limit must be between 1 and 500")


def test_get_app_never_returns_secrets(mcp_server, http, results):
    http.add("GET", "/api/v1/apps", [app()])
    result = call(mcp_server, results, "get_app", app="app horey")
    assert result["app"]["client_id"] == "0oaHOREY000000000009"
    assert result["app"]["oauth_client"]["grant_types"] == ["authorization_code", "refresh_token"]
    for secret in ("private-key-horey", "secret-key-horey", "secret-rotation-horey", "client_secret\""):
        assert secret not in results[-1]


def test_list_app_assignments(mcp_server, http, results):
    http.add("GET", f"/api/v1/apps/{APP_ID}", app())
    http.add("GET", f"/api/v1/apps/{APP_ID}/groups", [{"id": GROUP_ID, "priority": 0},
                                                       {"id": GROUP_ID_2, "priority": 1}])
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", group())
    http.add("GET", f"/api/v1/groups/{GROUP_ID_2}", okta_error(404, "E0000007", "Not found"))
    http.add("GET", f"/api/v1/apps/{APP_ID}/users", [
        {"id": USER_ID, "scope": "USER", "status": "ACTIVE",
         "credentials": {"userName": LOGIN, "password": {"value": "password-horey"}}},
        {"id": USER_ID_2, "scope": "GROUP", "status": "ACTIVE", "credentials": {"userName": LOGIN_2}}])
    result = call(mcp_server, results, "list_app_assignments", app=APP_ID)
    assert result == {"app": {"id": APP_ID, "label": "App Horey"},
                      "groups": [{"id": GROUP_ID, "name": "group-horey", "type": "OKTA_GROUP",
                                  "description": "description-horey"}, {"id": GROUP_ID_2}],
                      "users": [{"id": USER_ID, "user_name": LOGIN, "status": "ACTIVE"}]}
    assert "password-horey" not in results[-1]


def test_list_app_assignments_limits_group_lookups(mcp_server, http, results):
    http.add("GET", f"/api/v1/apps/{APP_ID}", app())
    http.add("GET", f"/api/v1/apps/{APP_ID}/groups", [{"id": GROUP_ID, "priority": 0},
                                                       {"id": GROUP_ID_2, "priority": 1}])
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", group())
    http.add("GET", f"/api/v1/apps/{APP_ID}/users", [])
    result = call(mcp_server, results, "list_app_assignments", app=APP_ID, limit=1)
    assert [found["id"] for found in result["groups"]] == [GROUP_ID]
    assert result["truncated"] is True
    assert not http.calls_of("GET", f"/api/v1/groups/{GROUP_ID_2}")


# endregion

# region system log


def test_search_system_log(mcp_server, http, results):
    http.add("GET", "/api/v1/logs", [log_event(), log_event("uuid-horey-2", outcome="FAILURE")])
    result = call(mcp_server, results, "search_system_log", since="2026-06-01T10:00:00Z", until="2026-06-01T12:00:00",
                  filter='eventType eq "user.session.start"', query="horey", limit=10)
    assert (result["since"], result["until"], result["count"]) == (
        "2026-06-01T10:00:00+00:00", "2026-06-01T12:00:00+00:00", 2)
    assert result["events"][1]["outcome"] == "FAILURE"
    assert http.calls[0]["params"] == {"since": "2026-06-01T10:00:00.000Z", "until": "2026-06-01T12:00:00.000Z",
                                       "sortOrder": "DESCENDING", "filter": 'eventType eq "user.session.start"',
                                       "q": "horey", "limit": 11}


def test_search_system_log_relative_times(mcp_server, http, results):
    http.add("GET", "/api/v1/logs", [])
    before = datetime.datetime.now(datetime.timezone.utc)
    result = call(mcp_server, results, "search_system_log", since="2h")
    since, until = (datetime.datetime.fromisoformat(result[key]) for key in ("since", "until"))
    assert until - since == datetime.timedelta(hours=2)
    assert until >= before
    assert result == {"since": result["since"], "until": result["until"], "events": [], "count": 0}


@pytest.mark.parametrize("arguments, error", [
    ({"since": "1h", "until": "2h"}, "ValueError: since"),
    ({"since": "yesterday"}, "ValueError: Time expected as a duration"),
    ({"limit": 1001}, "ValueError: limit must be between 1 and 1000"),
])
def test_search_system_log_invalid_arguments(mcp_server, http, results, arguments, error):
    assert call_error(mcp_server, results, "search_system_log", **arguments).startswith(error)
    assert not http.calls


def test_search_system_log_size_cap(mcp_server, http, results):
    http.add("GET", "/api/v1/logs", [log_event(f"uuid-horey-{index}", message="m" * 400, targets=5)
                                     for index in range(100)])
    result = call(mcp_server, results, "search_system_log", limit=100)
    assert result["truncated"] is True
    assert result["count"] == len(result["events"]) < 100
    assert len(results[-1]) <= 20000 + 200


# endregion


def test_two_configurations_need_configuration_name(tmp_path, http, results):
    mcp_server = server(tmp_path, ("okta_api_configuration_dev_horey.json", CONFIGURATION),
                        ("okta_api_configuration_production_horey.json", CONFIGURATION))
    assert call_error(mcp_server, results, "check_connection") == (
        "ValueError: There are 2 okta_api configurations, pass configuration_name, one of: "
        "['okta_api_configuration_dev_horey.json', 'okta_api_configuration_production_horey.json']")
    http.add("GET", "/api/v1/groups", [group()])
    assert call(mcp_server, results, "check_connection",
                configuration_name="okta_api_configuration_dev_horey.json")["ok"] is True
