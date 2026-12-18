"""
MonitoredItem tests.
"""

# pylint: disable=missing-function-docstring

from datetime import datetime, timezone

import pytest

from horey.github_ui.monitored_item import InvalidItemError, MonitoredItem, parse_since

VALID = {"repo": "repo-horey", "workflow_file": "build.yml", "description": "component_horey",
         "branch": "main", "event": "workflow_dispatch", "title_contains": "component_horey"}


def make(**changes):
    return MonitoredItem.from_dict({**VALID, **changes})


@pytest.mark.unit
def test_valid_item():
    item = make(since="2026-01-01T00:00:00Z")
    assert item.repo == "repo-horey"
    assert item.since == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert len(item.item_id) == 12
    assert item.to_dict()["since"] == "2026-01-01T00:00:00Z"


@pytest.mark.unit
@pytest.mark.parametrize("changes", [
    {"repo": "repo horey"}, {"repo": ""}, {"repo": "r" * 101}, {"repo": "org-horey/repo-horey"},
    {"workflow_file": "build.txt"}, {"workflow_file": "../build.yml"}, {"workflow_file": "x" * 101 + ".yml"},
    {"event": "Workflow-Dispatch"}, {"event": "e" * 51},
    {"branch": "feature horey"}, {"branch": "b" * 256},
    {"title_contains": "t" * 201},
    {"description": ""}, {"description": "d" * 201}, {"description": 5},
    {"since": "not-a-date"},
])
def test_rejections(changes):
    with pytest.raises(InvalidItemError):
        make(**changes)


@pytest.mark.unit
def test_missing_required_and_unknown_fields():
    with pytest.raises(InvalidItemError):
        MonitoredItem.from_dict({"repo": "repo-horey", "workflow_file": "build.yml"})
    with pytest.raises(InvalidItemError):
        make(color="red")


@pytest.mark.unit
def test_description_limits():
    assert make(description="d").description == "d"
    assert make(description="d" * 200).description == "d" * 200


@pytest.mark.unit
def test_naive_since_is_utc():
    assert parse_since("2026-01-01T10:00:00") == datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
    assert parse_since("2026-01-01T12:00:00+02:00") == datetime(2026, 1, 1, 10, tzinfo=timezone.utc)


@pytest.mark.unit
def test_item_id_stable_and_key_based():
    base = make()
    assert base.item_id == make().item_id
    assert base.item_id == make(description="other_horey", since="2026-01-01T00:00:00Z").item_id
    for changes in ({"repo": "repo-horey-2"}, {"workflow_file": "deploy.yml"}, {"branch": "develop"},
                    {"event": "push"}, {"title_contains": "other_horey"}, {"branch": None}):
        assert make(**changes).item_id != base.item_id


@pytest.mark.unit
def test_with_changes():
    item = make()
    updated = item.with_changes(description="new_horey", since="2026-01-02T00:00:00Z")
    assert updated.item_id == item.item_id
    assert updated.description == "new_horey"
    assert updated.with_changes(since=None).since is None
    assert updated.with_changes().since == updated.since
