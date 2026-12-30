"""
Version data of the OpenSearch REST snapshot provider: the supported range, the version ids indices record
(index.version.created), the oldest index major a version can read, and the version-pair rules (what an upgrade changes
by itself). Generic rules only: the specifics of a version pair come from the OpenSearch release notes and are added to
VERSION_PAIR_RULES per upgrade, never invented.
"""

import re
from typing import Any

MIN_OPENSEARCH_VERSION = (3, 7, 0)
TESTED_OPENSEARCH_VERSIONS = ("3.7.0", "3.9.0")
KINDS = ("engine_upgrade", "service_software_update", "configuration_change")
# OpenSearch version ids have this bit set (Elasticsearch's do not): id = major * 1000000 + minor * 10000 + revision * 100
# + build, XOR the mask.
OPENSEARCH_VERSION_MASK = 0x08000000
# The Elasticsearch major an OpenSearch major's indices correspond to (OpenSearch 1.x reads Elasticsearch 7.x indices).
ELASTICSEARCH_EQUIVALENT_MAJOR = {7: 1, 6: 0}

# ("<major>.<minor>" before, "<major>.<minor>" after) -> rules, from the release notes of the pair:
#   "removed_settings" / "deprecated_settings": setting keys (exact or ending with ".*");
#   "removed_plugins": plugin component names; "removed_apis": request paths (prefixes).
VERSION_PAIR_RULES: dict[tuple[str, str], dict[str, tuple[str, ...]]] = {}

OPENSEARCH_VERSION_REGEX = re.compile(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?")


def parse_opensearch_version(text: Any) -> tuple[int, int, int] | None:
    """
    "3.9.0", "3.9", "OpenSearch_3.9" -> (3, 9, 0).
    """

    match = OPENSEARCH_VERSION_REGEX.match(str(text or "").rsplit("_", maxsplit=1)[-1])
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)) if match else None


def index_created_version(value: Any) -> tuple[str, tuple[int, int, int]] | None:
    """
    The engine and version of an index.version.created id.

    :param value: e.g. "3070099" (an unmasked id) or an OpenSearch masked id
    :return: ("opensearch" or "elasticsearch", (major, minor, revision)), None when it is not an id
    """

    try:
        number = int(str(value))
    except ValueError:
        return None
    engine = "opensearch"
    if number & OPENSEARCH_VERSION_MASK:
        number ^= OPENSEARCH_VERSION_MASK
    elif number // 1000000 in ELASTICSEARCH_EQUIVALENT_MAJOR:
        engine = "elasticsearch"
    return engine, (number // 1000000, (number // 10000) % 100, (number // 100) % 100)


def readable_by(created: tuple[str, tuple[int, int, int]], target: tuple[int, int, int]) -> bool:
    """
    Whether a version reads an index: indices of the previous major and later (Lucene reads one major back), an
    Elasticsearch index counting as the OpenSearch major it corresponds to.
    """

    engine, version = created
    major = ELASTICSEARCH_EQUIVALENT_MAJOR.get(version[0], -1) if engine == "elasticsearch" else version[0]
    return major >= target[0] - 1


def pair_rules(before: Any, after: Any) -> dict[str, tuple[str, ...]]:
    """
    The version-pair rules of two versions, {} when none are known.
    """

    first, second = parse_opensearch_version(before), parse_opensearch_version(after)
    if first is None or second is None:
        return {}
    return VERSION_PAIR_RULES.get((f"{first[0]}.{first[1]}", f"{second[0]}.{second[1]}"), {})


def matches_any(key: str, patterns: tuple[str, ...]) -> bool:
    """
    Whether a key is one of the patterns (exact, or a prefix pattern ending with ".*").
    """

    return any(key == pattern or (pattern.endswith(".*") and key.startswith(pattern[:-1])) for pattern in patterns)
