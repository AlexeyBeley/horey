"""
GithubUIMonitor tests (fake GitHub client, fake clock, no sleeps).
"""

# pylint: disable=missing-function-docstring, protected-access

import threading
from datetime import timedelta
from unittest import mock

import pytest
import requests

from horey.github_ui.monitor import MAX_NOTE_ATTEMPTS, TooManyItemsError
from horey.github_ui.monitored_item import MonitoredItem

from .conftest import PAT, START, make_run


def item(description="component_horey", **changes):
    values = {"repo": "repo-horey", "workflow_file": "build.yml", "description": description}
    values.update(changes)
    return MonitoredItem(**values)


def state_of(monitor, item_id):
    return {row.item.item_id: row.state for row in monitor.get_snapshot().items}[item_id]


def http_error(status_code, headers=None, text=""):
    response = requests.Response()
    response.status_code = status_code
    response.headers.update(headers or {})
    response._content = text.encode()
    return requests.HTTPError(f"{status_code} error", response=response)


@pytest.mark.unit
def test_registry_operations(monitor, clock):
    first, second = item("a_horey"), item("b_horey", branch="main")
    assert monitor.add_items([first, second]) == [(first.item_id, True), (second.item_id, True)]
    assert monitor.add_items([item("renamed_horey")]) == [(first.item_id, False)]
    updated = monitor.update_item(first.item_id, description="new_horey", since=START)
    assert updated.description == "new_horey" and updated.since == START
    assert monitor.update_item(first.item_id, since=None).since is None
    with pytest.raises(KeyError):
        monitor.update_item("missing", description="x")
    assert monitor.remove_item(second.item_id) is True
    assert monitor.remove_item(second.item_id) is False
    monitor.set_since(clock() - timedelta(days=1))
    assert monitor.get_since() == clock() - timedelta(days=1)
    assert monitor.clear_items() == 1
    assert monitor.get_items() == []


@pytest.mark.unit
def test_default_since_is_start_minus_one_hour(monitor, clock):
    assert monitor.get_since() == clock() - timedelta(hours=1)


@pytest.mark.unit
def test_max_items(monitor, configuration):
    configuration.max_items = 2
    monitor.add_items([item("a", branch="a"), item("b", branch="b")])
    with pytest.raises(TooManyItemsError):
        monitor.add_items([item("c", branch="c")])
    assert len(monitor.get_items()) == 2


@pytest.mark.unit
def test_items_sharing_query_one_call(monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [
        make_run(1, display_title="component_a"), make_run(2, display_title="component_b")]
    a_item, b_item = item("a", title_contains="component_a"), item("b", title_contains="component_b")
    monitor.add_items([a_item, b_item])
    monitor.refresh_once()
    assert len(github_client.calls) == 1
    call = github_client.calls[0]
    assert call["path"] == "/repos/org-horey/repo-horey/actions/workflows/build.yml/runs"
    assert call["params"] == {"per_page": 100, "created": ">=2026-01-01T11:00:00Z"}
    assert call["timeout"] == 5
    assert state_of(monitor, a_item.item_id).run_id == 1
    assert state_of(monitor, b_item.item_id).run_id == 2


@pytest.mark.unit
def test_branch_event_params(monitor, github_client):
    monitor.add_items([item(branch="main", event="workflow_dispatch")])
    monitor.refresh_once()
    assert github_client.calls[0]["params"]["branch"] == "main"
    assert github_client.calls[0]["params"]["event"] == "workflow_dispatch"


@pytest.mark.unit
def test_304_reuses_cache_and_sends_etag(monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(1)]
    test_item = item()
    monitor.add_items([test_item])
    monitor.refresh_once()
    first_etag = github_client.calls[0]["etag"]
    monitor.refresh_once()
    assert first_etag is None
    assert github_client.calls[1]["etag"] is not None
    assert state_of(monitor, test_item.item_id).run_id == 1
    assert state_of(monitor, test_item.item_id).status == "succeeded"


@pytest.mark.unit
def test_pagination(monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(index) for index in range(1, 151)]
    test_item = item()
    monitor.add_items([test_item])
    monitor.refresh_once()
    assert [call["params"].get("page", 1) for call in github_client.calls] == [1, 2]
    assert state_of(monitor, test_item.item_id).attempts == 150


@pytest.mark.unit
def test_pagination_max_5_pages(monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(index) for index in range(1, 701)]
    monitor.add_items([item()])
    monitor.refresh_once()
    assert len(github_client.calls) == 5


@pytest.mark.unit
def test_failing_query_isolated_and_stale(monitor, github_client, clock):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(1)]
    github_client.runs[("repo-horey-2", "build.yml")] = [make_run(2)]
    good, bad = item("good"), item("bad", repo="repo-horey-2")
    monitor.add_items([good, bad])
    monitor.refresh_once()
    assert state_of(monitor, bad.item_id).run_id == 2

    github_client.errors[("repo-horey-2", "build.yml")] = TimeoutError(f"timed out {PAT}")
    github_client.runs[("repo-horey", "build.yml")] = [make_run(1), make_run(3)]
    clock.advance(10)
    monitor.refresh_once()
    assert state_of(monitor, good.item_id).run_id == 3
    bad_state = state_of(monitor, bad.item_id)
    assert bad_state.run_id == 2
    assert bad_state.last_error and PAT not in bad_state.last_error
    assert not bad_state.stale

    clock.advance(21)
    monitor.refresh_once()
    assert state_of(monitor, bad.item_id).stale
    assert not state_of(monitor, good.item_id).stale


@pytest.mark.unit
def test_never_fetched_becomes_stale(monitor, github_client, clock):
    github_client.errors[("repo-horey", "build.yml")] = RuntimeError("boom")
    test_item = item()
    monitor.add_items([test_item])
    monitor.refresh_once()
    assert not state_of(monitor, test_item.item_id).stale
    clock.advance(21)
    assert state_of(monitor, test_item.item_id).stale


@pytest.mark.unit
def test_failure_note_fetched_once_and_cached(monitor, github_client, clock):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(1, conclusion="failure")]
    test_item = item()
    monitor.add_items([test_item])
    monitor.refresh_once()
    clock.advance(10)
    monitor.refresh_once()
    assert github_client.note_calls == [("repo-horey", 1, 1, 0)]
    assert state_of(monitor, test_item.item_id).note == "build: Process completed with exit code 1."


@pytest.mark.unit
def test_at_most_4_note_fetches_per_cycle(monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [
        make_run(index, conclusion="failure", display_title=f"c{index}") for index in range(1, 7)]
    monitor.add_items([item(f"c{index}", title_contains=f"c{index}") for index in range(1, 7)])
    monitor.refresh_once()
    assert len(github_client.note_calls) == 4
    monitor.refresh_once()
    assert len(github_client.note_calls) == 6


@pytest.mark.unit
def test_failing_note_retried_bounded(monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(1, conclusion="failure")]
    github_client.note_errors[1] = RuntimeError("logs unavailable")
    test_item = item()
    monitor.add_items([test_item])
    for _ in range(MAX_NOTE_ATTEMPTS + 3):
        monitor.refresh_once()
    assert len(github_client.note_calls) == MAX_NOTE_ATTEMPTS == 4
    assert state_of(monitor, test_item.item_id).note == "Failure details unavailable"


@pytest.mark.unit
def test_rate_limit_backoff_and_recovery(monitor, github_client):
    monitor.add_items([item()])
    github_client.headers = {"X-RateLimit-Remaining": "400", "X-RateLimit-Limit": "5000"}
    monitor.refresh_once()
    assert monitor.effective_interval_seconds() == 20
    for _ in range(5):
        monitor.refresh_once()
    assert monitor.effective_interval_seconds() == 120
    snapshot = monitor.get_snapshot()
    assert snapshot.backoff and snapshot.rate_limit["remaining"] == 400

    github_client.headers = {"X-RateLimit-Remaining": "700", "X-RateLimit-Limit": "5000"}
    monitor.refresh_once()
    assert monitor.effective_interval_seconds() == 120  # between 10% and 20%: unchanged
    github_client.headers = {"X-RateLimit-Remaining": "1100", "X-RateLimit-Limit": "5000"}
    monitor.refresh_once()
    assert monitor.effective_interval_seconds() == 10
    assert not monitor.get_snapshot().backoff


@pytest.mark.unit
@pytest.mark.parametrize("error", [http_error(429, {"Retry-After": "30"}),
                                   http_error(403, {}, "You have exceeded a secondary rate limit")])
def test_retry_after_skips_query(monitor, github_client, clock, error):
    github_client.errors[("repo-horey", "build.yml")] = error
    test_item = item()
    monitor.add_items([test_item])
    monitor.refresh_once()
    assert len(github_client.calls) == 1
    assert "HTTP" in state_of(monitor, test_item.item_id).last_error
    clock.advance(29)
    monitor.refresh_once()
    assert len(github_client.calls) == 1
    assert "Rate limited" in state_of(monitor, test_item.item_id).last_error
    del github_client.errors[("repo-horey", "build.yml")]
    clock.advance(31 if error.response.status_code == 403 else 1)
    monitor.refresh_once()
    assert len(github_client.calls) == 2
    assert state_of(monitor, test_item.item_id).last_error is None


@pytest.mark.unit
def test_no_items_no_calls(monitor, github_client):
    monitor.refresh_once()
    assert not github_client.calls


@pytest.mark.unit
def test_mutations_trigger_refresh_now_for_affected_items(monitor):
    first, second = item("a", branch="a"), item("b", branch="b", since=START)
    with mock.patch.object(monitor, "refresh_now") as refresh_now:
        monitor.add_items([first, second])
        refresh_now.assert_called_once_with([first.item_id, second.item_id])
        refresh_now.reset_mock()
        monitor.add_items([first])
        refresh_now.assert_not_called()
        monitor.update_item(first.item_id, since=START)
        refresh_now.assert_called_once_with([first.item_id])
        refresh_now.reset_mock()
        monitor.update_item(first.item_id, description="only_description")
        refresh_now.assert_not_called()
        monitor.update_item(first.item_id, since=None)
        refresh_now.reset_mock()
        monitor.set_since(START)
        refresh_now.assert_called_once_with([first.item_id])


@pytest.mark.unit
def test_refresh_only_selected_items(monitor, github_client):
    first, second = item("a"), item("b", repo="repo-horey-2")
    monitor.add_items([first, second])
    monitor.refresh_once(item_ids=[second.item_id])
    assert [call["path"].split("/")[3] for call in github_client.calls] == ["repo-horey-2"]


@pytest.mark.unit
def test_overlapping_cycle_skipped(monitor, github_client):
    monitor.add_items([item()])
    github_client.block_event = threading.Event()
    results = []
    worker = threading.Thread(target=lambda: results.append(monitor.refresh_once()))
    worker.start()
    assert github_client.entered_event.wait(5)
    assert monitor.refresh_once() is False
    github_client.block_event.set()
    worker.join(5)
    assert results == [True]


@pytest.mark.unit
def test_concurrent_mutations_during_refresh(monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(1)]
    base = [item(f"base{index}", branch=f"b{index}") for index in range(5)]
    monitor.add_items(base)
    github_client.block_event = threading.Event()
    errors = []
    worker = threading.Thread(target=lambda: monitor.refresh_once())  # pylint: disable=unnecessary-lambda
    worker.start()
    assert github_client.entered_event.wait(5)

    def mutate(offset):
        try:
            for index in range(20):
                new_item = item(f"t{offset}_{index}", branch=f"t{offset}_{index}")
                monitor.add_items([new_item])
                monitor.get_snapshot()
                monitor.remove_item(new_item.item_id)
            monitor.remove_item(base[offset].item_id)
        except Exception as error:  # pylint: disable=broad-exception-caught
            errors.append(error)

    threads = [threading.Thread(target=mutate, args=(offset,)) for offset in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    github_client.block_event.set()
    worker.join(5)
    assert not errors
    snapshot = monitor.get_snapshot()
    ids = [row.item.item_id for row in snapshot.items]
    assert ids == [entry.item_id for entry in base[3:]]
    assert {row.item.item_id for row in snapshot.items} == {entry.item_id for entry in monitor.get_items()}


@pytest.mark.unit
def test_attempt_note(monitor, github_client, clock):
    github_client.runs[("repo-horey", "build.yml")] = [
        make_run(1, conclusion="cancelled"), make_run(2, created_at=clock() + timedelta(minutes=1))]
    test_item = item(since=START)
    monitor.add_items([test_item])
    monitor.refresh_once()
    state = state_of(monitor, test_item.item_id)
    assert state.attempts == 2
    assert state.note == "Attempt 2 since 2026-01-01T12:00:00Z; previous: #1 cancelled."


@pytest.mark.unit
def test_background_thread_lifecycle(monitor):
    monitor.start()
    monitor.refresh_now()
    monitor.stop()
    assert monitor._thread is None
