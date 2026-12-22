"""
Deterministic snapshots of a Grafana instance, to tell after an upgrade whether anything users rely on changed:
dashboards, panels, variables, the data panels return, data sources, plugins and alerting. Grafana is never changed:
only GET requests, and POST to /api/ds/query and the alert rule evaluation.

The snapshot engine (horey.infrastructure_api.snapshot_engine) runs the Grafana provider (snapshot_provider): this
module keeps the GrafanaSnapshotter entry point and the old names until the refactor's step C2.

    snapshotter = GrafanaSnapshotter(grafana_api, SnapshotStorage())
    before = snapshotter.create("before-upgrade")
    ... upgrade Grafana ...
    after = snapshotter.create("after-upgrade", baseline_id=before.id)
    comparison = SnapshotComparator(snapshotter.storage).compare(before.id, after.id)

Command line: python -m horey.grafana_api.snapshot --help (see snapshot_cli).

TEMP: imports the engine while the snapshot code moves (allowed by tests/test_snapshot_boundaries.py).
"""

from typing import Callable

from horey.infrastructure_api.snapshot_engine.preflight import PreflightError  # pylint: disable= unused-import
from horey.infrastructure_api.snapshot_engine.runtime import (DEADLINE_MARGIN_SECONDS, PROGRESS_LOG_EVERY, RETRY_BASE_SECONDS,  # pylint: disable= unused-import
                                                             RETRY_MAX_BACKOFF_SECONDS, STATUS_COMPLETE, STATUS_FAILED, STATUS_INCOMPLETE, STATUS_RUNNING,
                                                             TIMEOUT_SHARE_OF_RUNTIME, Snapshot, SnapshotClock, Snapshotter, label_slug, logger,
                                                             server_identity, snapshot_from_storage)
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.snapshot_provider import (ALERTING_FILES, FORMAT_VERSION, MAX_ERROR_LIST, MIN_GRAFANA_VERSION,  # pylint: disable= unused-import
                                                 NO_OPTIONS_VARIABLE_TYPES, REQUIRED_PERMISSIONS, RETRY_STATUS_CODES, SERVER_FILES,
                                                 TESTED_GRAFANA_VERSIONS, GrafanaSnapshotProvider, SnapshotOptions, error_info, parse_version)
from horey.grafana_api.snapshot_storage import SnapshotStorage
from horey.snapshot_contract.model import SnapshotError  # pylint: disable= unused-import

MCP_MAX_RUNTIME_RANGE = (10, 600)


class GrafanaSnapshotter(Snapshotter):
    """
    Creates and continues snapshots of one Grafana (one configuration, one namespace): the engine's Snapshotter with the
    Grafana provider.
    """

    def __init__(self, grafana_api: GrafanaAPI, storage: SnapshotStorage | None = None, configuration_name: str | None = None,
                 progress_callback: Callable[[int, int], None] | None = None, clock: SnapshotClock | None = None) -> None:
        """
        :param grafana_api: the HTTP client; it is copied per call, never changed.
        :param storage: default SnapshotStorage(): the temporary directory.
        :param configuration_name: recorded in the manifest (the file name, never credentials)
        :param progress_callback: called with (items done, items known) as items finish
        :param clock: time source, for tests
        """

        super().__init__(GrafanaSnapshotProvider(grafana_api, configuration_name), storage or SnapshotStorage(), configuration_name, progress_callback, clock)
        self.grafana_api = grafana_api


if __name__ == "__main__":
    from horey.grafana_api.snapshot_cli import main  # pylint: disable= import-outside-toplevel

    raise SystemExit(main())
