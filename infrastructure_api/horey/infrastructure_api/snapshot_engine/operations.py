"""
The snapshot operations as plain functions over a product's storage and provider, returning data (no tool shaping):
status, list, read a file, a finding with its evidence, compare, health, delete, export, import. horey.snapshot_api
wraps them as MCP tools and CLI commands.
"""

import json
from pathlib import Path
from typing import Any, Callable

from horey.snapshot_contract.findings import Finding
from horey.snapshot_contract.model import CompareOptionsBase

from horey.infrastructure_api.snapshot_engine.compare import Comparison, SnapshotComparator
from horey.infrastructure_api.snapshot_engine.health import health_check
from horey.infrastructure_api.snapshot_engine.runtime import Snapshot, snapshot_from_storage
from horey.infrastructure_api.snapshot_engine.storage import (COMPARISON_ID_REGEX, SnapshotNotFoundError, SnapshotStorage, check_relative_path)

EVIDENCE_CHARACTERS = 4000


def status(storage: SnapshotStorage, snapshot_id: str) -> tuple[Snapshot, bool]:
    """
    A snapshot's state as the last create call left it (no work).

    :param storage:
    :param snapshot_id:
    :return: (snapshot, whether another call is writing it now)
    """

    return snapshot_from_storage(storage, snapshot_id), storage.is_locked(snapshot_id)


def list_snapshots(storage: SnapshotStorage, label_contains: str = "", server_key: str | None = None) -> list[dict[str, Any]]:
    """
    The snapshot summaries, newest first.

    :param storage:
    :param label_contains: case-insensitive
    :param server_key: only this server's
    :return:
    """

    return [item for item in reversed(storage.list()) if label_contains.lower() in str(item.get("label") or "").lower()
            and (server_key is None or item.get("server_key") == server_key)]


def is_comparison_id(value: str) -> bool:
    """
    <before id>__<after id>.

    :param value:
    :return:
    """

    return isinstance(value, str) and COMPARISON_ID_REGEX.fullmatch(value) is not None


def read_file_text(storage: SnapshotStorage, snapshot_id: str, path: str, transform: Callable[[str, str], str] | None = None) -> str:
    """
    A file of a snapshot (or of a comparison: pass its id and findings.json, summary.json or report.md) as text, .gz
    decompressed.

    :param storage:
    :param snapshot_id: a snapshot id or a comparison id
    :param path:
    :param transform: (path, text) -> text, e.g. rows files one row per line
    :return:
    """

    if is_comparison_id(snapshot_id):
        return storage.read_comparison_file(snapshot_id, path)
    check_relative_path(path)
    if not storage.exists(snapshot_id):
        raise storage.not_found_error(snapshot_id)
    text = storage.read_text(snapshot_id, path)
    return transform(path, text) if transform is not None else text


def text_page(text: str, offset: int, size: int) -> tuple[str, int | None]:
    """
    A page of a text from offset, at most size characters, cut after a line end when one is in its second half.

    :param text:
    :param offset:
    :param size:
    :return: (content, next offset or None at the end)
    """

    content = text[offset:offset + size]
    if size < len(text) - offset and "\n" in content[size // 2:]:
        content = content[:content.rindex("\n") + 1]
    return content, offset + len(content) if offset + len(content) < len(text) else None


def finding_evidence(storage: SnapshotStorage, finding: dict[str, Any], max_characters: int = EVIDENCE_CHARACTERS) -> list[dict[str, Any]]:
    """
    The evidence fragments of a finding: each file's JSON pointer target, cut to max_characters.

    :param storage:
    :param finding: to_full
    :param max_characters:
    :return:
    """

    fragments = []
    for item in finding.get("evidence") or []:
        fragment: Any = None
        try:
            value: Any = storage.read_json(item["snapshot_id"], item["path"], None)
            for part in [part for part in str(item.get("pointer") or "").split("/") if part]:
                value = value[int(part)] if isinstance(value, list) else (value or {}).get(part.replace("~1", "/").replace("~0", "~"))
            fragment = value
        except (SnapshotNotFoundError, ValueError, KeyError, IndexError, TypeError, OSError) as error_inst:
            fragment = f"not readable: {type(error_inst).__name__}"
        text = json.dumps(fragment, default=str, sort_keys=True, ensure_ascii=False)
        fragments.append({**item, "fragment": json.loads(text) if len(text) <= max_characters else text[:max_characters] + "...[truncated]"})
    return fragments


def findings_of(storage: SnapshotStorage, provider: Any, comparison_or_snapshot_id: str) -> list[Finding]:
    """
    The findings of a stored comparison, or the health findings of a snapshot.

    :param storage:
    :param provider: a SnapshotProviderDescriptor
    :param comparison_or_snapshot_id:
    :return:
    """

    if is_comparison_id(comparison_or_snapshot_id):
        return SnapshotComparator(storage, provider).load(comparison_or_snapshot_id).findings
    return health_check(storage, provider, comparison_or_snapshot_id)


def get_finding(storage: SnapshotStorage, provider: Any, comparison_or_snapshot_id: str, finding_id: str) -> dict[str, Any]:
    """
    One finding in full, with the evidence fragments.

    :param storage:
    :param provider:
    :param comparison_or_snapshot_id: a comparison id, or a snapshot id for a health finding
    :param finding_id:
    :return: to_full plus "evidence" with fragments
    """

    finding = next((item for item in findings_of(storage, provider, comparison_or_snapshot_id) if item.id == finding_id), None)
    if finding is None:
        raise ValueError(f"Finding {finding_id} not found in {comparison_or_snapshot_id}: take the ids from the compare or health results")
    result = finding.to_full()
    result["evidence"] = finding_evidence(storage, result)
    return result


def compare(storage: SnapshotStorage, provider: Any, before_id: str, after_id: str, options: CompareOptionsBase | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
            reuse: bool = False) -> Comparison:
    """
    Compare two snapshots (writes the comparison files); reuse - the stored comparison of the pair when it exists.

    :param storage:
    :param provider:
    :param before_id:
    :param after_id:
    :param options:
    :param reuse:
    :return:
    """

    comparator = SnapshotComparator(storage, provider)
    if reuse:
        try:
            return comparator.load(storage.comparison_id(before_id, after_id))
        except SnapshotNotFoundError:
            pass
    return comparator.compare(before_id, after_id, options)


def health(storage: SnapshotStorage, provider: Any, snapshot_id: str, target_version: str | None = None) -> list[Finding]:
    """
    The health findings of a snapshot.

    :param storage:
    :param provider:
    :param snapshot_id:
    :param target_version:
    :return:
    """

    storage.load_manifest(snapshot_id)
    return health_check(storage, provider, snapshot_id, None, target_version)


def delete(storage: SnapshotStorage, snapshot_id: str) -> dict[str, Any]:
    """
    Delete a snapshot and the comparisons that used it; an unknown id deletes nothing.

    :param storage:
    :param snapshot_id:
    :return: {"snapshot_id", "deleted", "comparisons_deleted" | "note"}
    """

    try:
        comparisons = storage.delete(snapshot_id)
    except SnapshotNotFoundError:
        return {"snapshot_id": snapshot_id, "deleted": False, "note": "No such snapshot: nothing to delete"}
    return {"snapshot_id": snapshot_id, "deleted": True, "comparisons_deleted": comparisons}


def export(storage: SnapshotStorage, snapshot_id: str, path: str | Path) -> str:
    """
    Pack a complete snapshot into a tar.gz archive.

    :param storage:
    :param snapshot_id:
    :param path:
    :return: the archive path
    """

    return storage.export(snapshot_id, path)


def import_snapshot(storage: SnapshotStorage, path: str | Path) -> str:
    """
    Import an archive made by export, verified against its manifest.

    :param storage:
    :param path:
    :return: the snapshot id
    """

    return storage.import_snapshot(path)
