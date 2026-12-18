"""
Item state and the GitHub status mapping. Pure functions, no I/O.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from horey.github_api.actions.workflow_run import WorkflowRun
from horey.h_logger import get_logger

logger = get_logger()

NOT_STARTED = "not_started"
QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"
SKIPPED = "skipped"
ACTION_REQUIRED = "action_required"
UNKNOWN = "unknown"

STATUSES = (NOT_STARTED, QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED, SKIPPED, ACTION_REQUIRED, UNKNOWN)

QUEUED_STATUSES = ("queued", "waiting", "requested", "pending")
FAILED_CONCLUSIONS = ("failure", "timed_out", "startup_failure")
SKIPPED_CONCLUSIONS = ("skipped", "neutral")
MAX_PREVIOUS_RUNS = 5

_logged_unknown_values = set()


def map_status(status: str | None, conclusion: str | None) -> str:  # pylint: disable=too-many-return-statements
    """
    GitHub (status, conclusion) -> item status (see README, status mapping).

    :param status:
    :param conclusion:
    :return:
    """

    if status in QUEUED_STATUSES:
        return QUEUED
    if status == "in_progress":
        return RUNNING
    if status == "action_required":
        return ACTION_REQUIRED
    if status == "completed":
        if conclusion == "success":
            return SUCCEEDED
        if conclusion in FAILED_CONCLUSIONS:
            return FAILED
        if conclusion == "cancelled":
            return CANCELLED
        if conclusion in SKIPPED_CONCLUSIONS:
            return SKIPPED
        if conclusion == "action_required":
            return ACTION_REQUIRED
    key = (status, conclusion)
    if key not in _logged_unknown_values:
        _logged_unknown_values.add(key)
        logger.warning(f"Unknown workflow run status/conclusion: {status}/{conclusion}")
    return UNKNOWN


def run_status(run: WorkflowRun | None) -> str:
    """
    Item status of a selected run (None -> not_started).

    :param run:
    :return:
    """

    if run is None:
        return NOT_STARTED
    return map_status(run.status, run.conclusion)


@dataclass(frozen=True)
class ItemState:
    """
    State of one monitored item, replaced as a whole on each refresh.
    """

    # pylint: disable=too-many-instance-attributes
    status: str = NOT_STARTED
    run_id: int | None = None
    run_number: int | None = None
    run_attempt: int | None = None
    run_html_url: str | None = None
    run_created_at: str | None = None
    run_updated_at: str | None = None
    run_display_title: str | None = None
    attempts: int = 0
    previous_runs: tuple = field(default_factory=tuple)
    note: str | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None
    stale: bool = False
    stale_age_seconds: int | None = None


def build_item_state(selected: WorkflowRun | None, others: list[WorkflowRun], last_success_at: datetime,
                     note: str | None = None) -> ItemState:
    """
    ItemState of a successful fetch.

    :param selected:
    :param others: newest first.
    :param last_success_at:
    :param note:
    :return:
    """

    previous_runs = tuple((run.run_number, run_status(run)) for run in others[:MAX_PREVIOUS_RUNS])
    if selected is None:
        return ItemState(status=NOT_STARTED, attempts=0, previous_runs=previous_runs, note=note,
                         last_success_at=last_success_at)
    return ItemState(status=run_status(selected), run_id=selected.id, run_number=selected.run_number,
                     run_attempt=selected.run_attempt, run_html_url=selected.html_url,
                     run_created_at=selected.created_at, run_updated_at=selected.updated_at,
                     run_display_title=selected.display_title, attempts=1 + len(others),
                     previous_runs=previous_runs, note=note, last_success_at=last_success_at)


def compute_stale(last_success_at: datetime | None, added_at: datetime, now: datetime,
                  interval_seconds: float) -> tuple[bool, int | None]:
    """
    Stale: last success older than 3 x interval, or never fetched while the item exists for more than 2 x interval.

    :param last_success_at:
    :param added_at:
    :param now:
    :param interval_seconds:
    :return: (stale, seconds since the last success or None)
    """

    if last_success_at is None:
        return now - added_at > timedelta(seconds=2 * interval_seconds), None
    age = now - last_success_at
    return age > timedelta(seconds=3 * interval_seconds), int(age.total_seconds())
