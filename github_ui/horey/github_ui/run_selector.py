"""
Select the workflow run of a monitored item. Pure functions, no I/O.
"""

from datetime import datetime, timezone

from horey.github_api.actions.workflow_run import WorkflowRun
from horey.github_ui.monitored_item import MonitoredItem

RUN_FIELDS = ("id", "name", "run_number", "run_attempt", "status", "conclusion", "created_at", "updated_at",
              "head_branch", "event", "display_title", "html_url", "path")


def workflow_run_from_dict(dict_src: dict) -> WorkflowRun:
    """
    WorkflowRun from a GitHub API run dict. Only the fields used here are copied, so a new field in the
    GitHub response never breaks parsing (WorkflowRun.init_from_api raises on unknown fields).

    :param dict_src:
    :return:
    """

    run = WorkflowRun()
    for name in RUN_FIELDS:
        if name in dict_src:
            setattr(run, name, dict_src[name])
    run.dict_src = dict_src
    return run


def parse_github_time(value) -> datetime | None:
    """
    "2026-01-01T00:00:00Z" -> tz-aware UTC datetime.

    :param value:
    :return:
    """

    if value is None:
        return None
    if isinstance(value, datetime):
        ret = value
    else:
        try:
            ret = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if ret.tzinfo is None:
        ret = ret.replace(tzinfo=timezone.utc)
    return ret.astimezone(timezone.utc)


def run_matches(item: MonitoredItem, run: WorkflowRun, since: datetime) -> bool:
    """
    Candidate check: created_at >= since, branch/event/title_contains filters.

    :param item:
    :param run:
    :param since: effective since.
    :return:
    """

    created_at = parse_github_time(run.created_at)
    if created_at is None or created_at < since:
        return False
    if item.branch is not None and run.head_branch != item.branch:
        return False
    if item.event is not None and run.event != item.event:
        return False
    if item.title_contains is not None:
        if not isinstance(run.display_title, str) or item.title_contains not in run.display_title:
            return False
    return True


def _sort_key(run: WorkflowRun):
    return (parse_github_time(run.created_at), run.run_number or 0, run.id or 0)


def select_runs(item: MonitoredItem, runs: list[WorkflowRun],
                global_since: datetime) -> tuple[WorkflowRun | None, list[WorkflowRun]]:
    """
    Selected = the newest candidate (created_at, then run_number, then id). Others = the rest, newest first.

    :param item:
    :param runs:
    :param global_since:
    :return: (selected, others)
    """

    since = item.effective_since(global_since)
    candidates = sorted((run for run in runs if run_matches(item, run, since)), key=_sort_key, reverse=True)
    if not candidates:
        return None, []
    return candidates[0], candidates[1:]
