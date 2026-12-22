"""
The value types of the snapshot contract: what a provider declares (storage, finding categories and settings, report
profile), what the engine passes to the provider's hooks (phases, areas, preflight checks and results, options) and
the exceptions both sides use. No logic beyond validation and formatting: the engine owns the state.
"""

import dataclasses
from typing import Any, Callable

SEVERITIES = ("critical", "major", "minor", "info")
CLASSIFICATIONS = ("regression", "unknown", "environment_change", "expected_upgrade_change", "pre_existing", "improvement", "current_state")
# The classifications that make a verdict FAIL (critical) or WARN (major).
PROBLEM_CLASSIFICATIONS = frozenset({"regression", "unknown"})
DEFAULT_RETENTION_LIMIT = 3
# The tool names storage messages point to (list them, continue one, read its status, compare, delete one).
DEFAULT_TOOL_NAMES: tuple[tuple[str, str], ...] = (("list", "snapshot_list"), ("create", "snapshot_create"), ("status", "snapshot_status"),
                                                   ("compare", "snapshot_compare"), ("delete", "snapshot_delete"))


@dataclasses.dataclass(frozen=True)
class StorageSettings:
    """
    Where a product's snapshots live and how the storage talks about them.

    product: the storage directory name (and the product name of storage messages), e.g. "grafana_api".
    environment_variable: overrides the storage root, e.g. "HOREY_GRAFANA_SNAPSHOTS_DIR".
    version_block, version_field: where a manifest keeps the product version (manifest[version_block][version_field]);
        listings and summaries show it as "<version_block>_version".
    default_directory: the root when neither a root nor the environment variable is given; None - the engine's default,
        <system temp>/horey_mcp/<product>/snapshots.
    retention_limit: snapshots kept per server (server key), incomplete ones included.
    server_label: messages, e.g. "Grafana server".
    tool_names: (key, tool name) pairs for the messages: list, create, status, compare, delete.
    """

    product: str
    environment_variable: str
    version_block: str
    version_field: str = "version"
    default_directory: str | None = None
    retention_limit: int = DEFAULT_RETENTION_LIMIT
    server_label: str = "server"
    tool_names: tuple[tuple[str, str], ...] = DEFAULT_TOOL_NAMES

    def tool(self, key: str) -> str:
        """
        The tool name messages use for an action.

        :param key: list, create, status, compare or delete
        :return:
        """

        return dict(self.tool_names).get(key) or dict(DEFAULT_TOOL_NAMES)[key]

    @property
    def version_key(self) -> str:
        """
        The key of the product version in listings and summaries, e.g. "grafana_version".

        :return:
        """

        return f"{self.version_block}_version"

    def product_version(self, manifest: dict[str, Any]) -> Any:
        """
        The product version a manifest records.

        :param manifest:
        :return:
        """

        block = manifest.get(self.version_block)
        return block.get(self.version_field) if isinstance(block, dict) else None


def downgrade(severity: str) -> str:
    """
    One severity level lower: critical -> major -> minor -> info.

    :param severity:
    :return:
    """

    index = SEVERITIES.index(severity) if severity in SEVERITIES else len(SEVERITIES) - 1
    return SEVERITIES[min(index + 1, len(SEVERITIES) - 1)]


@dataclasses.dataclass(frozen=True)
class FindingCategory:
    """
    A finding category: its defaults and what changes them. The provider's table of categories drives the engine: a new
    category or a changed severity needs no engine change.

    severity, classification: the defaults (SEVERITIES, CLASSIFICATIONS).
    title: a format template over the location, the display fields and message / before / after; missing fields show "?".
    hint: likely causes.
    next_steps: format templates of tool calls; a step is offered only when all its fields are known.
    conditions: (name, severity or None, classification or None), applied in this order when the name holds.
    data: a data finding (the classification rules of data apply to it, e.g. a panel's query results).
    """

    severity: str
    classification: str
    title: str
    hint: str = ""
    next_steps: tuple[str, ...] = ()
    conditions: tuple[tuple[str, str | None, str | None], ...] = ()
    data: bool = False


def _no_display_fields(location: dict[str, Any]) -> dict[str, Any]:
    """
    Default FindingSettings.display_fields: none.

    :param location:
    :return:
    """

    del location
    return {}


def _no_sort_key(location: dict[str, Any]) -> tuple[Any, ...]:
    """
    Default FindingSettings.location_sort_key: none.

    :param location:
    :return:
    """

    del location
    return ()


@dataclasses.dataclass(frozen=True)
class FindingSettings:
    """
    How a product's findings are located, identified, titled, linked and ordered.

    location_keys: the location keys a finding keeps (others are dropped), in order.
    location_id_keys: the location keys that identify a finding: with the category and the masked message they make its
        id, so the same problem gets the same id in later comparisons (titles are left out: they can change).
    url_key, urls_key: the serialized names of Finding.url and Finding.urls, e.g. "grafana_url", "grafana_urls".
    display_fields: location -> extra title fields, e.g. {"dashboard": <its title or uid>}.
    location_sort_key: location -> the order of findings after severity and classification.
    """

    location_keys: tuple[str, ...]
    location_id_keys: tuple[str, ...]
    url_key: str = "url"
    urls_key: str = "urls"
    display_fields: Callable[[dict[str, Any]], dict[str, Any]] = _no_display_fields
    location_sort_key: Callable[[dict[str, Any]], tuple[Any, ...]] = _no_sort_key


def _default_comparison_sides(summary: dict[str, Any]) -> list[str]:
    """
    Default ReportProfile.comparison_sides: the snapshot ids and creation times.

    :param summary: a comparison summary
    :return: Markdown lines
    """

    inputs = summary.get("inputs") or {}
    before, after = inputs.get("before") or {}, inputs.get("after") or {}
    return [f"Before: `{before.get('snapshot_id')}` ({before.get('created')}). After: `{after.get('snapshot_id')}` ({after.get('created')}).", ""]


def _default_health_header(manifest: dict[str, Any]) -> list[str]:
    """
    Default ReportProfile.health_header: label, anchor and status.

    :param manifest:
    :return: Markdown lines
    """

    return [f"Label `{manifest.get('label')}`, anchor {manifest.get('anchor')}, status {manifest.get('status')}.", ""]


@dataclasses.dataclass(frozen=True)
class ReportProfile:
    """
    The product's parts of the human readable reports.

    title: the product name of the report titles, e.g. "Grafana".
    upgrade_risk_categories: health findings listed as upgrade risks instead of problems that exist now.
    headline: finding -> a one-line sentence for some categories (None - the finding's title); None - titles only.
    always_headline_categories: categories that always make a headline (e.g. the product version change).
    comparison_sides: comparison summary -> the Markdown lines describing the before and after snapshots.
    health_header: manifest -> the Markdown lines describing the snapshot under the health report's title.
    link_text: the text of a finding's link.
    occurrence_keys: the location keys shown per occurrence of a grouped finding.
    """

    title: str = "Product"
    upgrade_risk_categories: tuple[str, ...] = ()
    headline: Callable[[Any], str | None] | None = None
    always_headline_categories: tuple[str, ...] = ()
    comparison_sides: Callable[[dict[str, Any]], list[str]] = _default_comparison_sides
    health_header: Callable[[dict[str, Any]], list[str]] = _default_health_header
    link_text: str = "open"
    occurrence_keys: tuple[str, ...] = ()
