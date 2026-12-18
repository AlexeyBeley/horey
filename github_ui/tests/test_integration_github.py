"""
Opt-in integration test against real GitHub. Skipped unless GITHUB_UI_IT_OWNER, GITHUB_UI_IT_PAT,
GITHUB_UI_IT_REPO and GITHUB_UI_IT_WORKFLOW_FILE are set.

build/_build/_venv/bin/python -m pytest github_ui/tests -m integration
"""

# pylint: disable=missing-function-docstring

import os
from datetime import datetime, timedelta, timezone

import pytest

from horey.github_ui.github_ui_configuration_policy import GithubUIConfigurationPolicy
from horey.github_ui.item_state import STATUSES
from horey.github_ui.monitor import GithubUIMonitor
from horey.github_ui.monitored_item import MonitoredItem

VARIABLES = ("GITHUB_UI_IT_OWNER", "GITHUB_UI_IT_PAT", "GITHUB_UI_IT_REPO", "GITHUB_UI_IT_WORKFLOW_FILE")


@pytest.mark.integration
@pytest.mark.skipif(not all(os.environ.get(name) for name in VARIABLES),
                    reason=f"set {', '.join(VARIABLES)} to run")
def test_refresh_once_real_github():
    configuration = GithubUIConfigurationPolicy()
    configuration.github_owner = os.environ["GITHUB_UI_IT_OWNER"]
    configuration.github_pat = os.environ["GITHUB_UI_IT_PAT"]
    configuration.control_token = "integration-horey-0000"
    configuration.github_timeout_seconds = 20
    monitor = GithubUIMonitor(configuration)
    monitor.set_since(datetime.now(timezone.utc) - timedelta(days=30))
    item = MonitoredItem(repo=os.environ["GITHUB_UI_IT_REPO"], workflow_file=os.environ["GITHUB_UI_IT_WORKFLOW_FILE"],
                         description="integration_horey")
    monitor.add_items([item])
    assert monitor.refresh_once()
    snapshot = monitor.get_snapshot()
    state = snapshot.items[0].state
    assert state.last_error is None
    assert state.status in STATUSES
    assert snapshot.rate_limit is not None and snapshot.rate_limit["limit"] > 0
