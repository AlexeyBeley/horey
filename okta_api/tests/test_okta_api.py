"""
Testing OktaAPI offline: requests and time.sleep are the fake Okta of conftest.py.

"""

import datetime
import logging
import pickle

import jwt
import pytest
import requests

from horey.okta_api.okta_api import MAX_ITEMS, PAGE_SIZE, RATE_LIMIT_ATTEMPTS, OktaAPI, OktaAPIError
from horey.okta_api.okta_api_configuration_policy import OktaAPIConfigurationPolicy
from horey.okta_api.okta_objects import OktaApplication
from conftest import (APP_ID, GROUP_ID, GROUP_ID_2, LOGIN, LOGIN_2, ORG_URL, TOKEN, USER_ID, USER_ID_2, FakeResponse,
                      app, group, log_event, next_link, okta_error, private_pem, user)

# pylint: disable= missing-function-docstring

pytestmark = pytest.mark.unit

SERVICE_APP_CLIENT_ID = "0oaHOREY000000000008"
TOKEN_URL = f"{ORG_URL}/oauth2/v1/token"


class Clock:
    """
    An injectable clock.

    """

    def __init__(self, now: float = 1767225600.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def api_token_api() -> OktaAPI:
    configuration = OktaAPIConfigurationPolicy()
    configuration.org_url = ORG_URL
    configuration.api_token = TOKEN
    return OktaAPI(configuration)


def service_app_api(key, clock: Clock | None = None, key_file_path: str | None = None) -> OktaAPI:
    configuration = OktaAPIConfigurationPolicy()
    configuration.org_url = ORG_URL
    configuration.client_id = SERVICE_APP_CLIENT_ID
    if key_file_path:
        configuration.private_key_file_path = key_file_path
    else:
        configuration.private_key = private_pem(key)
    configuration.private_key_id = "kid-horey"
    return OktaAPI(configuration, clock=clock or Clock())


@pytest.fixture(name="api")
def fixture_api(http) -> OktaAPI:
    del http
    return api_token_api()


def assert_read_only(http) -> None:
    """
    Every management call is a GET to <org_url>/api/v1, the only POST is the token request.
    """

    for call in http.calls:
        assert call["host"] == ORG_URL, call
        if call["method"] == "POST":
            assert call["path"] == "/oauth2/v1/token", call
        else:
            assert call["method"] == "GET", call
            assert call["path"].startswith("/api/v1/"), call


# region auth


def test_api_token_header(api, http):
    http.add("GET", "/api/v1/groups", [group()])
    assert api.check_connection() == {"org_url": ORG_URL, "auth_mode": "api_token", "ok": True}
    call = http.calls[0]
    assert call["headers"]["Authorization"] == f"SSWS {TOKEN}"
    assert call["headers"]["Accept"] == "application/json"
    assert call["headers"]["User-Agent"].startswith("horey.okta_api/")
    assert call["params"] == {"limit": 1}
    assert call["timeout"] == 60
    assert_read_only(http)


def test_repr_has_no_secrets(rsa_keys, http):
    del http
    assert TOKEN not in repr(api_token_api())
    assert repr(api_token_api()) == "OktaAPI(org_url='https://org-horey.okta.com', auth_mode='api_token')"
    assert "PRIVATE" not in repr(service_app_api(rsa_keys[0]))


def test_service_app_token_request(rsa_keys, http):
    clock = Clock()
    api = service_app_api(rsa_keys[0], clock)
    http.add_token()
    http.add("GET", "/api/v1/groups", [group()])

    assert api.check_connection() == {"org_url": ORG_URL, "auth_mode": "service_app", "ok": True,
                                      "scopes": ["okta.users.read", "okta.groups.read", "okta.apps.read",
                                                 "okta.logs.read"]}
    token_call, get_call = http.calls
    assert token_call["url"] == TOKEN_URL
    form = token_call["data"]
    assert form["grant_type"] == "client_credentials"
    assert form["scope"] == "okta.users.read okta.groups.read okta.apps.read okta.logs.read"
    assert form["client_assertion_type"] == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"

    assertion = form["client_assertion"]
    assert jwt.get_unverified_header(assertion) == {"alg": "RS256", "kid": "kid-horey", "typ": "JWT"}
    claims = jwt.decode(assertion, rsa_keys[0].public_key(), algorithms=["RS256"], audience=TOKEN_URL,
                        options={"verify_exp": False, "verify_iat": False})
    assert claims["iss"] == claims["sub"] == SERVICE_APP_CLIENT_ID
    assert claims["aud"] == TOKEN_URL
    assert claims["iat"] == int(clock.now)
    assert 0 < claims["exp"] - claims["iat"] <= 3600
    assert claims["jti"]
    assert get_call["headers"]["Authorization"] == "Bearer access-token-horey"
    assert_read_only(http)


def test_service_app_token_cached_and_renewed_after_expiry(rsa_keys, http):
    clock = Clock()
    api = service_app_api(rsa_keys[0], clock)
    http.add("POST", "/oauth2/v1/token",
             {"token_type": "Bearer", "expires_in": 3600, "access_token": "access-token-horey-1"},
             {"token_type": "Bearer", "expires_in": 3600, "access_token": "access-token-horey-2"})
    http.add("GET", "/api/v1/groups", [group()])

    api.list_groups()
    clock.now += 3000
    api.list_groups()
    assert len(http.calls_of("POST", "/oauth2/v1/token")) == 1

    # Within TOKEN_EXPIRY_MARGIN_SECONDS of the expiry: renewed.
    clock.now += 541
    api.list_groups()
    assert len(http.calls_of("POST", "/oauth2/v1/token")) == 2
    assert [call["headers"]["Authorization"] for call in http.calls_of("GET", "/api/v1/groups")] == [
        "Bearer access-token-horey-1", "Bearer access-token-horey-1", "Bearer access-token-horey-2"]


def test_service_app_401_renews_the_token_once(rsa_keys, http):
    api = service_app_api(rsa_keys[0])
    http.add("POST", "/oauth2/v1/token",
             {"token_type": "Bearer", "expires_in": 3600, "access_token": "access-token-horey-1"},
             {"token_type": "Bearer", "expires_in": 3600, "access_token": "access-token-horey-2"})
    http.add("GET", "/api/v1/groups", okta_error(401, "E0000011", "Invalid token provided"), [group()])

    assert [found.id for found in api.list_groups()] == [GROUP_ID]
    assert len(http.calls_of("POST", "/oauth2/v1/token")) == 2
    assert [call["headers"]["Authorization"] for call in http.calls_of("GET", "/api/v1/groups")] == [
        "Bearer access-token-horey-1", "Bearer access-token-horey-2"]


def test_service_app_401_twice_raises(rsa_keys, http):
    api = service_app_api(rsa_keys[0])
    http.add_token()
    http.add("GET", "/api/v1/groups", okta_error(401, "E0000011", "Invalid token provided"))
    with pytest.raises(OktaAPIError, match="E0000011") as error_info:
        api.list_groups()
    assert len(http.calls_of("GET", "/api/v1/groups")) == 2
    assert "access-token-horey" not in str(error_info.value)


def test_api_token_401_is_not_retried(api, http):
    http.add("GET", "/api/v1/groups", okta_error(401, "E0000011", "Invalid token provided"))
    with pytest.raises(OktaAPIError) as error_info:
        api.list_groups()
    assert len(http.calls) == 1
    assert str(error_info.value) == ("Okta GET /api/v1/groups failed: E0000011 Invalid token provided (HTTP 401). "
                                     "Check api_token / the service app credentials in the okta_api configuration.")


def test_service_app_private_key_file_loaded_lazily(rsa_keys, http, tmp_path):
    key_file_path = tmp_path / "okta_api_private_key.pem"
    api = service_app_api(None, key_file_path=str(key_file_path))
    key_file_path.write_text(private_pem(rsa_keys[1]))
    http.add_token()
    http.add("GET", "/api/v1/groups", [group()])
    api.list_groups()
    jwt.decode(http.calls[0]["data"]["client_assertion"], rsa_keys[1].public_key(), algorithms=["RS256"],
               audience=TOKEN_URL, options={"verify_exp": False, "verify_iat": False})


def test_service_app_invalid_private_key(http):
    configuration = OktaAPIConfigurationPolicy()
    configuration.org_url = ORG_URL
    configuration.client_id = SERVICE_APP_CLIENT_ID
    configuration.private_key = "-----BEGIN PRIVATE KEY-----\nprivate-key-horey\n-----END PRIVATE KEY-----\n"
    api = OktaAPI(configuration)
    with pytest.raises(ValueError, match="not a valid PEM RSA private key") as error_info:
        api.list_groups()
    assert "private-key-horey" not in str(error_info.value)
    assert error_info.value.__cause__ is None and error_info.value.__suppress_context__
    assert not http.calls


@pytest.mark.parametrize("response, error_code, hint", [
    (FakeResponse({"error": "invalid_client", "error_description": "The client_assertion signature is invalid."},
                  401), "invalid_client", "Check api_token"),
    (FakeResponse({"error": "invalid_scope", "error_description": "The requested scope is invalid."}, 400),
     "invalid_scope", "service app scopes"),
    (FakeResponse({"error": "invalid_dpop_proof", "error_description": "The DPoP proof JWT header is missing."}, 400),
     "invalid_dpop_proof", "disable \"Require Demonstrating Proof of Possession"),
])
def test_service_app_token_errors(rsa_keys, http, response, error_code, hint):
    api = service_app_api(rsa_keys[0])
    http.add("POST", "/oauth2/v1/token", response)
    with pytest.raises(OktaAPIError) as error_info:
        api.check_connection()
    error = error_info.value
    assert (error.method, error.path, error.error_code) == ("POST", "/oauth2/v1/token", error_code)
    assert hint in str(error)
    assert http.calls[0]["data"]["client_assertion"] not in str(error)
    assert not http.calls_of("GET", "/api/v1/groups")


def test_service_app_token_connection_error_does_not_chain(rsa_keys, http):
    api = service_app_api(rsa_keys[0])
    http.add("POST", "/oauth2/v1/token", requests.exceptions.ConnectionError("connection refused client_assertion=x"))
    with pytest.raises(OktaAPIError, match="connection_error") as error_info:
        api.check_connection()
    assert error_info.value.__cause__ is None and error_info.value.__suppress_context__


# endregion

# region pagination


def test_pagination_follows_next_links(api, http):
    http.add("GET", "/api/v1/users",
             FakeResponse([user(USER_ID)], headers=next_link("/api/v1/users", "cursor-horey-1")),
             FakeResponse([user(USER_ID_2, LOGIN_2)], headers=next_link("/api/v1/users", "cursor-horey-2")),
             FakeResponse([user("00uHOREY000000000003", "user-horey-3@horey.com")]))
    users = api.list_users()
    assert [found.id for found in users] == [USER_ID, USER_ID_2, "00uHOREY000000000003"]
    first, second, third = http.calls
    assert first["params"] == {"limit": PAGE_SIZE}
    assert (second["params"], second["query"]) == ({}, {"after": "cursor-horey-1", "limit": "200"})
    assert third["query"] == {"after": "cursor-horey-2", "limit": "200"}
    assert all(call["headers"]["Authorization"] == f"SSWS {TOKEN}" for call in http.calls)


def test_pagination_stops_on_an_empty_page(api, http):
    http.add("GET", "/api/v1/logs",
             FakeResponse([log_event()], headers=next_link("/api/v1/logs", "cursor-horey-1")),
             FakeResponse([], headers=next_link("/api/v1/logs", "cursor-horey-2")))
    now = datetime.datetime(2026, 6, 1, 12, tzinfo=datetime.timezone.utc)
    assert len(api.list_log_events(now - datetime.timedelta(hours=1), now)) == 1
    assert len(http.calls) == 2


def test_pagination_stops_at_max_items(api, http):
    http.add("GET", "/api/v1/groups",
             FakeResponse([group(GROUP_ID), group(GROUP_ID_2, "group-horey-readers")],
                          headers=next_link("/api/v1/groups", "cursor-horey-1")))
    assert [found.id for found in api.list_groups(max_items=1)] == [GROUP_ID]
    assert len(http.calls) == 1
    # A small max_items asks for a small page.
    assert http.calls[0]["params"] == {"limit": 1}


def test_pagination_caller_limit_kept(api, http):
    http.add("GET", "/api/v1/groups", [group()])
    list(api.paginate("/api/v1/groups", {"limit": 7}))
    assert http.calls[0]["params"] == {"limit": 7}


def test_pagination_capped_at_max_items(api, http):
    http.add("GET", "/api/v1/groups", FakeResponse([group()], headers=next_link("/api/v1/groups", "cursor-horey")))
    assert len(list(api.paginate("/api/v1/groups", max_items=MAX_ITEMS + 5))) == MAX_ITEMS


@pytest.mark.parametrize("link", [
    "https://horey.com/api/v1/users?after=x",
    "https://org-horey.okta.com.horey.com/api/v1/users?after=x",
    "http://org-horey.okta.com/api/v1/users?after=x",
    "https://org-horey.okta.com/oauth2/v1/token?after=x",
])
def test_next_link_to_another_url_refused(api, http, link):
    http.add("GET", "/api/v1/users", FakeResponse([user()], links={"next": {"url": link, "rel": "next"}}))
    with pytest.raises(ValueError, match="Refusing to follow a link outside https://org-horey.okta.com/api/v1"):
        api.list_users()
    assert len(http.calls) == 1


# endregion

# region retries


def test_rate_limit_sleeps_until_reset(http):
    clock = Clock()
    configuration = OktaAPIConfigurationPolicy()
    configuration.org_url = ORG_URL
    configuration.api_token = TOKEN
    api = OktaAPI(configuration, clock=clock)
    http.add("GET", "/api/v1/groups",
             okta_error(429, "E0000047", "API call exceeded rate limit due to too many requests.",
                        headers={"X-Rate-Limit-Reset": str(int(clock.now) + 7)}),
             okta_error(429, "E0000047", "API call exceeded rate limit due to too many requests.",
                        headers={"X-Rate-Limit-Reset": str(int(clock.now) + 600)}),
             [group()])
    assert len(api.list_groups()) == 1
    assert http.sleeps == [7, 60]


def test_rate_limit_without_reset_header_and_past_reset(http):
    clock = Clock()
    configuration = OktaAPIConfigurationPolicy()
    configuration.org_url = ORG_URL
    configuration.api_token = TOKEN
    api = OktaAPI(configuration, clock=clock)
    http.add("GET", "/api/v1/groups", okta_error(429, "E0000047", "Rate limit"),
             okta_error(429, "E0000047", "Rate limit", headers={"X-Rate-Limit-Reset": str(int(clock.now) - 5)}),
             [group()])
    api.list_groups()
    assert http.sleeps == [1, 1]


def test_rate_limit_gives_up(api, http):
    http.add("GET", "/api/v1/groups", okta_error(429, "E0000047", "API call exceeded rate limit"))
    with pytest.raises(OktaAPIError) as error_info:
        api.list_groups()
    assert len(http.calls) == RATE_LIMIT_ATTEMPTS
    assert len(http.sleeps) == RATE_LIMIT_ATTEMPTS - 1
    assert error_info.value.error_code == "E0000047"
    assert error_info.value.retry_after == 1
    assert str(error_info.value).endswith("(retry after 1s, HTTP 429). Okta rate limit: retry later.")


def test_server_error_retried_then_raised(api, http):
    http.add("GET", "/api/v1/groups", FakeResponse(text="<html>bad gateway</html>", status_code=502))
    with pytest.raises(OktaAPIError) as error_info:
        api.list_groups()
    assert len(http.calls) == 3
    assert http.sleeps == [1, 2]
    assert str(error_info.value) == ("Okta GET /api/v1/groups failed: http_502. Okta could not be reached or failed: "
                                     "retry later.")


def test_server_error_then_success(api, http):
    http.add("GET", "/api/v1/groups", FakeResponse(text="", status_code=503), [group()])
    assert len(api.list_groups()) == 1
    assert http.sleeps == [1]


@pytest.mark.parametrize("exception, error_code", [
    (requests.exceptions.ConnectionError("Max retries exceeded with url: /api/v1/users?search=secret-horey"),
     "connection_error"),
    (requests.exceptions.ReadTimeout("read timed out"), "timeout"),
])
def test_connection_errors_retried_then_raised(api, http, exception, error_code):
    http.add("GET", "/api/v1/users", exception)
    with pytest.raises(OktaAPIError) as error_info:
        api.list_users(search='profile.login eq "secret-horey"')
    assert len(http.calls) == 3
    assert http.sleeps == [1, 2]
    assert error_info.value.error_code == error_code
    assert error_info.value.__cause__ is None and error_info.value.__suppress_context__
    assert "secret-horey" not in str(error_info.value)


# endregion

# region errors


@pytest.mark.parametrize("response, error_code, hint", [
    (okta_error(404, "E0000007", "Not found: Resource not found: 00gHOREY000000000001 (UserGroup)"), "E0000007",
     "Check the id, login or name."),
    (okta_error(403, "E0000006", "You do not have permission to perform the requested action"), "E0000006",
     "Okta admin role / service app scopes"),
    (okta_error(401, "E0000011", "Invalid token provided"), "E0000011", "Check api_token"),
    (okta_error(403, "E0000015", "You do not have permission to access the feature you are requesting"), "E0000015",
     "Okta admin role"),
])
def test_errors_map_to_okta_api_error(api, http, response, error_code, hint):
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", response)
    with pytest.raises(OktaAPIError) as error_info:
        api.get_group(GROUP_ID)
    error = error_info.value
    assert (error.method, error.path, error.status_code, error.error_code) == (
        "GET", f"/api/v1/groups/{GROUP_ID}", response.status_code, error_code)
    assert error.error_summary == response.json()["errorSummary"]
    assert error.error_id == "oaeHOREY000000000001"
    assert str(error).endswith(hint) or hint in str(error)
    assert TOKEN not in str(error)
    assert "Authorization" not in str(error) and "SSWS" not in str(error)
    assert http.sleeps == []


def test_error_message_format_and_causes(api, http):
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", okta_error(404, "E0000007", "Not found: Resource not found"))
    with pytest.raises(OktaAPIError) as error_info:
        api.get_group(GROUP_ID)
    assert str(error_info.value) == ("Okta GET /api/v1/groups/00gHOREY000000000001 failed: E0000007 Not found: "
                                     "Resource not found (HTTP 404). Check the id, login or name.")

    http.add("GET", "/api/v1/users", okta_error(400, "E0000031", "Invalid search criteria.",
                                                causes=("Invalid search criteria: profile.login eq",)))
    with pytest.raises(OktaAPIError) as error_info:
        api.list_users(search='profile.login eq "user-horey-secret@horey.com"')
    message = str(error_info.value)
    assert message == ("Okta GET /api/v1/users failed: E0000031 Invalid search criteria (Invalid search criteria: "
                       "profile.login eq, HTTP 400).")
    assert "user-horey-secret" not in message and "?" not in message


def test_non_json_error_body(api, http):
    http.add("GET", "/api/v1/groups", FakeResponse(text="<html>forbidden</html>", status_code=403))
    with pytest.raises(OktaAPIError) as error_info:
        api.list_groups(search='type eq "OKTA_GROUP"')
    assert error_info.value.error_code == "http_403"
    assert str(error_info.value) == ("Okta GET /api/v1/groups failed: http_403. The token lacks the permission or "
                                     "scope: Okta admin role / service app scopes (okta.users.read, okta.groups.read, "
                                     "okta.apps.read, okta.logs.read).")


def test_okta_api_error_pickles():
    error = OktaAPIError("GET", "/api/v1/users?q=secret-horey", 429, "E0000047", "Rate limit", "oaeHOREY000000000001",
                         ["cause-horey"], 5)
    assert error.path == "/api/v1/users"
    copy = pickle.loads(pickle.dumps(error))
    assert str(copy) == str(error)
    assert (copy.error_causes, copy.retry_after, copy.error_id) == (["cause-horey"], 5, "oaeHOREY000000000001")


def test_invalid_json_response(api, http):
    http.add("GET", f"/api/v1/users/{USER_ID}", FakeResponse(text="not json"))
    with pytest.raises(OktaAPIError, match="invalid_response"):
        api.get_user(USER_ID)


# endregion

# region users


def test_get_user_url_encodes_logins(api, http):
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    found = api.get_user(LOGIN)
    assert http.calls[0]["url"] == f"{ORG_URL}/api/v1/users/user-horey%40horey.com"
    assert (found.id, found.login, found.email, found.full_name, found.status) == (
        USER_ID, LOGIN, LOGIN, "User Horey", "ACTIVE")
    assert found.password_changed == "2026-02-01T00:00:00.000Z"
    assert "password" not in str(found.dict_src)
    assert "dict_src" not in repr(found)


def test_get_user_escapes_path_characters(api, http):
    http.add("GET", "/api/v1/users/user-horey%2F..%2Fgroups", user())
    api.get_user("user-horey/../groups")
    assert http.calls[0]["path"] == "/api/v1/users/user-horey%2F..%2Fgroups"


def test_list_users_parameters(api, http):
    http.add("GET", "/api/v1/users", [user()])
    api.list_users(query="user-horey", filter_expression='status eq "ACTIVE"')
    assert http.calls[0]["params"] == {"q": "user-horey", "filter": 'status eq "ACTIVE"', "limit": 200}
    api.list_users(search='profile.department eq "department-horey"')
    assert http.calls[1]["params"] == {"search": 'profile.department eq "department-horey"', "limit": 200}


def test_query_and_search_together_raise(api, http):
    with pytest.raises(ValueError, match="can not be combined"):
        api.list_users(query="user-horey", search='status eq "ACTIVE"')
    with pytest.raises(ValueError, match="can not be combined"):
        api.list_groups(query="group-horey", search='type eq "OKTA_GROUP"')
    assert not http.calls


def test_list_user_groups(api, http):
    http.add("GET", f"/api/v1/users/{USER_ID}/groups", [group(), group(GROUP_ID_2, "group-horey-readers")])
    assert [found.name for found in api.list_user_groups(USER_ID)] == ["group-horey", "group-horey-readers"]


# endregion

# region groups


def test_find_groups_by_name_escapes_and_matches_exactly(api, http):
    http.add("GET", "/api/v1/groups", [group(GROUP_ID, 'group "horey" \\ readers'),
                                       group(GROUP_ID_2, 'GROUP "HOREY" \\ READERS')])
    found = api.find_groups_by_name('group "horey" \\ readers')
    assert [match.id for match in found] == [GROUP_ID]
    assert http.calls[0]["params"]["search"] == 'profile.name eq "group \\"horey\\" \\\\ readers"'


def test_resolve_group_by_id(api, http):
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", group())
    assert api.resolve_group(GROUP_ID).name == "group-horey"
    assert not http.calls_of("GET", "/api/v1/groups")


def test_resolve_group_by_name(api, http):
    http.add("GET", "/api/v1/groups", [group()])
    assert api.resolve_group("group-horey").id == GROUP_ID


def test_resolve_group_not_found(api, http):
    http.add("GET", "/api/v1/groups", [group(GROUP_ID, "group-horey-readers")])
    with pytest.raises(ValueError, match="group group-horey not found"):
        api.resolve_group("group-horey")


def test_resolve_group_duplicate_names(api, http):
    http.add("GET", "/api/v1/groups", [group(GROUP_ID), group(GROUP_ID_2)])
    with pytest.raises(ValueError, match=f"2 groups are named group-horey, pass the group id instead: {GROUP_ID}, "
                                         f"{GROUP_ID_2}"):
        api.resolve_group("group-horey")


@pytest.mark.parametrize("groups, expected", [([group(GROUP_ID_2), group()], True), ([group(GROUP_ID_2)], False)])
def test_is_user_in_group_scans_user_groups(api, http, groups, expected):
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    http.add("GET", "/api/v1/groups", [group()])
    http.add("GET", f"/api/v1/users/{USER_ID}/groups", groups)
    okta_user, okta_group, is_member = api.is_user_in_group(LOGIN, "group-horey")
    assert (okta_user.id, okta_group.id, is_member) == (USER_ID, GROUP_ID, expected)
    assert not http.calls_of("GET", f"/api/v1/groups/{GROUP_ID}/users")


def test_list_group_users_status_filter(api, http):
    http.add("GET", f"/api/v1/groups/{GROUP_ID}/users",
             [user(USER_ID, status="SUSPENDED"), user(USER_ID_2, LOGIN_2), user("00uHOREY000000000003", status="ACTIVE")])
    assert [found.id for found in api.list_group_users(GROUP_ID, max_items=1, status="ACTIVE")] == [USER_ID_2]
    assert [found.id for found in api.list_group_users(GROUP_ID)] == [USER_ID, USER_ID_2, "00uHOREY000000000003"]


# endregion

# region applications


def test_list_apps_filter(api, http):
    http.add("GET", "/api/v1/apps", [app()])
    api.list_apps()
    api.list_apps(query="App", include_inactive=True)
    assert http.calls[0]["params"] == {"filter": 'status eq "ACTIVE"', "limit": 200}
    assert http.calls[1]["params"] == {"q": "App", "limit": 200}


def test_resolve_app_by_id_and_by_label(api, http):
    http.add("GET", f"/api/v1/apps/{APP_ID}", app())
    http.add("GET", "/api/v1/apps", [app(), app("0oaHOREY000000000002", "App Horey Two", "oidc_client")])
    assert api.resolve_app(APP_ID).label == "App Horey"
    assert api.resolve_app("app horey").id == APP_ID
    assert http.calls[-1]["params"] == {"q": "app horey", "limit": 200}


def test_resolve_app_ambiguous_and_not_found(api, http):
    http.add("GET", "/api/v1/apps", [app(), app("0oaHOREY000000000002", "App Horey Two", "oidc_client")])
    with pytest.raises(ValueError, match="2 apps are labeled or named oidc_client"):
        api.resolve_app("oidc_client")
    with pytest.raises(ValueError, match="app App Horey Three not found"):
        api.resolve_app("App Horey Three")


def test_application_from_dict_drops_secrets():
    okta_app = OktaApplication.from_dict(app())
    assert okta_app.client_id == "0oaHOREY000000000009"
    assert okta_app.token_endpoint_auth_method == "client_secret_basic"
    assert okta_app.oauth_client == {
        "redirect_uris": ["https://horey.com/app-horey/callback"],
        "post_logout_redirect_uris": ["https://horey.com/app-horey"],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "application_type": "web", "initiate_login_uri": "https://horey.com/app-horey/login", "pkce_required": True}
    text = f"{okta_app.dict_src} {okta_app}"
    for secret in ("client-secret-horey", "private-key-horey", "secret-key-horey", "secret-rotation-horey"):
        assert secret not in text, secret
    for key in ("client_secret", "privateKey", "secretKey", "privateExponent", "client_secret_rotation"):
        assert f"'{key}'" not in text, key


def test_list_app_user_assignments_never_returns_passwords(api, http):
    http.add("GET", f"/api/v1/apps/{APP_ID}/users", [
        {"id": USER_ID, "scope": "USER", "status": "ACTIVE", "profile": {"phone": "+1-555-0100"},
         "credentials": {"userName": LOGIN, "password": {"value": "password-horey"}}},
        {"id": USER_ID_2, "scope": "GROUP", "status": "ACTIVE", "credentials": {"userName": LOGIN_2}}])
    assignments = api.list_app_user_assignments(APP_ID)
    assert assignments == [{"id": USER_ID, "scope": "USER", "status": "ACTIVE", "user_name": LOGIN},
                           {"id": USER_ID_2, "scope": "GROUP", "status": "ACTIVE", "user_name": LOGIN_2}]
    assert "password-horey" not in str(assignments)
    assert api.list_app_user_assignments(APP_ID, scope="USER") == assignments[:1]


def test_list_app_group_assignments_sanitized(api, http):
    http.add("GET", f"/api/v1/apps/{APP_ID}/groups", [{"id": GROUP_ID, "priority": 0,
                                                        "profile": {"secretAttribute": "secret-horey"}}])
    assert api.list_app_group_assignments(APP_ID) == [{"id": GROUP_ID, "priority": 0, "profile": {}}]


# endregion

# region system log


def test_list_log_events_always_sends_until(api, http):
    http.add("GET", "/api/v1/logs", [log_event(), log_event("uuid-horey-2")])
    since = datetime.datetime(2026, 6, 1, 10, 0, 0, 123456, tzinfo=datetime.timezone.utc)
    until = datetime.datetime(2026, 6, 1, 13, 0)  # naive: UTC
    events = api.list_log_events(since, until, filter_expression='eventType eq "user.session.start"',
                                 query="horey", max_items=5)
    assert [event.uuid for event in events] == ["uuid-horey-1", "uuid-horey-2"]
    assert http.calls[0]["params"] == {"since": "2026-06-01T10:00:00.123Z", "until": "2026-06-01T13:00:00.000Z",
                                       "sortOrder": "DESCENDING", "filter": 'eventType eq "user.session.start"',
                                       "q": "horey", "limit": 5}
    assert events[0].actor == {"id": USER_ID, "type": "User", "alternate_id": LOGIN, "display_name": "User Horey"}
    assert events[0].client_ip == "192.0.2.1"


def test_list_log_events_since_must_be_before_until(api, http):
    now = datetime.datetime(2026, 6, 1, 12, tzinfo=datetime.timezone.utc)
    for since in (now, now + datetime.timedelta(seconds=1)):
        with pytest.raises(ValueError, match="must be before until"):
            api.list_log_events(since, now)
    with pytest.raises(ValueError, match="sort_order"):
        api.list_log_events(now - datetime.timedelta(hours=1), now, sort_order="RANDOM")
    assert not http.calls


# endregion


def test_every_call_is_a_get_to_the_management_api(rsa_keys, http):
    api = service_app_api(rsa_keys[0])
    http.add_token()
    http.add("GET", "/api/v1/groups", [group()])
    http.add("GET", f"/api/v1/groups/{GROUP_ID}", group())
    http.add("GET", f"/api/v1/groups/{GROUP_ID}/users", [user()])
    http.add("GET", "/api/v1/users", [user()])
    http.add("GET", "/api/v1/users/user-horey%40horey.com", user())
    http.add("GET", f"/api/v1/users/{USER_ID}/groups", [group()])
    http.add("GET", "/api/v1/apps", [app()])
    http.add("GET", f"/api/v1/apps/{APP_ID}", app())
    http.add("GET", f"/api/v1/apps/{APP_ID}/groups", [{"id": GROUP_ID, "priority": 0}])
    http.add("GET", f"/api/v1/apps/{APP_ID}/users", [{"id": USER_ID, "scope": "USER", "status": "ACTIVE"}])
    http.add("GET", "/api/v1/logs", [log_event()])

    now = datetime.datetime(2026, 6, 1, 12, tzinfo=datetime.timezone.utc)
    api.check_connection()
    api.list_users()
    api.get_user(LOGIN)
    api.list_user_groups(USER_ID)
    api.list_groups()
    api.get_group(GROUP_ID)
    api.resolve_group("group-horey")
    api.list_group_users(GROUP_ID)
    api.is_user_in_group(LOGIN, GROUP_ID)
    api.list_apps()
    api.get_app(APP_ID)
    api.resolve_app("App Horey")
    api.list_app_group_assignments(APP_ID)
    api.list_app_user_assignments(APP_ID)
    api.list_log_events(now - datetime.timedelta(hours=1), now)

    assert len(http.calls) > 15
    assert_read_only(http)
    assert len(http.calls_of("POST", "/oauth2/v1/token")) == 1


def test_logs_have_no_secrets(rsa_keys, http, caplog):
    caplog.set_level(logging.DEBUG)
    api = service_app_api(rsa_keys[0])
    http.add("POST", "/oauth2/v1/token",
             {"token_type": "Bearer", "expires_in": 3600, "access_token": "access-token-horey-1"},
             {"token_type": "Bearer", "expires_in": 3600, "access_token": "access-token-horey-2"})
    http.add("GET", "/api/v1/users", okta_error(401, "E0000011", "Invalid token provided"),
             okta_error(429, "E0000047", "Rate limit"), FakeResponse(text="", status_code=503),
             requests.exceptions.ConnectionError("Max retries exceeded with url: /api/v1/users?search=secret-horey"),
             [user()])
    assert len(api.list_users(search='profile.login eq "secret-horey"')) == 1
    assert http.sleeps == [1, 1, 2]

    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "renewing the service app token" in log_text and "retrying in" in log_text
    secrets = ["access-token-horey", "secret-horey", "Bearer", private_pem(rsa_keys[0]).splitlines()[5]]
    secrets += [call["data"]["client_assertion"] for call in http.calls_of("POST", "/oauth2/v1/token")]
    for secret in secrets:
        assert secret not in log_text, secret
