"""
Product versions: "12.2.1", "3.7.0", "v13.0.0-pre" as (major, minor, patch), and requirement checks such as a plugin's
">=10.4.0 <12.0.0" or "^11.0.0".
"""

import re
from typing import Any

VERSION_REGEX = re.compile(r"^(\d+|x|\*)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?")


def parse_version(text: Any) -> tuple[int, int, int] | None:
    """
    "12.2.1", "13.0.0-pre", "12.2.1+security-01" -> (major, minor, patch).

    :param text:
    :return: None when it is not a version
    """

    match = re.match(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)) if match else None


def version_tuple(text: str) -> tuple[int, int, int] | None:
    """
    A version with x / * wildcards as -1.

    :param text:
    :return:
    """

    match = VERSION_REGEX.match(text.strip().lstrip("v"))
    if match is None:
        return None
    return tuple(-1 if part in (None, "x", "*") else int(part) for part in match.groups())  # type: ignore[return-value]


def comparator_ok(comparator: str, version: tuple[int, int, int]) -> bool | None:
    """
    One semver comparator: >=, <=, >, <, =, ^, ~ or a bare (wildcard) version.

    :param comparator:
    :param version:
    :return: None when it does not parse
    """

    match = re.match(r"^(>=|<=|>|<|=|\^|~)?\s*(.+)$", comparator.strip())
    bound = version_tuple(match.group(2)) if match else None
    if match is None or bound is None:
        return None
    operator = match.group(1) or "="
    floor = tuple(max(part, 0) for part in bound)
    if operator == "^":
        upper = (floor[0] + 1, 0, 0) if floor[0] > 0 else (0, floor[1] + 1, 0)
        return floor <= version < upper
    if operator == "~":
        return floor <= version < (floor[0], floor[1] + 1, 0)
    if operator == "=" and -1 in bound:
        return all(part in (-1, actual) for part, actual in zip(bound, version))
    return {">=": version >= floor, "<=": version <= floor, ">": version > floor, "<": version < floor, "=": version == floor}[operator]


def version_satisfies(version: str, requirement: str) -> bool | None:
    """
    Whether a version meets a requirement, e.g. ">=10.4.0", ">=10.0.0 <12.0.0", "^11.0.0", "3.x || 4.x".

    :param version:
    :param requirement:
    :return: None when either does not parse
    """

    actual = version_tuple(version)
    if actual is None or -1 in actual:
        return None
    any_result = None
    for alternative in requirement.split("||"):
        results = [comparator_ok(comparator, actual) for comparator in re.findall(r"(?:>=|<=|>|<|=|\^|~)?\s*[\dx*.]+", alternative)]
        if not results or None in results:
            continue
        any_result = bool(any_result) or all(results)
    return any_result
