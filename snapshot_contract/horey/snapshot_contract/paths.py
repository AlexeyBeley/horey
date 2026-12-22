"""
Paths inside a snapshot: file names derived from product data that can never traverse paths, and the check of a
relative path a caller passes.
"""

import hashlib
import re
from pathlib import PurePosixPath
from typing import Any

SAFE_NAME_REGEX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def safe_name(value: Any) -> str:
    """
    A file name derived from product data (a uid, a variable name): used as is when it is a plain short name, else a
    slug plus a hash, so it can never traverse paths and long names stay short.

    :param value:
    :return:
    """

    text = str(value)
    if SAFE_NAME_REGEX.fullmatch(text) and text not in (".", ".."):
        return text
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.")[:60] or "item"
    return f"{slug}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


def check_relative_path(relative_path: str) -> PurePosixPath:
    """
    A path inside a snapshot: relative, no "..", no empty parts.

    :param relative_path:
    :return:
    """

    path = PurePosixPath(str(relative_path).replace("\\", "/"))
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts) or str(relative_path).startswith("/"):
        raise ValueError(f"Invalid snapshot file path {relative_path!r}: expected a relative path like <section>/<item>.json")
    return path
