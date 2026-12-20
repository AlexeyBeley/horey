"""
The snapshot MCP tools, registered by mcp_tools.register_mcp_tools: create, continue, inspect and compare snapshots of a
Grafana instance around an upgrade. They write files on the MCP host only (a temporary directory) and never change
Grafana. Every output stays under MAX_OUTPUT_CHARACTERS.
"""

import json
from typing import TYPE_CHECKING, Any, Callable

from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.mcp_formatting import EMAIL_REDACTED, EMAIL_REGEX, MAX_OUTPUT_CHARACTERS, check_limit, truncate
from horey.grafana_api.snapshot import MCP_MAX_RUNTIME_RANGE, GrafanaSnapshotter, Snapshot, SnapshotOptions, server_identity, snapshot_from_storage
from horey.grafana_api.snapshot_compare import CompareOptions, Comparison, SnapshotComparator
from horey.grafana_api.snapshot_findings import CLASSIFICATIONS, Finding, filter_findings
from horey.grafana_api.snapshot_health import health_check
from horey.grafana_api.snapshot_storage import COMPARISON_ID_REGEX, SnapshotNotFoundError, SnapshotStorage, check_relative_path

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

ApiFactory = Callable[[str | None], GrafanaAPI]
# The MCP calls' timeout per Grafana request (the library and CLI default is 60 s).
MCP_REQUEST_TIMEOUT_SECONDS = 30
DEFAULT_CLASSIFICATIONS = [classification for classification in CLASSIFICATIONS if classification not in ("pre_existing", "improvement")]
EVIDENCE_CHARACTERS = 4000
MAX_OCCURRENCES_IN_FINDING = 50
OUTPUT_MARGIN = 500


def snapshot_storage() -> SnapshotStorage:
    """
    The storage of the MCP tools: the temporary directory (or HOREY_GRAFANA_SNAPSHOTS_DIR).

    :return:
    """

    return SnapshotStorage()


def redact_output(value: Any) -> Any:
    """
    Email addresses replaced in every string of an output (the snapshot files already mask them).

    :param value:
    :return:
    """

    if isinstance(value, str):
        return EMAIL_REGEX.sub(EMAIL_REDACTED, value) if "@" in value else value
    if isinstance(value, dict):
        return {key: redact_output(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_output(item) for item in value]
    return value


def output_size(value: Any) -> int:
    """
    The size of an output as the MCP server serializes it.

    :param value:
    :return:
    """

    return len(json.dumps(value, default=str))


def page(findings: list[Finding], offset: int, limit: int, base: dict[str, Any]) -> dict[str, Any]:
    """
    A page of compact findings that keeps the output under MAX_OUTPUT_CHARACTERS, with next_offset.

    :param findings: filtered
    :param offset:
    :param limit:
    :param base: the rest of the output
    :return:
    """

    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError(f"offset must be an integer >= 0, got {offset!r}")
    check_limit(limit, 200)
    result = {**base, "total": len(findings), "offset": offset, "findings": []}
    for finding in findings[offset:offset + limit]:
        compact = finding.to_compact(max_locations=5)
        if output_size(result) + output_size(compact) + OUTPUT_MARGIN > MAX_OUTPUT_CHARACTERS:
            result["truncated"] = True
            break
        result["findings"].append(compact)
    end = offset + len(result["findings"])
    result["next_offset"] = end if end < len(findings) else None
    result.setdefault("truncated", end < len(findings))
    return redact_output(result)


def fit_dict(result: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    """
    Shorten the lists under keys (from the end) until the output fits, setting "truncated".

    :param result:
    :param keys:
    :return:
    """

    for key in keys:
        items = result.get(key)
        while isinstance(items, list) and items and output_size(result) > MAX_OUTPUT_CHARACTERS:
            if len(items) > 1:
                del items[len(items) * 3 // 4:]
            else:
                items.clear()
            result["truncated"] = True
    return result


def snapshot_output(snapshot: Snapshot, storage: SnapshotStorage, configuration_name: str | None) -> dict[str, Any]:
    """
    The output of snapshot_create and snapshot_status.

    :param snapshot:
    :param storage:
    :param configuration_name:
    :return:
    """

    summary = snapshot.summary(max_errors=10)
    summary["first_errors"] = [{**error, "message": truncate(str(error.get("message") or ""), 300)} for error in summary["first_errors"]]
    summary["storage"] = {"since": storage.created_at(), "retention_limit": storage.retention_limit}
    if snapshot.status in ("incomplete", "running"):
        arguments: dict[str, Any] = {"label": snapshot.manifest.get("label"), "snapshot_id": snapshot.id}
        if configuration_name or snapshot.manifest.get("configuration_name"):
            arguments["configuration_name"] = configuration_name or snapshot.manifest.get("configuration_name")
        summary["next_call"] = {"tool": "grafana_api_snapshot_create", "arguments": arguments}
        summary["note"] = "Work remains: call grafana_api_snapshot_create again with next_call's arguments until the status is complete."
    elif snapshot.status == "complete":
        baseline = snapshot.manifest.get("baseline_snapshot_id")
        summary["next_steps"] = ([f"grafana_api_snapshot_compare(before_snapshot_id={baseline!r}, after_snapshot_id={snapshot.id!r})"] if baseline else
                                 [f"grafana_api_snapshot_health(snapshot_id={snapshot.id!r})",
                                  f"after the upgrade: grafana_api_snapshot_create(label='after-upgrade', baseline_snapshot_id={snapshot.id!r})"])
    return redact_output(fit_dict(summary, ["first_errors", "deleted_by_retention", "warnings"]))


def finding_evidence(storage: SnapshotStorage, finding: dict[str, Any]) -> list[dict[str, Any]]:
    """
    The evidence fragments of a finding: each file's JSON pointer target, cut to EVIDENCE_CHARACTERS.

    :param storage:
    :param finding: to_full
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
        fragments.append({**item, "fragment": json.loads(text) if len(text) <= EVIDENCE_CHARACTERS else truncate(text, EVIDENCE_CHARACTERS)})
    return fragments


def register_snapshot_tools(registry: "MCPToolsRegistry", grafana_api: ApiFactory) -> None:  # pylint: disable= too-many-statements, too-many-locals
    """
    Register the snapshot tools.

    :param registry: passed in by horey.mcp
    :param grafana_api: GrafanaAPI per configuration
    """

    @registry.tool(read_only=False, destructive=True, idempotent=False)
    def snapshot_create(label: str, baseline_snapshot_id: str = "", snapshot_id: str = "", dashboard_uids: list[str] | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                        folder_uids: list[str] | None = None, tags: list[str] | None = None, include_data: bool = True,
                        include_alerting: bool = True, include_live_check: bool = True, store_rows: bool = True, anchor: str = "",
                        max_runtime_seconds: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Snapshot a Grafana instance before and after an upgrade, to find what changed. Never changes Grafana; writes
        files on the MCP host only. Workflow:
        1. Before the upgrade: snapshot_create(label="before-upgrade"). While status is "incomplete", call
           snapshot_create again with the arguments in next_call (the snapshot_id) until status is "complete"; each call
           returns within max_runtime_seconds (10 to 600, default 50) and continues where the last one stopped. Then
           read snapshot_health for the problems that exist already and the upgrade risks.
        2. Upgrade Grafana.
        3. After the upgrade: snapshot_create(label="after-upgrade", baseline_snapshot_id=<the before snapshot id>),
           again repeated with next_call until complete. It replays the before snapshot exactly: the same anchor,
           windows, query parameters and variable values, plus a live check of the last minutes.
        4. snapshot_compare(before_snapshot_id, after_snapshot_id): verdict PASS / WARN / FAIL and findings; open one
           with snapshot_get_finding.
        Captured: server and build info, feature toggles, plugins, data sources (settings without secrets, health),
        folders, dashboards (models, panels, variables), the data of every panel with queries (fingerprints, rows),
        library panels, alert rules evaluated at the anchor, contact points, policies.
        Scope: all dashboards, or dashboard_uids / folder_uids (subfolders included) / tags (combined with AND). The
        anchor (the end of the windows) defaults to an hour before now, rounded to 5 minutes; anchor: ISO 8601 or
        epoch ms. Snapshots live in a temporary directory: an MCP server restart loses them all, so do not restart
        it between the before and after snapshots. Only 3 snapshots per Grafana server are kept: creating a 4th
        deletes the oldest (never the baseline), deleted_by_retention lists them. A snapshot of the same server that
        is incomplete must be continued (snapshot_id) or deleted (snapshot_delete) first.
        Returns snapshot_id, status, progress, counts, next_call (when incomplete), deleted_by_retention, the first
        errors, a health summary (counts by severity) when complete, and the path.
        """
        if not isinstance(max_runtime_seconds, int) or not MCP_MAX_RUNTIME_RANGE[0] <= max_runtime_seconds <= MCP_MAX_RUNTIME_RANGE[1]:
            raise ValueError(f"max_runtime_seconds must be between {MCP_MAX_RUNTIME_RANGE[0]} and {MCP_MAX_RUNTIME_RANGE[1]}, got {max_runtime_seconds!r}")
        storage = snapshot_storage()
        if snapshot_id:
            manifest = storage.load_manifest(snapshot_id)
            configuration_name = configuration_name or manifest.get("configuration_name")
        resolved_name = registry.resolve_configuration_name(configuration_name)
        snapshotter = GrafanaSnapshotter(grafana_api(resolved_name), storage, configuration_name=resolved_name)
        options = SnapshotOptions(dashboard_uids=dashboard_uids or None, folder_uids=folder_uids or None, tags=tags or None, include_data=include_data,
                                  include_alerting=include_alerting, include_live_check=include_live_check, store_rows=store_rows, anchor=anchor or None,
                                  max_runtime_seconds=max_runtime_seconds, request_timeout_seconds=MCP_REQUEST_TIMEOUT_SECONDS)
        snapshot = snapshotter.create(label, options, baseline_id=baseline_snapshot_id or None, snapshot_id=snapshot_id or None)
        return snapshot_output(snapshot, storage, resolved_name)

    @registry.tool(read_only=True)
    def snapshot_status(snapshot_id: str) -> dict[str, Any]:
        """
        The state of a snapshot as the last snapshot_create call left it: status (running, incomplete, complete,
        failed), progress per item type (done / total / errors), counts, the first errors, next_call when work remains
        (call grafana_api_snapshot_create with it). Does no work: nothing runs between snapshot_create calls.
        Snapshots are lost when the MCP server restarts.
        """
        storage = snapshot_storage()
        snapshot = snapshot_from_storage(storage, snapshot_id)
        output = snapshot_output(snapshot, storage, None)
        output["being_written"] = storage.is_locked(snapshot_id)
        return output

    @registry.tool(read_only=True)
    def snapshot_list(label_contains: str = "", limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the snapshots, newest first: id, label, created, status, Grafana version, baseline, counts. Filters:
        label_contains, configuration_name (only that Grafana server's snapshots). Also returns since when the storage
        exists (snapshots live in a temporary directory and are lost when the MCP server restarts) and the retention
        limit (3 snapshots per Grafana server).
        """
        check_limit(limit, 500)
        storage = snapshot_storage()
        server_key = None
        if configuration_name:
            api = grafana_api(configuration_name)
            server_key = server_identity(api.public_address, api.namespace)["server_key"]
        snapshots = [item for item in reversed(storage.list()) if label_contains.lower() in str(item.get("label") or "").lower()
                     and (server_key is None or item.get("server_key") == server_key)]
        result = {"storage_since": storage.created_at(), "retention_limit": storage.retention_limit, "count": len(snapshots),
                  "snapshots": snapshots[:limit], "truncated": len(snapshots) > limit}
        return redact_output(fit_dict(result, ["snapshots"]))

    @registry.tool(read_only=True)
    def snapshot_get(snapshot_id: str, path: str = "manifest.json", offset: int = 0, max_characters: int = 20000) -> dict[str, Any]:
        """
        Read one file of a snapshot (or of a comparison: pass its comparison id <before>__<after>, path findings.json,
        summary.json or report.md). Paths as in the manifest's files, e.g. dashboards/<uid>/data/<panel id>.json,
        dashboards/<uid>/variables/<name>.json, health/report.md. .gz files are decompressed, rows one per line.
        Returns content from offset (characters) and next_offset while more remains.
        """
        storage = snapshot_storage()
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError(f"offset must be an integer >= 0, got {offset!r}")
        check_limit(max_characters, MAX_OUTPUT_CHARACTERS)
        if COMPARISON_ID_REGEX.fullmatch(snapshot_id):
            text = storage.read_comparison_file(snapshot_id, path)
        else:
            check_relative_path(path)
            if not storage.exists(snapshot_id):
                raise storage.not_found_error(snapshot_id)
            text = storage.read_text(snapshot_id, path)
            if path.endswith(".rows.json.gz"):
                text = rows_as_lines(json.loads(text))
        size = max_characters
        while True:
            content = text[offset:offset + size]
            if size < len(text) - offset and "\n" in content[size // 2:]:
                content = content[:content.rindex("\n") + 1]
            result = {"snapshot_id": snapshot_id, "path": path, "offset": offset, "total_characters": len(text), "content": content,
                      "next_offset": offset + len(content) if offset + len(content) < len(text) else None}
            result["truncated"] = result["next_offset"] is not None
            if output_size(result) + OUTPUT_MARGIN <= MAX_OUTPUT_CHARACTERS or size <= 1000:
                return redact_output(result)
            size = size * 3 // 4

    @registry.tool(read_only=True)
    def snapshot_health(snapshot_id: str, min_severity: str = "minor", categories: list[str] | None = None, dashboard_uid: str = "",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                        target_version: str = "", offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """
        The problems one snapshot shows without a second one (unhealthy data sources, panels with capture errors,
        query errors or no data, invalid variables, missing data sources or plugins, library panels that fail, alert
        rules in Error / NoData or failing evaluation, missing contact points) and the upgrade risks (Angular or
        deprecated plugins, panel types Grafana migrates, unsigned plugins, old dashboard schemas; with
        target_version, e.g. "13.4.0", plugins that do not support it). Identical problems are grouped with their
        locations. Read it on the before snapshot to know what was already broken. Filters: min_severity (critical,
        major, minor, info), categories, dashboard_uid. Pages: offset, limit, next_offset. Open a finding with
        snapshot_get_finding(comparison_id=<the snapshot id>, finding_id).
        """
        storage = snapshot_storage()
        manifest = storage.load_manifest(snapshot_id)
        findings = health_check(storage, snapshot_id, target_version or None)
        selected = filter_findings(findings, min_severity, None, categories, dashboard_uid)
        counts = {severity: sum(1 for finding in findings if finding.severity == severity) for severity in ("critical", "major", "minor", "info")}
        return page(selected, offset, limit, {"snapshot_id": snapshot_id, "status": manifest.get("status"),
                                              "grafana_version": (manifest.get("grafana") or {}).get("version"), "counts": counts})

    @registry.tool(read_only=False, destructive=False, idempotent=True)
    def snapshot_compare(before_snapshot_id: str, after_snapshot_id: str, min_severity: str = "minor", classifications: list[str] | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                         categories: list[str] | None = None, dashboard_uid: str = "", offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """
        Compare the before snapshot with the after one (normally the snapshot taken with
        baseline_snapshot_id=before_snapshot_id after the upgrade): verdict FAIL (a critical regression or unknown
        difference), WARN (a major one, or a partial comparison) or PASS; headlines; counts by severity and
        classification; warnings (incomplete snapshots, other server, not a replay); a page of findings. Each finding:
        id, severity, classification, category, title, location, before / after, grafana_url (the panel at the
        captured window), next_steps (e.g. grafana_api_get_panel_data with the same window and variables).
        Classifications: regression (fine before, a problem after), unknown (no rule explains it), environment_change
        (explained by something else: a dashboard edited between the snapshots, data source settings changed, a
        metrics rollup, another horey version), expected_upgrade_change (version, migrations, plugin updates),
        pre_existing (the same problem before and after) and improvement. classifications=None shows all but
        pre_existing and improvement (see snapshot_health for those). Writes the comparison files on the MCP host and
        returns comparison_id; offset > 0 pages through the stored comparison. Open a finding with
        snapshot_get_finding.
        """
        storage = snapshot_storage()
        comparator = SnapshotComparator(storage)
        comparison_id = storage.comparison_id(before_snapshot_id, after_snapshot_id)
        comparison: Comparison | None = None
        if offset:
            try:
                comparison = comparator.load(comparison_id)
            except SnapshotNotFoundError:
                comparison = None
        if comparison is None:
            comparison = comparator.compare(before_snapshot_id, after_snapshot_id, CompareOptions())
        selected = filter_findings(comparison.findings, min_severity, DEFAULT_CLASSIFICATIONS if classifications is None else classifications,
                                   categories, dashboard_uid)
        hidden = {classification: sum(1 for finding in comparison.findings if finding.classification == classification)
                  for classification in ("pre_existing", "improvement")} if classifications is None else {}
        base = {"comparison_id": comparison.id, "verdict": comparison.verdict, "headlines": comparison.summary.get("headlines") or [],
                "counts": comparison.summary.get("counts"), "partial": comparison.partial, "warnings": [truncate(warning, 500) for warning in comparison.warnings],
                "hidden": hidden, "report": comparison.paths.get("report.md")}
        return page(selected, offset, limit, base)

    @registry.tool(read_only=True)
    def snapshot_get_finding(comparison_id: str, finding_id: str) -> dict[str, Any]:
        """
        One finding in full: details (changed JSON paths, statistics deltas, counts), hint (likely causes),
        next_steps (MCP calls to investigate, e.g. grafana_api_get_panel_data with the captured window and pinned
        variables, grafana_api_check_datasource_health), grafana_urls of both snapshots, occurrences (grouped
        findings: every location) and the evidence: the fragments of the snapshot files on both sides. comparison_id
        from snapshot_compare; for a health finding pass the snapshot id.
        """
        storage = snapshot_storage()
        if COMPARISON_ID_REGEX.fullmatch(comparison_id):
            findings = SnapshotComparator(storage).load(comparison_id).findings
        else:
            findings = health_check(storage, comparison_id)
        finding = next((item for item in findings if item.id == finding_id), None)
        if finding is None:
            raise ValueError(f"Finding {finding_id} not found in {comparison_id}: take the ids from snapshot_compare or snapshot_health")
        result = finding.to_full()
        occurrences = result.get("occurrences")
        if occurrences:
            occurrences["locations"] = occurrences["locations"][:MAX_OCCURRENCES_IN_FINDING]
            occurrences["truncated"] = occurrences["count"] > MAX_OCCURRENCES_IN_FINDING
        result["evidence"] = finding_evidence(storage, result)
        result = redact_output(result)
        for key in ("evidence", "occurrences", "details"):
            if output_size(result) + OUTPUT_MARGIN <= MAX_OUTPUT_CHARACTERS:
                break
            result[key] = truncate(json.dumps(result[key], default=str), 3000) if result.get(key) else result.get(key)
            result["truncated"] = True
        return result

    @registry.tool(read_only=False, destructive=True, idempotent=True)
    def snapshot_delete(snapshot_id: str) -> dict[str, Any]:
        """
        Delete a snapshot and the comparisons that used it, e.g. an incomplete snapshot that blocks a new one. Only
        3 snapshots per Grafana server are kept anyway (the oldest is deleted when a 4th is created).
        """
        storage = snapshot_storage()
        try:
            comparisons = storage.delete(snapshot_id)
        except SnapshotNotFoundError:
            return {"snapshot_id": snapshot_id, "deleted": False, "note": "No such snapshot: nothing to delete"}
        return {"snapshot_id": snapshot_id, "deleted": True, "comparisons_deleted": comparisons}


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
