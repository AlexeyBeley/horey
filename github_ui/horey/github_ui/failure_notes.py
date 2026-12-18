"""
Note column text. Pure functions, no I/O.
"""

import re
from datetime import datetime

from horey.github_ui.monitored_item import format_utc

ANSI_PATTERN = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
ERROR_PREFIX_PATTERN = re.compile(r"^\s*##\[error\]\s*")
MAX_NOTE_LENGTH = 300
MAX_PREVIOUS_SHOWN = 3
FAILURE_DETAILS_UNAVAILABLE = "Failure details unavailable"


def clean_line(line: str) -> str:
    """
    Strip ANSI codes and the ##[error] prefix.

    :param line:
    :return:
    """

    return ERROR_PREFIX_PATTERN.sub("", ANSI_PATTERN.sub("", line or "")).strip()


def truncate(text: str, max_length: int = MAX_NOTE_LENGTH) -> str:
    """
    Truncate to max_length characters, ending with "...".

    :param text:
    :param max_length:
    :return:
    """

    if len(text) <= max_length:
        return text
    return text[:max_length - 3] + "..."


def build_failure_note(analysis: list[dict]) -> str:
    """
    Note from GithubAPI.analyze_workflow_run_failures output.

    :param analysis: [{"job_name", "failed_steps": [{"name"}], "errors": [{"line"}]}]
    :return:
    """

    if not analysis:
        return FAILURE_DETAILS_UNAVAILABLE
    job = analysis[0]
    job_name = ANSI_PATTERN.sub("", str(job.get("job_name") or "job"))
    errors = [clean_line(error.get("line", "")) for error in job.get("errors") or []]
    errors = [error for error in errors if error]
    if errors:
        text = f"{job_name}: {errors[0]}"
    else:
        steps = job.get("failed_steps") or []
        step_name = ANSI_PATTERN.sub("", str(steps[0].get("name"))) if steps else "unknown"
        text = f"{job_name}: failed at step '{step_name}'"
    if len(analysis) > 1:
        text += f" (+{len(analysis) - 1} more jobs)"
    return truncate(text)


def attempt_prefix(attempts: int, since: datetime, previous_runs) -> str:
    """
    "Attempt K since <since>; previous: #n1 cancelled, #n2 failed. " when attempts > 1, else "".

    :param attempts:
    :param since:
    :param previous_runs: [(run_number, status)] newest first.
    :return:
    """

    if attempts <= 1:
        return ""
    previous = ", ".join(f"#{number} {status}" for number, status in list(previous_runs)[:MAX_PREVIOUS_SHOWN])
    return f"Attempt {attempts} since {format_utc(since)}; previous: {previous}. "


def stale_suffix(age_seconds: int | None) -> str:
    """
    " [stale: last update <N>s ago]" ("never updated" when nothing was fetched yet).

    :param age_seconds:
    :return:
    """

    if age_seconds is None:
        return " [stale: never updated]"
    return f" [stale: last update {age_seconds}s ago]"


def compose_note(attempts: int, since: datetime, previous_runs, failure_note: str | None) -> str | None:
    """
    Attempt prefix + failure note. The stale suffix is time relative and added at render time.

    :param attempts:
    :param since:
    :param previous_runs:
    :param failure_note:
    :return: None when empty.
    """

    text = (attempt_prefix(attempts, since, previous_runs) + (failure_note or "")).strip()
    return text or None
