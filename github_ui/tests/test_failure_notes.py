"""
failure_notes tests.
"""

# pylint: disable=missing-function-docstring

import pytest

from horey.github_ui.failure_notes import (attempt_prefix, build_failure_note, compose_note, stale_suffix,
                                           FAILURE_DETAILS_UNAVAILABLE)

from .conftest import START


@pytest.mark.unit
def test_first_error_line_stripped():
    analysis = [{"job_name": "build", "failed_steps": [{"name": "compile"}],
                 "errors": [{"line": "\x1b[31m##[error]Process completed with exit code 1.\x1b[0m"},
                            {"line": "##[error]second"}]}]
    assert build_failure_note(analysis) == "build: Process completed with exit code 1."


@pytest.mark.unit
def test_no_error_lines_uses_failed_step():
    analysis = [{"job_name": "deploy", "failed_steps": [{"name": "push image"}], "errors": []}]
    assert build_failure_note(analysis) == "deploy: failed at step 'push image'"


@pytest.mark.unit
def test_several_jobs():
    analysis = [{"job_name": "a", "failed_steps": [], "errors": [{"line": "##[error]boom"}]},
                {"job_name": "b", "failed_steps": [], "errors": []},
                {"job_name": "c", "failed_steps": [], "errors": []}]
    assert build_failure_note(analysis) == "a: boom (+2 more jobs)"


@pytest.mark.unit
def test_empty_analysis():
    assert build_failure_note([]) == FAILURE_DETAILS_UNAVAILABLE


@pytest.mark.unit
def test_truncation():
    note = build_failure_note([{"job_name": "a", "errors": [{"line": "##[error]" + "x" * 1000}]}])
    assert len(note) == 300
    assert note.endswith("...")


@pytest.mark.unit
def test_attempt_prefix():
    assert attempt_prefix(1, START, []) == ""
    prefix = attempt_prefix(5, START, [(4, "cancelled"), (3, "failed"), (2, "failed"), (1, "failed")])
    assert prefix == "Attempt 5 since 2026-01-01T12:00:00Z; previous: #4 cancelled, #3 failed, #2 failed. "
    assert compose_note(2, START, [(1, "failed")], "build: boom") == \
        "Attempt 2 since 2026-01-01T12:00:00Z; previous: #1 failed. build: boom"
    assert compose_note(1, START, [], None) is None


@pytest.mark.unit
def test_stale_suffix():
    assert stale_suffix(42) == " [stale: last update 42s ago]"
