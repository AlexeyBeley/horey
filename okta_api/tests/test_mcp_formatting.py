"""
Testing the horey.okta_api MCP result formatting: pure functions.

"""

import json

import pytest

from horey.okta_api.mcp_formatting import (MAX_OUTPUT_CHARACTERS, TEXT_LENGTH, check_limit, fit_to_size, list_result,
                                           summarize_app, summarize_app_detail, summarize_group, summarize_log_event,
                                           summarize_user, summarize_user_detail, truncate)
from horey.okta_api.okta_objects import OktaApplication, OktaGroup, OktaLogEvent, OktaUser
from conftest import CLIENT_SECRET, app, group, log_event, user

# pylint: disable= missing-function-docstring

pytestmark = pytest.mark.unit


def test_summarize_user_only_allowed_keys():
    summary = summarize_user(OktaUser.from_dict(user()))
    assert summary == {"id": "00uHOREY000000000001", "login": "user-horey@horey.com", "email": "user-horey@horey.com",
                       "name": "User Horey", "status": "ACTIVE", "title": "Engineer", "department": "department-horey",
                       "last_login": "2026-06-01T10:00:00.000Z"}
    text = json.dumps(summary)
    for value in ("+1-555-0100", "1 Horey Street", "4242", "manager-horey", "question-horey"):
        assert value not in text


def test_summarize_user_missing_fields_dropped():
    summary = summarize_user(OktaUser.from_dict({"id": "00uHOREY000000000001", "status": "STAGED",
                                                 "profile": {"login": "user-horey@horey.com"}}))
    assert summary == {"id": "00uHOREY000000000001", "login": "user-horey@horey.com", "status": "STAGED"}


def test_summarize_user_display_name_fallback():
    okta_user = OktaUser.from_dict(user(firstName=None, lastName=None, displayName="Horey"))
    assert summarize_user(okta_user)["name"] == "Horey"


def test_summarize_user_detail():
    summary = summarize_user_detail(OktaUser.from_dict(user()))
    assert set(summary) == {"id", "login", "email", "name", "status", "title", "department", "last_login", "created",
                            "activated", "status_changed", "last_updated", "password_changed"}


def test_summarize_group_truncates_description():
    summary = summarize_group(OktaGroup.from_dict(group(description="d" * (TEXT_LENGTH + 10))))
    assert summary["description"] == "d" * TEXT_LENGTH + "...[truncated]"
    assert set(summary) == {"id", "name", "type", "description"}


def test_summarize_app_and_detail_never_have_secrets():
    okta_app = OktaApplication.from_dict(app())
    assert summarize_app(okta_app) == {"id": "0oaHOREY000000000001", "label": "App Horey", "name": "oidc_client",
                                       "status": "ACTIVE", "sign_on_mode": "OPENID_CONNECT"}
    detail = summarize_app_detail(okta_app)
    assert detail["client_id"] == "0oaHOREY000000000009"
    assert detail["token_endpoint_auth_method"] == "client_secret_basic"
    assert detail["oauth_client"]["redirect_uris"] == ["https://horey.com/app-horey/callback"]
    text = json.dumps(detail)
    for secret in (CLIENT_SECRET, "private-key-horey", "secret-key-horey", "secret-rotation-horey", "d-horey"):
        assert secret not in text, secret


def test_summarize_app_detail_sanitizes_again():
    okta_app = OktaApplication(id="0oaHOREY000000000001", oauth_client={"redirect_uris": [],
                                                                        "client_secret": CLIENT_SECRET})
    assert CLIENT_SECRET not in json.dumps(summarize_app_detail(okta_app))


def test_summarize_app_without_oauth_client():
    okta_app = OktaApplication.from_dict({"id": "0oaHOREY000000000001", "label": "App Horey", "signOnMode": "SAML_2_0"})
    assert summarize_app_detail(okta_app) == {"id": "0oaHOREY000000000001", "label": "App Horey",
                                              "sign_on_mode": "SAML_2_0"}


def test_summarize_log_event():
    summary = summarize_log_event(OktaLogEvent.from_dict(log_event(outcome="FAILURE", targets=7,
                                                                   message="m" * (TEXT_LENGTH + 1))))
    assert summary["outcome"] == "FAILURE"
    assert summary["reason"] == "INVALID_CREDENTIALS"
    assert summary["message"].endswith("...[truncated]")
    assert summary["actor"] == {"type": "User", "alternate_id": "user-horey@horey.com", "display_name": "User Horey"}
    assert summary["client_ip"] == "192.0.2.1"
    assert len(summary["targets"]) == 5
    assert summary["targets"][0] == {"type": "AppInstance", "alternate_id": "app-horey-0", "display_name": "App Horey 0"}
    assert set(summary) == {"published", "event_type", "severity", "outcome", "reason", "message", "actor", "client_ip",
                            "targets"}
    assert "debugData" not in json.dumps(summary) and "agent-horey" not in json.dumps(summary)


def test_truncate():
    assert truncate("horey", 5) == "horey"
    assert truncate("horey!", 5) == "horey...[truncated]"


def test_fit_to_size_truncates_and_flags():
    result = {"items": [{"text": "x" * 1000} for _ in range(100)]}
    fit_to_size(result, "items")
    assert result["truncated"] is True
    assert 0 < len(result["items"]) < 100
    assert len(json.dumps(result)) <= MAX_OUTPUT_CHARACTERS

    small = {"items": [1, 2, 3]}
    assert fit_to_size(small, "items") == {"items": [1, 2, 3]}


def test_list_result():
    assert list_result({"users": [1, 2]}, "users", more=False) == {"users": [1, 2], "count": 2}
    assert list_result({"users": [1, 2]}, "users", more=True) == {"users": [1, 2], "truncated": True, "count": 2}


@pytest.mark.parametrize("limit", [0, -1, 501, True, 1.5, "10", None])
def test_check_limit_rejects(limit):
    with pytest.raises(ValueError, match="limit must be between 1 and 500"):
        check_limit(limit, 500)


def test_check_limit_bounds():
    check_limit(1, 500)
    check_limit(500, 500)
