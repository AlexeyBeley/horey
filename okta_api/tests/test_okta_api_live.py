"""
Testing horey.okta_api against the real Okta API: GET requests only.
Never part of -m unit: run it explicitly with -m okta_live.
Uses the ignore directory configuration, read inside the test: okta_api_configuration_values.py, and optionally
okta_api_mock_values.py whose main() returns {"user": <login>, "group": <group name>}.
Prints summaries only, never raw objects.

"""

import datetime
import json
import os

import pytest

from horey.common_utils.common_utils import CommonUtils
from horey.okta_api.mcp_formatting import summarize_group, summarize_log_event, summarize_user
from horey.okta_api.okta_api import OktaAPI
from horey.okta_api.okta_api_configuration_policy import OktaAPIConfigurationPolicy

# pylint: disable= missing-function-docstring

IGNORE_DIR_PATH = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "ignore"))
CONFIGURATION_FILE_PATH = os.path.join(IGNORE_DIR_PATH, "okta_api_configuration_values.py")
MOCK_VALUES_FILE_PATH = os.path.join(IGNORE_DIR_PATH, "okta_api_mock_values.py")


@pytest.fixture(name="okta_api")
def fixture_okta_api(request) -> OktaAPI:
    if "okta_live" not in (request.config.option.markexpr or ""):
        pytest.skip("Calls the real Okta API: run it explicitly with -m okta_live")
    if not os.path.isfile(CONFIGURATION_FILE_PATH):
        pytest.skip(f"Needs okta_api_configuration_values.py in {IGNORE_DIR_PATH}")

    configuration = OktaAPIConfigurationPolicy()
    configuration.configuration_file_full_path = CONFIGURATION_FILE_PATH
    configuration.init_from_file()
    return OktaAPI(configuration)


@pytest.fixture(name="mock_values")
def fixture_mock_values() -> dict[str, str]:
    if not os.path.isfile(MOCK_VALUES_FILE_PATH):
        pytest.skip(f"Needs okta_api_mock_values.py in {IGNORE_DIR_PATH}: main() -> {{'user': ..., 'group': ...}}")
    return CommonUtils.load_object_from_module(MOCK_VALUES_FILE_PATH, "main")


def show(title: str, value) -> None:
    print(f"{title}: {json.dumps(value, default=str)}")


@pytest.mark.okta_live
def test_check_connection(okta_api):
    result = okta_api.check_connection()
    show("check_connection", result)
    assert result["ok"] is True


@pytest.mark.okta_live
def test_list_groups(okta_api):
    groups = okta_api.list_groups(max_items=5)
    show("list_groups", [summarize_group(group) for group in groups])
    assert len(groups) <= 5


@pytest.mark.okta_live
def test_user_and_groups(okta_api, mock_values):
    user = okta_api.get_user(mock_values["user"])
    show("get_user", summarize_user(user))
    groups = okta_api.list_user_groups(str(user.id))
    show("list_user_groups", [summarize_group(group) for group in groups])
    assert user.id


@pytest.mark.okta_live
def test_is_user_in_group(okta_api, mock_values):
    user, group, is_member = okta_api.is_user_in_group(mock_values["user"], mock_values["group"])
    show("is_user_in_group", {"user": user.id, "group": summarize_group(group), "is_member": is_member})
    assert is_member is True


@pytest.mark.okta_live
def test_list_log_events_last_hour(okta_api):
    until = datetime.datetime.now(datetime.timezone.utc)
    events = okta_api.list_log_events(until - datetime.timedelta(hours=1), until, max_items=5)
    show("list_log_events", [summarize_log_event(event) for event in events])
    assert len(events) <= 5
