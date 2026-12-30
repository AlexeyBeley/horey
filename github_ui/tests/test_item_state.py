"""
item_state tests: status mapping, attempts, previous runs, stale.
"""

# pylint: disable=missing-function-docstring

from datetime import timedelta

import pytest

from horey.github_ui.item_state import build_item_state, compute_stale, map_status, run_status
from horey.github_ui.run_selector import workflow_run_from_dict

from .conftest import START, make_run


@pytest.mark.unit
@pytest.mark.parametrize("status, conclusion, expected", [
    ("queued", None, "queued"), ("waiting", None, "queued"), ("requested", None, "queued"),
    ("pending", None, "queued"), ("in_progress", None, "running"),
    ("completed", "success", "succeeded"),
    ("completed", "failure", "failed"), ("completed", "timed_out", "failed"),
    ("completed", "startup_failure", "failed"),
    ("completed", "cancelled", "cancelled"),
    ("completed", "skipped", "skipped"), ("completed", "neutral", "skipped"),
    ("completed", "action_required", "action_required"), ("action_required", None, "action_required"),
    ("completed", "stale", "unknown"), ("brand_new_status", None, "unknown"), (None, None, "unknown"),
])
def test_status_mapping(status, conclusion, expected):
    assert map_status(status, conclusion) == expected


@pytest.mark.unit
def test_no_selected_run_not_started():
    assert run_status(None) == "not_started"
    state = build_item_state(None, [], START)
    assert state.status == "not_started"
    assert state.attempts == 0


@pytest.mark.unit
def test_attempts_and_previous_runs_max_5():
    selected = workflow_run_from_dict(make_run(100, conclusion="failure"))
    others = [workflow_run_from_dict(make_run(90 - index, conclusion="cancelled")) for index in range(7)]
    state = build_item_state(selected, others, START)
    assert state.status == "failed"
    assert state.attempts == 8
    assert len(state.previous_runs) == 5
    assert state.previous_runs[0] == (90, "cancelled")
    assert state.run_number == 100
    assert state.run_html_url.startswith("https://github.com/")


@pytest.mark.unit
def test_stale_rules():
    assert compute_stale(START, START, START + timedelta(seconds=30), 10) == (False, 30)
    assert compute_stale(START, START, START + timedelta(seconds=31), 10) == (True, 31)
    assert compute_stale(None, START, START + timedelta(seconds=20), 10) == (False, None)
    assert compute_stale(None, START, START + timedelta(seconds=21), 10) == (True, None)
