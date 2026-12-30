"""
renderer tests (snapshots built directly, no monitor).
"""

# pylint: disable=missing-function-docstring

from dataclasses import replace
from datetime import timedelta

import pytest

from horey.github_ui import renderer
from horey.github_ui.item_state import ItemState
from horey.github_ui.monitor import Snapshot, SnapshotItem
from horey.github_ui.monitored_item import MonitoredItem

from .conftest import START


def row(description, status, repo="repo-horey", **state):
    item = MonitoredItem(repo=repo, workflow_file="build.yml", description=description, title_contains=description)
    defaults = {"run_number": 7, "run_attempt": 1, "run_id": 70,
                "run_html_url": "https://github.com/org-horey/repo-horey/actions/runs/70"}
    defaults.update(state)
    return SnapshotItem(item=item, state=ItemState(status=status, **defaults), added_at=START)


def snapshot(*rows, **changes):
    values = {"generated_at": START, "since": START - timedelta(hours=1), "items": tuple(rows),
              "rate_limit": {"remaining": 4900, "limit": 5000, "reset_at": None}, "refresh_interval_seconds": 10,
              "effective_interval_seconds": 10, "backoff": False, "last_refresh_started_at": START,
              "last_refresh_finished_at": START, "refresh_duration_ms": 12}
    values.update(changes)
    return Snapshot(**values)


@pytest.mark.unit
def test_sort_order():
    statuses = ["succeeded", "skipped", "unknown", "cancelled", "not_started", "queued", "running",
                "action_required", "failed"]
    rows = [row(f"d_{status}", status) for status in statuses] + [row("B_failed", "failed"), row("a_failed", "failed")]
    ordered = [entry["description"] for entry in renderer.build_state(snapshot(*rows))["items"]]
    assert ordered[:3] == ["a_failed", "B_failed", "d_failed"]
    assert ordered[3:] == ["d_action_required", "d_running", "d_queued", "d_not_started", "d_cancelled",
                           "d_unknown", "d_skipped", "d_succeeded"]


@pytest.mark.unit
@pytest.mark.parametrize("statuses, expected", [
    ([], "Nothing monitored"),
    (["succeeded", "running"], "Running"),
    (["succeeded", "not_started", "failed"], "Running"),
    (["succeeded", "queued"], "Running"),
    (["succeeded", "failed"], "Finished with failures"),
    (["succeeded", "cancelled"], "Finished with failures"),
    (["succeeded", "action_required"], "Finished with failures"),
    (["succeeded", "skipped"], "Finished"),
])
def test_overall(statuses, expected):
    assert renderer.overall(snapshot(*[row(f"d{index}", status) for index, status in enumerate(statuses)])) == \
        expected


@pytest.mark.unit
def test_counts():
    counts = renderer.counts(snapshot(row("a", "succeeded"), row("b", "succeeded"), row("c", "failed")))
    assert counts["succeeded"] == 2 and counts["failed"] == 1 and counts["running"] == 0 and counts["total"] == 3


@pytest.mark.unit
def test_html_escaping():
    html = renderer.render_fragment(snapshot(row("<script>alert(1)</script>", "failed",
                                                 note='" onmouseover="alert(1)'),
                                             row('x" onmouseover=', "succeeded")))
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert '" onmouseover=' not in html
    assert "&quot; onmouseover=" in html


@pytest.mark.unit
@pytest.mark.parametrize("url", ["http://github.com/org-horey/repo-horey/actions/runs/1",
                                 "https://horey.com/org-horey/actions/runs/1", "javascript:alert(1)", None])
def test_untrusted_run_url_not_linked(url):
    html = renderer.render_fragment(snapshot(row("a", "succeeded", run_html_url=url)))
    assert "<a " not in html
    assert "run #7" in html


@pytest.mark.unit
def test_github_run_url_linked():
    html = renderer.render_fragment(snapshot(row("a", "succeeded")))
    assert ('<a href="https://github.com/org-horey/repo-horey/actions/runs/70" target="_blank" '
            'rel="noopener noreferrer">run #7</a>') in html


@pytest.mark.unit
def test_cancelled_tile_only_when_present():
    assert "t-cancelled" not in renderer.render_fragment(snapshot(row("a", "succeeded")))
    assert "t-cancelled" in renderer.render_fragment(snapshot(row("a", "cancelled")))


@pytest.mark.unit
def test_stale_suffix_and_error_rendered():
    html = renderer.render_fragment(snapshot(row("a", "running", stale=True, stale_age_seconds=45,
                                                 last_error="HTTP 500")))
    assert "[stale: last update 45s ago]" in html
    assert "Last error: HTTP 500" in html


@pytest.mark.unit
def test_backoff_notice():
    assert "rate limit is low" in renderer.render_fragment(snapshot(backoff=True, effective_interval_seconds=40))
    assert "rate limit is low" not in renderer.render_fragment(snapshot())


@pytest.mark.unit
def test_content_hash():
    base = snapshot(row("a", "running", note="n"))
    assert renderer.content_hash(base) == renderer.content_hash(snapshot(row("a", "running", note="n")))
    assert renderer.content_hash(base) == renderer.content_hash(replace(base, generated_at=START + timedelta(hours=1)))
    assert renderer.content_hash(base) == renderer.content_hash(
        snapshot(row("a", "running", note="n", stale_age_seconds=99)))
    assert renderer.content_hash(base) != renderer.content_hash(snapshot(row("a", "succeeded", note="n")))
    assert renderer.content_hash(base) != renderer.content_hash(snapshot(row("a", "running", note="m")))
    assert renderer.content_hash(base) != renderer.content_hash(snapshot(row("b", "running", note="n")))


@pytest.mark.unit
def test_fragment_deterministic():
    assert renderer.render_fragment(snapshot(row("a", "running"), row("b", "failed"))) == \
        renderer.render_fragment(snapshot(row("a", "running"), row("b", "failed")))


@pytest.mark.unit
def test_summary_only_problems():
    summary = renderer.build_summary(snapshot(row("a", "succeeded"), row("b", "skipped"), row("c", "failed"),
                                              row("d", "running", stale=True)))
    assert [problem["description"] for problem in summary["problems"]] == ["c", "d"]
    assert summary["stale_items"] == ["d"]
    assert summary["overall"] == "Running"
    assert set(summary) == {"generated_at", "overall", "counts", "backoff", "problems", "stale_items",
                            "content_hash"}


@pytest.mark.unit
def test_build_state_shape():
    state = renderer.build_state(snapshot(row("a", "succeeded")))
    assert set(state) == {"generated_at", "since", "overall", "counts", "items", "rate_limit", "refresh",
                          "content_hash"}
    assert set(state["items"][0]) == {"item_id", "description", "repo", "workflow_file", "branch", "event",
                                      "title_contains", "since", "status", "run_number", "run_attempt", "run_url",
                                      "attempts", "note", "stale", "last_error"}
    assert state["refresh"]["duration_ms"] == 12
