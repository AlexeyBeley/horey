"""
Where the Grafana snapshots and comparisons live: by default <system temp>/horey_mcp/grafana_api/snapshots, or
HOREY_GRAFANA_SNAPSHOTS_DIR. The storage itself moved to the snapshot engine (horey.infrastructure_api.snapshot_engine
.storage); this module keeps the Grafana settings and the old names until the refactor's step C2.

TEMP: imports the engine while the snapshot code moves (allowed by tests/test_snapshot_boundaries.py).
"""

from pathlib import Path

from horey.infrastructure_api.snapshot_engine import storage as engine_storage
from horey.infrastructure_api.snapshot_engine.storage import (COMPARISON_ID_REGEX, COMPARISONS_DIR_NAME, DIRECTORY_MODE, FILE_MODE,  # pylint: disable= unused-import
                                                             MANIFEST_FILE_NAME, MARKER_FILE_NAME, SAFE_NAME_REGEX, SNAPSHOT_ID_REGEX,
                                                             SNAPSHOT_LOCK_FILE_NAME, STORAGE_LOCK_FILE_NAME, STORAGE_LOCK_WAIT_SECONDS,
                                                             SnapshotIntegrityError, SnapshotLockedError, SnapshotNotFoundError,
                                                             check_relative_path, dumps, logger, safe_name, utc_now_iso)
from horey.snapshot_contract.model import StorageSettings

ROOT_ENVIRONMENT_VARIABLE = "HOREY_GRAFANA_SNAPSHOTS_DIR"
# At most this many snapshots per Grafana server (server key), incomplete ones included.
RETENTION_LIMIT = 3
GRAFANA_STORAGE_SETTINGS = StorageSettings(product="grafana_api", environment_variable=ROOT_ENVIRONMENT_VARIABLE, version_block="grafana",
                                           version_field="version", retention_limit=RETENTION_LIMIT, server_label="Grafana server")
DEFAULT_ROOT = engine_storage.default_root(GRAFANA_STORAGE_SETTINGS)


class SnapshotStorage(engine_storage.SnapshotStorage):
    """
    The Grafana snapshot storage: the engine's storage with the Grafana settings.
    """

    def __init__(self, root: str | Path | None = None, retention_limit: int = RETENTION_LIMIT) -> None:
        super().__init__(GRAFANA_STORAGE_SETTINGS, root, retention_limit)
