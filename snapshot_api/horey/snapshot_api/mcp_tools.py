"""
MCP tools of horey.snapshot_api. Loaded by horey.mcp, see mcp/README.md.

Snapshots of a product (Grafana, OpenSearch) before and after an upgrade, compared to find regressions. The generic
tools work on any product's snapshot by id (the product is read from the snapshot); each product adds its own create
(and preflight) tool. A target configuration (snapshot_api_configuration[_<suffix>].json) names a product and the
configurations of its providers. The tools write files on the MCP host only (snapshots and comparisons in a temporary
directory, lost when the MCP server restarts) and never change the product.
"""

from typing import TYPE_CHECKING, Any

from horey.infrastructure_api.snapshot_engine import operations
from horey.infrastructure_api.snapshot_engine.findings import filter_findings
from horey.snapshot_contract.output import check_limit, check_offset, fit_dict, redact_output, truncate

from horey.snapshot_api.api import SnapshotApi
from horey.snapshot_api.config import TargetConfigurationError, TargetResolver
from horey.snapshot_api.output import (DEFAULT_CLASSIFICATIONS, HIDDEN_CLASSIFICATIONS, file_page, file_transform, finding_output, findings_page,
                                       snapshot_output)
from horey.snapshot_api.products import ProductRegistry

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

MAX_LIST = 500


def register_mcp_tools(registry: "MCPToolsRegistry", products: ProductRegistry | None = None) -> None:
    """
    Register the tools: snapshot_api_list_configurations (targets and product status), the generic tools, then each
    product's tools (their provider imported only when called).

    :param registry: passed in by horey.mcp
    :param products: default ProductRegistry() (tests pass their own)
    """

    products = products or ProductRegistry()
    api = SnapshotApi(products, TargetResolver.from_registry(registry, products.names))
    register_list_configurations(registry, api)
    register_generic_tools(registry, api)
    for name in products.names:
        try:
            product = products.product(name)
        except Exception:  # pylint: disable= broad-exception-caught
            continue
        product.register_tools(registry, api)


def register_list_configurations(registry: "MCPToolsRegistry", api: SnapshotApi) -> None:
    """
    snapshot_api_list_configurations: the targets, each with its product and name, and whether each product is available.
    Registered before any tool with a configuration_name parameter, in place of the registry's plain listing.

    :param registry:
    :param api:
    :return:
    """

    @registry.tool(name="list_configurations", read_only=True)
    def list_configurations() -> dict[str, Any]:
        """
        List the snapshot targets: configuration file names (pass one as configuration_name), each with its product
        (grafana, opensearch) and name, and whether each product is available (a product whose provider failed to load
        is reported here; the others stay usable). Each target is a separate system or environment (e.g. development,
        staging, production): if it is not clear which one the user means, ask.
        """
        targets = []
        for name in api.resolver.names():
            try:
                target = api.resolver.load(name)
                targets.append({"configuration_name": name, "product": target.product, "name": target.name, "description": target.description})
            except (TargetConfigurationError, OSError, ValueError) as error_inst:
                targets.append({"configuration_name": name, "error": truncate(str(error_inst), 500)})
        return {"configurations": targets, "products": api.products.status()}

    if hasattr(registry, "_list_configurations_registered"):
        registry._list_configurations_registered = True  # the registry's plain listing would duplicate the tool name


def register_generic_tools(registry: "MCPToolsRegistry", api: SnapshotApi) -> None:  # pylint: disable= too-many-statements
    """
    The tools that work on any product's snapshots.

    :param registry:
    :param api:
    :return:
    """

    @registry.tool(read_only=True)
    def status(snapshot_id: str, product: str = "") -> dict[str, Any]:
        """
        The state of a snapshot as the last create call left it: status (running, incomplete, complete, failed),
        progress per item type (done / total / errors), counts, the first errors, next_call when work remains (call the
        create tool with it). Does no work: nothing runs between create calls. Snapshots are lost when the MCP server
        restarts. product: only when two products hold the id.
        """
        found, storage = api.locate(snapshot_id, product)
        snapshot, being_written = operations.status(storage, snapshot_id)
        output = snapshot_output(snapshot, storage, found.name, found.target_for_manifest(snapshot.manifest, api.resolver))
        output["being_written"] = being_written
        output["product"] = found.name
        return output

    @registry.tool(name="list", read_only=True)
    def list_snapshots(label_contains: str = "", product: str = "", configuration_name: str | None = None, limit: int = 50) -> dict[str, Any]:  # pylint: disable= too-many-locals
        """
        List the snapshots of every product, newest first: id, product, label, created, status, product version,
        baseline, counts. Filters: label_contains, product (grafana, opensearch), configuration_name (only that target's
        server). Also returns since when the storage exists (snapshots live in a temporary directory and are lost when the
        MCP server restarts), the retention limit (snapshots kept per server) and whether each product is available.
        """
        check_limit(limit, MAX_LIST)
        server_key, product_filter = None, product
        if configuration_name:
            target = api.resolver.load(configuration_name)
            provider, _ = api.provider(target)
            server_key, product_filter = provider.identity().server_key, target.product
        keyed, since, retention = [], [], 3
        for found in api.products_of(product_filter):
            storage = api.storage(found)
            retention = storage.retention_limit
            if storage.created_at():
                since.append(storage.created_at())
            for item in operations.list_snapshots(storage, label_contains, server_key):
                manifest = storage.load_manifest(item["snapshot_id"])
                if api.owns(found, manifest):
                    keyed.append((storage.age_key(manifest), {**item, "product": found.name}))
        snapshots = [item for _, item in sorted(keyed, key=lambda pair: pair[0], reverse=True)]
        result = {"storage_since": min(since) if since else None, "retention_limit": retention, "count": len(snapshots), "snapshots": snapshots[:limit],
                  "truncated": len(snapshots) > limit, "products": api.products.status()}
        return redact_output(fit_dict(result, ["snapshots"]))

    @registry.tool(read_only=True)
    def get(snapshot_id: str, path: str = "manifest.json", offset: int = 0, max_characters: int = 20000, product: str = "") -> dict[str, Any]:
        """
        Read one file of a snapshot (or of a comparison: pass its comparison id <before>__<after>, path findings.json,
        summary.json or report.md). Paths as in the manifest's files, e.g. health/report.md or the product's item
        files. .gz files are decompressed, rows files one row per line. Returns content from offset (characters) and
        next_offset while more remains.
        """
        check_offset(offset)
        check_limit(max_characters, 20000)
        _, storage = api.locate(snapshot_id, product)
        return file_page(snapshot_id, path, operations.read_file_text(storage, snapshot_id, path, file_transform), offset, max_characters)

    @registry.tool(read_only=True)
    def health(snapshot_id: str, min_severity: str = "minor", categories: list[str] | None = None, location: dict[str, str] | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
               target_version: str = "", offset: int = 0, limit: int = 50, product: str = "") -> dict[str, Any]:
        """
        The problems one snapshot shows without a second one (unhealthy items, capture and query errors, missing
        dependencies, failing alerting) and the upgrade risks (deprecated plugins and settings, old schemas; with
        target_version, what does not support it). Identical problems are grouped with their locations. Read it on the
        before snapshot to know what was already broken. Filters: min_severity (critical, major, minor, info),
        categories, location (e.g. {"dashboard_uid": "..."} or {"index": "..."}). Pages: offset, limit, next_offset.
        Open a finding with get_finding(comparison_id=<the snapshot id>, finding_id).
        """
        found, storage = api.locate(snapshot_id, product)
        descriptor = found.descriptor
        manifest = storage.load_manifest(snapshot_id)
        findings = operations.health(storage, descriptor, snapshot_id, target_version or None)
        selected = filter_findings(findings, min_severity, None, categories, location or None, tuple(descriptor.categories))
        counts = {severity: sum(1 for finding in findings if finding.severity == severity) for severity in ("critical", "major", "minor", "info")}
        settings = descriptor.storage_settings
        return findings_page(selected, offset, limit, {"snapshot_id": snapshot_id, "status": manifest.get("status"),
                                                       settings.version_key: settings.product_version(manifest), "counts": counts})

    @registry.tool(read_only=False, destructive=False, idempotent=True)
    def compare(before_snapshot_id: str, after_snapshot_id: str, min_severity: str = "minor", classifications: list[str] | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
                categories: list[str] | None = None, location: dict[str, str] | None = None, offset: int = 0, limit: int = 50, product: str = "",
                configuration_name: str | None = None) -> dict[str, Any]:
        """
        Compare the before snapshot with the after one (normally the snapshot taken with
        baseline_snapshot_id=before_snapshot_id after the upgrade); both must be of the same product. Returns the
        verdict FAIL (a critical regression or unknown difference), WARN (a major one, or a partial comparison) or PASS;
        headlines; counts by severity and classification; warnings (incomplete snapshots, other server, not a replay); a
        page of findings. Each finding: id, severity, classification, category, title, location, before / after, a link
        where the product has one, next_steps (the exact tool calls to investigate). Classifications: regression (fine
        before, a problem after), unknown (no rule explains it), environment_change (explained by something else: an
        item edited between the snapshots, retention, late data, cold caches), expected_upgrade_change (version,
        migrations, plugin updates), pre_existing (the same problem before and after) and improvement.
        classifications=None shows all but pre_existing and improvement (see health for those). configuration_name: the
        target whose suppressions apply. Writes the comparison files on the MCP host and returns comparison_id; offset > 0
        pages through the stored comparison. Open a finding with get_finding.
        """
        before, storage = api.locate(before_snapshot_id, product)
        after, _ = api.locate(after_snapshot_id, product)
        if before.name != after.name:
            raise ValueError(f"Snapshot {before_snapshot_id} is a {before.name} snapshot and {after_snapshot_id} a {after.name} one: compare snapshots "
                             f"of the same product")
        descriptor = before.descriptor
        options = before.compare_options(api.target(configuration_name, before.name) if configuration_name else None)
        comparison = operations.compare(storage, descriptor, before_snapshot_id, after_snapshot_id, options, reuse=bool(offset))
        selected = filter_findings(comparison.findings, min_severity, DEFAULT_CLASSIFICATIONS if classifications is None else classifications,
                                   categories, location or None, tuple(descriptor.categories))
        hidden = {classification: sum(1 for finding in comparison.findings if finding.classification == classification)
                  for classification in HIDDEN_CLASSIFICATIONS} if classifications is None else {}
        base = {"comparison_id": comparison.id, "verdict": comparison.verdict, "headlines": comparison.summary.get("headlines") or [],
                "counts": comparison.summary.get("counts"), "partial": comparison.partial, "warnings": [truncate(warning, 500) for warning in comparison.warnings],
                "hidden": hidden, "report": comparison.paths.get("report.md"), "product": before.name}
        return findings_page(selected, offset, limit, base)

    @registry.tool(read_only=True)
    def get_finding(comparison_id: str, finding_id: str, product: str = "") -> dict[str, Any]:
        """
        One finding in full: details (changed paths, statistics deltas, counts), hint (likely causes), next_steps (the
        tool calls to investigate, with the captured windows), links of both snapshots, occurrences (grouped findings:
        every location) and the evidence: the fragments of the snapshot files on both sides. comparison_id from compare;
        for a health finding pass the snapshot id.
        """
        found, storage = api.locate(comparison_id, product)
        return finding_output(operations.get_finding(storage, found.descriptor, comparison_id, finding_id))

    @registry.tool(read_only=False, destructive=True, idempotent=True)
    def delete(snapshot_id: str, product: str = "") -> dict[str, Any]:
        """
        Delete a snapshot and the comparisons that used it, e.g. an incomplete snapshot that blocks a new one. Only a few
        snapshots per server are kept anyway (the oldest is deleted when a new one would pass the retention limit).
        """
        return api.delete(snapshot_id, product)
