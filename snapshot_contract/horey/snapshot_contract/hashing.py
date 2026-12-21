"""
Canonical JSON and hashes: equal values give equal texts and equal hashes, whatever the key order.
"""

import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    """
    JSON with sorted keys and no whitespace: equal values give equal texts.

    :param value:
    :return:
    """

    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_text(text: str) -> str:
    """
    sha256 hex digest of a text.

    :param text:
    :return:
    """

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def json_sha256(value: Any) -> str:
    """
    sha256 of the canonical JSON of a value.

    :param value:
    :return:
    """

    return sha256_text(canonical_json(value))


def short_hash(value: Any, length: int = 10) -> str:
    """
    The first characters of json_sha256 of a value (of a string: of the string itself).

    :param value:
    :param length:
    :return:
    """

    return (sha256_text(value) if isinstance(value, str) else json_sha256(value))[:length]
