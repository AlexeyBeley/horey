"""
Snapshot -> JSON, summary, HTML fragment and content hash. Pure functions, no I/O.
"""

import hashlib
import json
from html import escape

from horey.github_ui import item_state as states
from horey.github_ui.failure_notes import stale_suffix
from horey.github_ui.monitor import Snapshot, SnapshotItem
from horey.github_ui.monitored_item import format_utc

SORT_ORDER = (states.FAILED, states.ACTION_REQUIRED, states.RUNNING, states.QUEUED, states.NOT_STARTED,
              states.CANCELLED, states.UNKNOWN, states.SKIPPED, states.SUCCEEDED)

STATUS_LABELS = {
    states.NOT_STARTED: "Not started",
    states.QUEUED: "Queued",
    states.RUNNING: "Running",
    states.SUCCEEDED: "Succeeded",
    states.FAILED: "Failed",
    states.CANCELLED: "Cancelled",
    states.SKIPPED: "Skipped",
    states.ACTION_REQUIRED: "Action required",
    states.UNKNOWN: "Unknown",
}

# Tiles always shown, then the others only when their count is > 0.
ALWAYS_SHOWN_TILES = (states.SUCCEEDED, states.RUNNING, states.QUEUED, states.NOT_STARTED, states.FAILED)
OPTIONAL_TILES = (states.CANCELLED, states.ACTION_REQUIRED, states.SKIPPED, states.UNKNOWN)

NOTHING_MONITORED = "Nothing monitored"
RUNNING = "Running"
FINISHED_WITH_FAILURES = "Finished with failures"
FINISHED = "Finished"

GITHUB_URL_PREFIX = "https://github.com/"


def _e(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def sorted_items(snapshot: Snapshot) -> list[SnapshotItem]:
    """
    Rows in the display order: status group, description (case-insensitive), item_id.

    :param snapshot:
    :return:
    """

    return sorted(snapshot.items, key=lambda row: (SORT_ORDER.index(row.state.status), row.item.description.lower(),
                                                   row.item.item_id))


def counts(snapshot: Snapshot) -> dict:
    """
    Number of items per status, plus total.

    :param snapshot:
    :return:
    """

    ret = {status: 0 for status in states.STATUSES}
    for row in snapshot.items:
        ret[row.state.status] += 1
    ret["total"] = len(snapshot.items)
    return ret


def overall(snapshot: Snapshot) -> str:
    """
    Overall state.

    :param snapshot:
    :return:
    """

    if not snapshot.items:
        return NOTHING_MONITORED
    statuses = {row.state.status for row in snapshot.items}
    if statuses & {states.QUEUED, states.RUNNING, states.NOT_STARTED}:
        return RUNNING
    if statuses & {states.FAILED, states.ACTION_REQUIRED, states.CANCELLED}:
        return FINISHED_WITH_FAILURES
    return FINISHED


def _hash_payload(snapshot: Snapshot) -> dict:
    return {
        "since": format_utc(snapshot.since),
        "overall": overall(snapshot),
        "counts": counts(snapshot),
        "backoff": snapshot.backoff,
        "effective_interval_seconds": snapshot.effective_interval_seconds,
        "items": [{"item_id": row.item.item_id, "description": row.item.description, "repo": row.item.repo,
                   "status": row.state.status, "run_number": row.state.run_number,
                   "run_attempt": row.state.run_attempt, "run_url": row.state.run_html_url,
                   "note": row.state.note, "stale": row.state.stale, "last_error": row.state.last_error}
                  for row in sorted_items(snapshot)],
    }


def content_hash(snapshot: Snapshot) -> str:
    """
    sha256 of everything displayed, except generated_at and the time relative text.

    :param snapshot:
    :return:
    """

    canonical = json.dumps(_hash_payload(snapshot), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _refresh(snapshot: Snapshot) -> dict:
    return {"interval_seconds": snapshot.effective_interval_seconds,
            "configured_interval_seconds": snapshot.refresh_interval_seconds,
            "last_finished_at": format_utc(snapshot.last_refresh_finished_at),
            "duration_ms": snapshot.refresh_duration_ms, "backoff": snapshot.backoff}


def build_state(snapshot: Snapshot) -> dict:
    """
    Full JSON for /api/state.

    :param snapshot:
    :return:
    """

    return {
        "generated_at": format_utc(snapshot.generated_at),
        "since": format_utc(snapshot.since),
        "overall": overall(snapshot),
        "counts": counts(snapshot),
        "items": [{"item_id": row.item.item_id, "description": row.item.description, "repo": row.item.repo,
                   "workflow_file": row.item.workflow_file, "branch": row.item.branch, "event": row.item.event,
                   "title_contains": row.item.title_contains, "since": format_utc(row.item.since),
                   "status": row.state.status, "run_number": row.state.run_number,
                   "run_attempt": row.state.run_attempt, "run_url": row.state.run_html_url,
                   "attempts": row.state.attempts, "note": row.state.note, "stale": row.state.stale,
                   "last_error": row.state.last_error}
                  for row in sorted_items(snapshot)],
        "rate_limit": snapshot.rate_limit,
        "refresh": _refresh(snapshot),
        "content_hash": content_hash(snapshot),
    }


def build_summary(snapshot: Snapshot) -> dict:
    """
    Compact JSON for the AI session.

    :param snapshot:
    :return:
    """

    return {
        "generated_at": format_utc(snapshot.generated_at),
        "overall": overall(snapshot),
        "counts": counts(snapshot),
        "backoff": snapshot.backoff,
        "problems": [{"description": row.item.description, "repo": row.item.repo, "status": row.state.status,
                      "run_url": row.state.run_html_url, "note": row.state.note}
                     for row in sorted_items(snapshot)
                     if row.state.status not in (states.SUCCEEDED, states.SKIPPED)],
        "stale_items": [row.item.description for row in sorted_items(snapshot) if row.state.stale],
        "content_hash": content_hash(snapshot),
    }


def format_time(value) -> str:
    """
    "hh:mm:ss UTC".

    :param value:
    :return:
    """

    return value.strftime("%H:%M:%S UTC") if value is not None else ""


def _run_link(row: SnapshotItem) -> str:
    url = row.state.run_html_url
    if row.state.run_number is None:
        return ""
    label = f"run #{row.state.run_number}"
    if row.state.run_attempt and row.state.run_attempt > 1:
        label += f" (attempt {row.state.run_attempt})"
    if isinstance(url, str) and url.startswith(GITHUB_URL_PREFIX):
        return f'<a href="{_e(url)}" target="_blank" rel="noopener noreferrer">{_e(label)}</a>'
    return _e(label)


def _note_cell(row: SnapshotItem) -> str:
    note = row.state.note or ""
    if row.state.stale:
        note += stale_suffix(row.state.stale_age_seconds)
    html = _e(note.strip())
    if row.state.last_error:
        html += f'<div class="error">Last error: {_e(row.state.last_error)}</div>'
    return html


def render_fragment(snapshot: Snapshot) -> str:
    """
    HTML for the header, progress bar, tiles and table. Every value is escaped.

    :param snapshot:
    :return:
    """

    title = overall(snapshot)
    count = counts(snapshot)
    total = count["total"]
    overall_class = {NOTHING_MONITORED: "none", RUNNING: "running", FINISHED_WITH_FAILURES: "failed",
                     FINISHED: "succeeded"}[title]

    parts = [f'<h1 id="overall" class="overall overall-{overall_class}">{_e(title)}</h1>',
             '<p class="subtitle">Since ', _e(format_utc(snapshot.since)),
             ' &middot; last refreshed <span id="last-refreshed">', _e(format_time(snapshot.generated_at)),
             '</span>']
    if snapshot.backoff:
        parts.append(f' &middot; <span class="backoff">GitHub rate limit is low: refreshing every '
                     f'{_e(int(snapshot.effective_interval_seconds))} s</span>')
    parts.append('</p>')

    parts.append('<div class="progress" role="img" aria-label="progress">')
    if total:
        for status in reversed(SORT_ORDER):
            if count[status]:
                width = f"{100 * count[status] / total:.4f}"
                parts.append(f'<span class="seg s-{status}" style="width:{width}%" '
                             f'title="{_e(STATUS_LABELS[status])}: {count[status]}"></span>')
    parts.append('</div>')

    parts.append('<div class="tiles">')
    for status in ALWAYS_SHOWN_TILES + tuple(status for status in OPTIONAL_TILES if count[status]):
        parts.append(f'<div class="tile t-{status}"><div class="num">{count[status]}</div>'
                     f'<div class="lbl">{_e(STATUS_LABELS[status])}</div></div>')
    parts.append('</div>')

    parts.append('<div class="table-wrap"><table><thead><tr><th>Description</th><th>Repository</th>'
                 '<th>Status</th><th>GitHub</th><th>Note</th></tr></thead><tbody>')
    rows = sorted_items(snapshot)
    if not rows:
        parts.append('<tr><td colspan="5" class="empty">Nothing monitored</td></tr>')
    for row in rows:
        status = row.state.status
        parts.append(f'<tr class="r-{status}"><td>{_e(row.item.description)}</td><td>{_e(row.item.repo)}</td>'
                     f'<td><span class="pill p-{status}"><span class="dot"></span>'
                     f'{_e(STATUS_LABELS[status])}</span></td><td>{_run_link(row)}</td>'
                     f'<td class="note">{_note_cell(row)}</td></tr>')
    parts.append('</tbody></table></div>')
    return "".join(parts)
