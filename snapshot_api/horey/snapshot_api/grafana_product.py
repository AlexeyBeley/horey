"""
The Grafana product of horey.snapshot_api: the Grafana provider (horey.grafana_api.snapshot_provider) bound to a target,
and snapshot_api_grafana_create. horey.grafana_api is imported only when the product is used.

A Grafana target: {"product": "grafana", "name": "target_horey", "providers": {"grafana": {"configuration_name":
"grafana_api_configuration_horey.json"}}}; the manifests record the Grafana configuration name, so a snapshot finds its
target again.
"""

import threading
from typing import Any

from horey.snapshot_api.config import TargetConfigurationError
from horey.snapshot_api.output import snapshot_output
from horey.snapshot_api.products import Product

# The create tool's max_runtime_seconds range and request timeout (the library and CLI default is 60 s).
MCP_MAX_RUNTIME_RANGE = (10, 600)
MCP_REQUEST_TIMEOUT_SECONDS = 30
GRAFANA_PROVIDER_KEYS = ("configuration_name",)


class GrafanaProduct(Product):
    """
    Grafana: one provider, a Grafana API configuration.
    """

    name = "grafana"
    provider_key = "grafana"

    def __init__(self) -> None:
        super().__init__()
        self._apis: dict[str, Any] = {}
        self._lock = threading.Lock()

    def load(self) -> Any:
        """
        The Grafana descriptor.

        :return:
        """

        from horey.grafana_api.snapshot_provider import GRAFANA_DESCRIPTOR  # pylint: disable= import-outside-toplevel
        return GRAFANA_DESCRIPTOR

    def validate_target(self, target: Any) -> None:
        """
        providers.grafana.configuration_name; nothing else.

        :param target:
        :return:
        """

        target.provider("grafana", GRAFANA_PROVIDER_KEYS)
        unknown = [key for key in target.providers if key != "grafana"]
        if unknown or target.profile or target.load:
            raise TargetConfigurationError(f"Target configuration {target.file_name}: a Grafana target has only providers.grafana "
                                           f"(unknown: {unknown + [key for key in ('profile', 'load') if getattr(target, key)]})")

    def grafana_api(self, path: str) -> Any:
        """
        One GrafanaAPI per configuration file (its API negotiation and data sources are cached).

        :param path:
        :return:
        """

        from horey.grafana_api.grafana_api import GrafanaAPI  # pylint: disable= import-outside-toplevel
        from horey.grafana_api.grafana_api_configuration_policy import GrafanaAPIConfigurationPolicy  # pylint: disable= import-outside-toplevel
        with self._lock:
            if path not in self._apis:
                configuration = GrafanaAPIConfigurationPolicy()
                configuration.configuration_file_full_path = path
                configuration.init_from_file()
                self._apis[path] = GrafanaAPI(configuration)
            return self._apis[path]

    def make_provider(self, target: Any, resolver: Any) -> tuple[Any, str]:
        """
        The Grafana provider of a target's Grafana configuration.

        :param target:
        :param resolver:
        :return: (provider, the Grafana configuration name)
        """

        from horey.grafana_api.snapshot_provider import GrafanaSnapshotProvider  # pylint: disable= import-outside-toplevel
        name = target.provider("grafana", GRAFANA_PROVIDER_KEYS)["configuration_name"]
        return GrafanaSnapshotProvider(self.grafana_api(resolver.provider_file(target, "grafana")), name), name

    def register_tools(self, registry: Any, api: Any) -> None:
        """
        snapshot_api_grafana_create.

        :param registry:
        :param api:
        :return:
        """

        product = self

        @registry.tool(name="grafana_create", read_only=False, destructive=True, idempotent=False)
        def grafana_create(label: str, baseline_snapshot_id: str = "", snapshot_id: str = "", dashboard_uids: list[str] | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
                           folder_uids: list[str] | None = None, tags: list[str] | None = None, include_data: bool = True,
                           include_alerting: bool = True, include_live_check: bool = True, store_rows: bool = True, anchor: str = "",
                           max_runtime_seconds: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Snapshot a Grafana instance before and after an upgrade, to find what changed. Never changes Grafana; writes
            files on the MCP host only. Workflow:
            1. Before the upgrade: snapshot_api_grafana_create(label="before-upgrade"). While status is "incomplete", call
               snapshot_api_grafana_create again with the arguments in next_call (the snapshot_id)
               until status is "complete"; each call returns within max_runtime_seconds (10 to 600, default 50) and
               continues where the last one stopped. Then read snapshot_api_health for the problems that exist already
               and the upgrade risks.
            2. Upgrade Grafana.
            3. After the upgrade: snapshot_api_grafana_create(label="after-upgrade",
               baseline_snapshot_id=<the before snapshot id>), again repeated with next_call until complete. It replays
               the before snapshot exactly: the same anchor, windows, query parameters and variable values, plus a live
               check of the last minutes.
            4. snapshot_api_compare(before_snapshot_id, after_snapshot_id): verdict PASS / WARN / FAIL and findings; open
               one with snapshot_api_get_finding.
            Captured: server and build info, feature toggles, plugins, data sources (settings without secrets, health),
            folders, dashboards (models, panels, variables), the data of every panel with queries (fingerprints, rows),
            library panels, alert rules evaluated at the anchor, contact points, policies.
            Scope: all dashboards, or dashboard_uids / folder_uids (subfolders included) / tags (combined with AND). The
            anchor (the end of the windows) defaults to an hour before now, rounded to 5 minutes; anchor: ISO 8601 or
            epoch ms. Snapshots live in a temporary directory: an MCP server restart loses them all, so do not restart
            it between the before and after snapshots. Only 3 snapshots per Grafana server are kept: creating a 4th
            deletes the oldest (never the baseline), deleted_by_retention lists them. A snapshot of the same server that
            is incomplete must be continued (snapshot_id) or deleted (snapshot_api_delete) first. configuration_name: a
            Grafana target from snapshot_api_list_configurations (default: the snapshot's own target, or the only one).
            Returns snapshot_id, status, progress, counts, next_call (when incomplete), deleted_by_retention, the first
            errors, a health summary (counts by severity) when complete, and the path.
            """
            if not isinstance(max_runtime_seconds, int) or not MCP_MAX_RUNTIME_RANGE[0] <= max_runtime_seconds <= MCP_MAX_RUNTIME_RANGE[1]:
                raise ValueError(f"max_runtime_seconds must be between {MCP_MAX_RUNTIME_RANGE[0]} and {MCP_MAX_RUNTIME_RANGE[1]}, got {max_runtime_seconds!r}")
            values = {"dashboard_uids": dashboard_uids or None, "folder_uids": folder_uids or None, "tags": tags or None, "include_data": include_data,
                      "include_alerting": include_alerting, "include_live_check": include_live_check, "store_rows": store_rows, "anchor": anchor or None,
                      "max_runtime_seconds": max_runtime_seconds, "request_timeout_seconds": MCP_REQUEST_TIMEOUT_SECONDS}
            snapshot, storage, target_name = product.create(api, label, values, baseline_snapshot_id, snapshot_id, configuration_name)
            return snapshot_output(snapshot, storage, product.name, target_name)

    @staticmethod
    def cli_arguments(parser: Any) -> None:
        """
        The CLI create options of Grafana.

        :param parser:
        :return:
        """

        parser.add_argument("--dashboard-uid", action="append", dest="dashboard_uids")
        parser.add_argument("--folder-uid", action="append", dest="folder_uids")
        parser.add_argument("--tag", action="append", dest="tags")
        for flag, dest in (("--no-data", "include_data"), ("--no-alerting", "include_alerting"), ("--no-live-check", "include_live_check"),
                           ("--no-rows", "store_rows")):
            parser.add_argument(flag, action="store_false", dest=dest)
        parser.add_argument("--low-impact", action="store_true", help="one request at a time, with a pause")

    @staticmethod
    def cli_options(arguments: Any) -> dict[str, Any]:
        """
        The Grafana options of parsed CLI arguments.

        :param arguments:
        :return:
        """

        values = {key: getattr(arguments, key) for key in ("dashboard_uids", "folder_uids", "tags", "include_data", "include_alerting",
                                                            "include_live_check", "store_rows")}
        if arguments.low_impact:
            values.update({"concurrency": 1, "concurrency_per_datasource": 1, "request_delay_seconds": 0.5})
        return values
