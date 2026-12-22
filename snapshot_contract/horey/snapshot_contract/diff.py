"""
JSON comparison for the providers' compare areas: leaves compared by value (numbers numerically, booleans strictly),
the changed leaves of two documents, and a short message of the changed paths (equal changes give equal messages, so
identical findings group).
"""

from typing import Any

MAX_DIFF_CHANGES = 200


def values_equal(before: Any, after: Any) -> bool:
    """
    JSON leaves: numbers numerically (1 == 1.0), booleans strictly, the rest by value.

    :param before:
    :param after:
    :return:
    """

    if isinstance(before, bool) or isinstance(after, bool):
        return isinstance(before, bool) and isinstance(after, bool) and before == after
    if isinstance(before, (int, float)) and isinstance(after, (int, float)):
        return before == after
    return type(before) is type(after) and before == after


def json_diff(before: Any, after: Any, path: str = "", changes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """
    The changed leaves of two JSON values: dict keys by name, lists by position.

    :param before:
    :param after:
    :param path: dotted path of the values, lists as [index]
    :param changes: appended to
    :return: [{"path", "before", "after", "change": "added", "removed" or "changed"}], at most MAX_DIFF_CHANGES
    """

    changes = [] if changes is None else changes
    if len(changes) >= MAX_DIFF_CHANGES:
        return changes
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after), key=str):
            child = f"{path}.{key}" if path else str(key)
            if key not in before:
                changes.append({"path": child, "before": None, "after": after[key], "change": "added"})
            elif key not in after:
                changes.append({"path": child, "before": before[key], "after": None, "change": "removed"})
            else:
                json_diff(before[key], after[key], child, changes)
        return changes
    if isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            child = f"{path}[{index}]"
            if index >= len(before):
                changes.append({"path": child, "before": None, "after": after[index], "change": "added"})
            elif index >= len(after):
                changes.append({"path": child, "before": before[index], "after": None, "change": "removed"})
            else:
                json_diff(before[index], after[index], child, changes)
        return changes
    if not values_equal(before, after):
        changes.append({"path": path or "$", "before": before, "after": after, "change": "changed"})
    return changes[:MAX_DIFF_CHANGES]


def changes_message(changes: list[dict[str, Any]], limit: int = 5) -> str:
    """
    The changed paths, shortened to three levels: equal changes give equal messages (grouping).

    :param changes:
    :param limit:
    :return:
    """

    paths = sorted({".".join(str(change["path"]).split(".")[:3]) for change in changes})
    return ", ".join(paths[:limit]) + (f" and {len(paths) - limit} more" if len(paths) > limit else "")
