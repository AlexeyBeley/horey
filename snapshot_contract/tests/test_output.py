"""
Testing horey.snapshot_contract.output: truncation, redaction of free text and system messages, size fitting and
pages. Offline.
"""

import json

import pytest

from horey.snapshot_contract.output import (MAX_OUTPUT_CHARACTERS, check_limit, fit_dict, fit_to_size, page, redact_message, redact_output, redact_text,
                                            truncate, truncate_strings)

# pylint: disable= missing-function-docstring


@pytest.mark.unit
def test_truncate() -> None:
    assert truncate("abc", 3) == "abc" and truncate("abcd", 3) == "abc...[truncated]"
    assert truncate_strings({"a": ["x" * 12], "b": 1}, 10) == {"a": ["xxxxxxxxxx... [2 more characters]"], "b": 1}


@pytest.mark.unit
def test_redaction() -> None:
    assert redact_text("mail user-horey@horey.com at https://user-horey:password-horey@horey.com/x") == "mail [email redacted] at [url redacted]"
    assert redact_message("https://user-horey:password-horey@horey.com/q?token=token-horey by user-horey@horey.com") == \
        "https://[redacted]@horey.com/q?token=[redacted] by [email redacted]"
    assert redact_output({"a": ["user-horey@horey.com"], "b": 1}) == {"a": ["[email redacted]"], "b": 1}


@pytest.mark.unit
def test_fit() -> None:
    result = fit_to_size({"items": ["x" * 100] * 1000}, "items", 5000)
    assert result["truncated"] and len(json.dumps(result)) <= 5000
    result = fit_dict({"a": ["x" * 100] * 100, "b": ["y" * 100] * 100}, ["a", "b"], 3000)
    assert result["truncated"] and len(json.dumps(result)) <= 3000 and not result["a"]


@pytest.mark.unit
def test_page_keeps_the_output_under_the_limit() -> None:
    items = [{"id": index, "text": "x" * 500, "mail": "user-horey@horey.com"} for index in range(100)]
    first = page(items, 0, 200, {"base": True})
    assert first["truncated"] and first["next_offset"] == len(first["findings"]) and len(json.dumps(first)) <= MAX_OUTPUT_CHARACTERS
    assert "user-horey@horey.com" not in json.dumps(first)
    last = page(items, 95, 10, {}, render=lambda item: item["id"], key="ids")
    assert last["ids"] == [95, 96, 97, 98, 99] and last["next_offset"] is None and last["truncated"] is False
    for offset, limit in ((-1, 10), (0, 0), (0, 201)):
        with pytest.raises(ValueError):
            page(items, offset, limit, {})
    with pytest.raises(ValueError, match="limit must be between 1 and 5"):
        check_limit(6, 5)
