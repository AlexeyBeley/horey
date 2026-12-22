"""
The outputs of the snapshot_api tools: compact, under MAX_OUTPUT_CHARACTERS, without email addresses, and pointing to the
next tool call with snapshot_api's tool names (next_call while a snapshot is incomplete, next_steps when it is
complete).
"""

import json
from typing import Any

from horey.snapshot_contract.model import CLASSIFICATIONS
from horey.snapshot_contract.output import (MAX_OUTPUT_CHARACTERS, OUTPUT_MARGIN, fit_dict, output_size, page, redact_output,  # pylint: disable= unused-import
                                            truncate)

from horey.snapshot_api.products import GENERIC_TOOL_NAMES, create_tool_name

# Compare shows every classification but these by default (see health for them).
HIDDEN_CLASSIFICATIONS = ("pre_existing", "improvement")
DEFAULT_CLASSIFICATIONS = [classification for classification in CLASSIFICATIONS if classification not in HIDDEN_CLASSIFICATIONS]
MAX_OCCURRENCES_IN_FINDING = 50
MIN_PAGE_CHARACTERS = 1000


def snapshot_output(snapshot: Any, storage: Any, product: str, configuration_name: str | None) -> dict[str, Any]:
    """
    The output of a create call and of status.

    :param snapshot: the engine's Snapshot
    :param storage: its SnapshotStorage
    :param product: the product name, e.g. "grafana"
    :param configuration_name: the target the next call uses, None - the only one
    :return:
    """

    summary = snapshot.summary(max_errors=10)
    summary["first_errors"] = [{**error, "message": truncate(str(error.get("message") or ""), 300)} for error in summary["first_errors"]]
    summary["storage"] = {"since": storage.created_at(), "retention_limit": storage.retention_limit}
    create = create_tool_name(product)
    if snapshot.status in ("incomplete", "running"):
        arguments: dict[str, Any] = {"label": snapshot.manifest.get("label"), "snapshot_id": snapshot.id}
        if configuration_name:
            arguments["configuration_name"] = configuration_name
        summary["next_call"] = {"tool": create, "arguments": arguments}
        summary["note"] = f"Work remains: call {create} again with next_call's arguments until the status is complete."
    elif snapshot.status == "complete":
        baseline = snapshot.manifest.get("baseline_snapshot_id")
        summary["next_steps"] = ([f"{GENERIC_TOOL_NAMES['compare']}(before_snapshot_id={baseline!r}, after_snapshot_id={snapshot.id!r})"] if baseline else
                                 [f"{GENERIC_TOOL_NAMES['health']}(snapshot_id={snapshot.id!r})",
                                  f"after the upgrade: {create}(label='after-upgrade', baseline_snapshot_id={snapshot.id!r})"])
    return redact_output(fit_dict(summary, ["first_errors", "deleted_by_retention", "warnings"]))


def preflight_output(report: Any, product: str, configuration_name: str | None) -> dict[str, Any]:
    """
    The output of a preflight tool: the status, the failed checks first (message, permission, fix), the routes not
    available, the warnings, the counts; nothing was written.

    :param report: the engine's PreflightReport
    :param product:
    :param configuration_name: the target
    :return:
    """

    document = report.to_dict()
    checks = document.get("checks") or []
    by_outcome = {outcome: [check for check in checks if check.get("outcome") == outcome] for outcome in ("failed", "not_available", "warning")}
    ret: dict[str, Any] = {"status": document.get("status"), "target": configuration_name, "checked": document.get("checked"),
                           "duration_ms": document.get("duration_ms"), "identity": document.get("identity"), "gate_failed": document.get("gate_failed"),
                           "counts": document.get("counts"), "failures": by_outcome["failed"],
                           "not_available": [{key: check.get(key) for key in ("id", "request", "message")} for check in by_outcome["not_available"]],
                           "warnings": [{key: check.get(key) for key in ("id", "message")} for check in by_outcome["warning"]]}
    ret["next_steps"] = ([f"fix the failures, then {create_tool_name(product).replace('_create', '_preflight')}() again"] if ret["failures"] else
                         [f"{create_tool_name(product)}(label='before-upgrade')"])
    return redact_output(fit_dict(ret, ["failures", "not_available", "warnings"]))


def findings_page(findings: list[Any], offset: int, limit: int, base: dict[str, Any]) -> dict[str, Any]:
    """
    A page of compact findings under MAX_OUTPUT_CHARACTERS, with next_offset.

    :param findings: filtered, sorted
    :param offset:
    :param limit:
    :param base: the rest of the output
    :return:
    """

    return page(findings, offset, limit, base, render=lambda finding: finding.to_compact(max_locations=5))


def file_page(snapshot_id: str, path: str, text: str, offset: int, max_characters: int) -> dict[str, Any]:
    """
    A page of a file's text that keeps the output under MAX_OUTPUT_CHARACTERS, with next_offset.

    :param snapshot_id:
    :param path:
    :param text:
    :param offset:
    :param max_characters:
    :return:
    """

    size = max_characters
    while True:
        content = text[offset:offset + size]
        if size < len(text) - offset and "\n" in content[size // 2:]:
            content = content[:content.rindex("\n") + 1]
        result = {"snapshot_id": snapshot_id, "path": path, "offset": offset, "total_characters": len(text), "content": content,
                  "next_offset": offset + len(content) if offset + len(content) < len(text) else None}
        result["truncated"] = result["next_offset"] is not None
        if output_size(result) + OUTPUT_MARGIN <= MAX_OUTPUT_CHARACTERS or size <= MIN_PAGE_CHARACTERS:
            return redact_output(result)
        size = size * 3 // 4


def finding_output(result: dict[str, Any]) -> dict[str, Any]:
    """
    One finding in full (with its evidence fragments), its occurrences capped, cut to the output limit.

    :param result: operations.get_finding
    :return:
    """

    occurrences = result.get("occurrences")
    if occurrences:
        occurrences["locations"] = occurrences["locations"][:MAX_OCCURRENCES_IN_FINDING]
        occurrences["truncated"] = occurrences["count"] > MAX_OCCURRENCES_IN_FINDING
    result = redact_output(result)
    for key in ("evidence", "occurrences", "details"):
        if output_size(result) + OUTPUT_MARGIN <= MAX_OUTPUT_CHARACTERS:
            break
        result[key] = truncate(json.dumps(result[key], default=str), 3000) if result.get(key) else result.get(key)
        result["truncated"] = True
    return result


def rows_as_lines(document: dict[str, Any]) -> str:
    """
    A rows file as text: per frame a header line, then one JSON array per row.

    :param document: a .rows.json.gz document
    :return:
    """

    lines = []
    for frame in document.get("frames") or []:
        columns = frame.get("columns") or []
        lines.append(json.dumps({key: frame.get(key) for key in ("ref_id", "name", "fields", "row_count", "rows_stored", "truncated")}, default=str))
        count = max((len(column) for column in columns), default=0)
        lines += [json.dumps([column[index] if index < len(column) else None for column in columns], default=str) for index in range(count)]
    return "\n".join(lines) + "\n"


def file_transform(path: str, text: str) -> str:
    """
    How a file is shown: rows files one row per line, the rest as stored.

    :param path:
    :param text:
    :return:
    """

    return rows_as_lines(json.loads(text)) if path.endswith(".rows.json.gz") else text
