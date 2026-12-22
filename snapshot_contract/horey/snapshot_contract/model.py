"""
The value types of the snapshot contract: what a provider declares (storage, finding categories and settings, report
profile), what the engine passes to the provider's hooks (phases, areas, preflight checks and results, options) and
the exceptions both sides use. No logic beyond validation and formatting: the engine owns the state.
"""

import dataclasses
from typing import Any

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
