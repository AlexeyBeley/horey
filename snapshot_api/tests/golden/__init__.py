"""
Golden files of the snapshot feature (moved from horey.grafana_api in the refactor's step G2): deterministic text renderings of what the snapshot code writes (every file of a
snapshot or comparison) and returns (summaries, MCP tool outputs, CLI output, the tool listing). They are compared
byte for byte, so any behavior drift shows as a failing diff.

Only the values that come from the real clock or the host are masked (normalize): the manifest's started / updated /
finished / sequence, the pre-flight time, the storage creation time, the horey version and the storage directory.
Snapshot ids are deterministic because the tests patch secrets.token_hex.

Update the files only on purpose, then review the diff:

    HOREY_UPDATE_GOLDENS=1 build/_build/_venv/bin/python -m pytest tests/test_grafana_goldens.py
"""

import difflib
import gzip
import json
import os
from pathlib import Path
from typing import Any

GOLDEN_DIR = Path(__file__).parent
UPDATE_VARIABLE = "HOREY_UPDATE_GOLDENS"
MASK = "<volatile>"
# Keys whose values come from the real clock or the installed version.
VOLATILE_KEYS = frozenset({"started", "updated", "finished", "checked", "since", "storage_since", "sequence", "horey_grafana_api_version"})
MAX_DIFF_LINES = 300


def normalize(value: Any, replacements: dict[str, str] | None = None) -> Any:
    """
    A value with the volatile keys masked and the replacements applied to every string (keys too).

    :param value:
    :param replacements: text -> placeholder, e.g. the storage directory -> "<root>"
    :return: a new value
    """

    replacements = replacements or {}
    if isinstance(value, dict):
        return {normalize(key, replacements): (MASK if key in VOLATILE_KEYS and item is not None else normalize(item, replacements))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(item, replacements) for item in value]
    if isinstance(value, str):
        for text, placeholder in sorted(replacements.items(), key=lambda item: -len(item[0])):
            if text:
                value = value.replace(text, placeholder)
        return value
    return value


def render_json(value: Any, replacements: dict[str, str] | None = None) -> str:
    """
    Normalized, indented JSON with sorted keys.

    :param value:
    :param replacements:
    :return:
    """

    return json.dumps(normalize(value, replacements), sort_keys=True, indent=1, ensure_ascii=False, default=str)


def render_text(text: str, replacements: dict[str, str] | None = None) -> str:
    """
    A text with the replacements applied.

    :param text:
    :param replacements:
    :return:
    """

    return normalize(text, replacements)


def render_file(path: Path, replacements: dict[str, str] | None = None) -> str:
    """
    One file: JSON (also .json.gz) as normalized JSON, other files as text.

    :param path:
    :param replacements:
    :return:
    """

    data = path.read_bytes()
    if path.suffix == ".gz":
        data = gzip.decompress(data)
    if path.name.endswith((".json", ".json.gz")):
        return render_json(json.loads(data), replacements)
    return render_text(data.decode("utf-8"), replacements)


def render_directory(directory: Path, replacements: dict[str, str] | None = None) -> str:
    """
    Every file of a directory (dot files left out), sorted by path, each under a "=== <path>" line.

    :param directory: a snapshot or comparison directory
    :param replacements:
    :return:
    """

    lines = []
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if not path.is_file() or any(part.startswith(".") for part in relative.parts):
            continue
        lines += [f"=== {relative.as_posix()}", render_file(path, replacements)]
    return "\n".join(lines) + "\n"


def assert_golden(name: str, text: str) -> None:
    """
    text must equal the golden file name; with HOREY_UPDATE_GOLDENS set the file is (re)written instead.

    :param name: file name in the golden directory
    :param text:
    :return:
    """

    path = GOLDEN_DIR / name
    if os.environ.get(UPDATE_VARIABLE):
        path.write_text(text, encoding="utf-8")
        return
    assert path.is_file(), f"Golden file {path} is missing: create it with {UPDATE_VARIABLE}=1"
    expected = path.read_text(encoding="utf-8")
    if text != expected:
        diff = list(difflib.unified_diff(expected.splitlines(), text.splitlines(), f"golden/{name}", "actual", lineterm="", n=2))
        shown = "\n".join(diff[:MAX_DIFF_LINES]) + (f"\n... {len(diff) - MAX_DIFF_LINES} more diff lines" if len(diff) > MAX_DIFF_LINES else "")
        raise AssertionError(f"{name} differs from the golden file ({len(diff)} diff lines):\n{shown}")
