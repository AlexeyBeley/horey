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
