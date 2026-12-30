"""
run_selector tests.
"""

# pylint: disable=missing-function-docstring

from datetime import timedelta

import pytest

from horey.github_ui.monitored_item import MonitoredItem
from horey.github_ui.run_selector import select_runs, workflow_run_from_dict

from .conftest import START, make_run


def runs(*dicts):
    return [workflow_run_from_dict(run) for run in dicts]


def item(**changes):
    values = {"repo": "repo-horey", "workflow_file": "build.yml", "description": "component_horey"}
    values.update(changes)
    return MonitoredItem(**values)


@pytest.mark.unit
def test_runs_before_since_ignored_boundary_included():
    selected, others = select_runs(item(), runs(make_run(1, created_at=START - timedelta(seconds=1)),
                                                make_run(2, created_at=START)), START)
    assert selected.id == 2
    assert not others


@pytest.mark.unit
def test_no_candidates():
    assert select_runs(item(), runs(make_run(1, created_at=START - timedelta(hours=1))), START) == (None, [])


@pytest.mark.unit
def test_branch_event_title_filters():
    all_runs = runs(make_run(1, head_branch="develop"), make_run(2, event="push"),
                    make_run(3, display_title="other_horey"), make_run(4))
    selected, _ = select_runs(item(branch="main", event="workflow_dispatch", title_contains="component"),
                              all_runs, START)
    assert selected.id == 4
    selected, others = select_runs(item(branch="develop"), all_runs, START)
    assert selected.id == 1 and not others


@pytest.mark.unit
def test_title_filter_missing_display_title():
    assert select_runs(item(title_contains="component"), runs(make_run(1, display_title=None)), START) == (None, [])
    selected, _ = select_runs(item(), runs(make_run(1, display_title=None)), START)
    assert selected.id == 1


@pytest.mark.unit
def test_title_filter_case_sensitive():
    assert select_runs(item(title_contains="COMPONENT"), runs(make_run(1)), START) == (None, [])


@pytest.mark.unit
def test_newest_selected_ties_and_order():
    all_runs = runs(make_run(10, run_number=1, created_at=START + timedelta(minutes=1)),
                    make_run(11, run_number=3, created_at=START + timedelta(minutes=5)),
                    make_run(12, run_number=4, created_at=START + timedelta(minutes=5)),
                    make_run(13, run_number=2, created_at=START + timedelta(minutes=3)))
    selected, others = select_runs(item(), all_runs, START)
    assert selected.id == 12
    assert [run.id for run in others] == [11, 13, 10]


@pytest.mark.unit
def test_tie_broken_by_id():
    selected, _ = select_runs(item(), runs(make_run(20, run_number=5), make_run(21, run_number=5)), START)
    assert selected.id == 21


@pytest.mark.unit
def test_per_item_since_overrides_global():
    all_runs = runs(make_run(1, created_at=START - timedelta(hours=2)))
    assert select_runs(item(), all_runs, START)[0] is None
    selected, _ = select_runs(item(since=START - timedelta(hours=3)), all_runs, START)
    assert selected.id == 1
    assert select_runs(item(since=START + timedelta(hours=1)), runs(make_run(2)), START - timedelta(days=1))[0] is None


@pytest.mark.unit
def test_unknown_fields_ignored():
    run = workflow_run_from_dict({**make_run(1), "field_added_by_github": 1})
    assert run.id == 1
