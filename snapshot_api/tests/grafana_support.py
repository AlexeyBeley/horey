"""
Support of the Grafana snapshot tests of horey.snapshot_api: the fake Grafana's fixtures and the names the tests use
(moved from horey.grafana_api's tests in the refactor's step C2), over the engine and the Grafana provider.
"""

import dataclasses
from pathlib import Path
from typing import Any, Callable

import pytest

from horey.grafana_api.snapshot_findings import CATALOG
from horey.grafana_api.snapshot_provider import (FORMAT_VERSION, GRAFANA_DESCRIPTOR, GRAFANA_STORAGE_SETTINGS, TESTED_GRAFANA_VERSIONS,  # pylint: disable= unused-import
                                                 GrafanaSnapshotProvider, SnapshotOptions)
from horey.grafana_api.testing.grafana_fake import (ANCHOR_MS, NOW, SECRETS, URL, FakeGrafana, make_api, read, sql_dashboard,  # pylint: disable= unused-import
                                                     status_dashboard, without_timing)
from horey.infrastructure_api.snapshot_engine import compare as engine_compare
from horey.infrastructure_api.snapshot_engine import findings as engine_findings
from horey.infrastructure_api.snapshot_engine import health as engine_health
from horey.infrastructure_api.snapshot_engine import storage as engine_storage
from horey.infrastructure_api.snapshot_engine.compare import Comparison, SnapshotFormatError  # pylint: disable= unused-import
from horey.infrastructure_api.snapshot_engine.findings import verdict  # pylint: disable= unused-import
from horey.infrastructure_api.snapshot_engine.preflight import PreflightError  # pylint: disable= unused-import
from horey.infrastructure_api.snapshot_engine.runtime import SnapshotClock, Snapshotter, snapshot_from_storage  # pylint: disable= unused-import
from horey.infrastructure_api.snapshot_engine.storage import SNAPSHOT_ID_REGEX, SnapshotLockedError, SnapshotNotFoundError  # pylint: disable= unused-import
from horey.snapshot_api.products import storage_tool_names
from horey.snapshot_contract.model import SnapshotError  # pylint: disable= unused-import
from horey.snapshot_contract.testing import FakeClock  # pylint: disable= unused-import

# pylint: disable= missing-function-docstring

CONFIGURATION = "grafana_api_configuration.json"
# The Grafana storage settings of snapshot_api (its tool names in the messages).
GRAFANA_SETTINGS = dataclasses.replace(GRAFANA_STORAGE_SETTINGS, tool_names=storage_tool_names("grafana"))


def SnapshotStorage(root: str | Path | None = None, retention_limit: int = 3) -> engine_storage.SnapshotStorage:  # pylint: disable= invalid-name
    """The Grafana snapshot storage of snapshot_api."""
    return engine_storage.SnapshotStorage(GRAFANA_SETTINGS, root, retention_limit)


class GrafanaSnapshotter(Snapshotter):
    """The engine's Snapshotter with the Grafana provider."""

    def __init__(self, grafana_api: Any, storage: Any = None, configuration_name: str | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 progress_callback: Callable[[int, int], None] | None = None, clock: Any = None) -> None:
        super().__init__(GrafanaSnapshotProvider(grafana_api, configuration_name), storage or SnapshotStorage(), configuration_name, progress_callback, clock)
        self.grafana_api = grafana_api


class SnapshotComparator(engine_compare.SnapshotComparator):
    """The engine's comparator with the Grafana descriptor."""

    def __init__(self, storage: Any = None) -> None:
        super().__init__(storage or SnapshotStorage(), GRAFANA_DESCRIPTOR)


def health_check(storage: Any, snapshot_id: str, target_version: str | None = None) -> list[Any]:
    """The engine's health check of a Grafana snapshot."""
    return engine_health.health_check(storage, GRAFANA_DESCRIPTOR, snapshot_id, None, target_version)


def filter_findings(findings: list[Any], min_severity: str = "info", classifications: list[str] | None = None, categories: list[str] | None = None,
                    dashboard_uid: str = "") -> list[Any]:
    """The engine's filter, a dashboard as the location."""
    return engine_findings.filter_findings(findings, min_severity, classifications, categories, {"dashboard_uid": dashboard_uid} if dashboard_uid else None,
                                           CATALOG.category_ids)


def snapshotter(storage: Any, clock: FakeClock, **kwargs: Any) -> GrafanaSnapshotter:
    """A snapshotter of the fake."""
    return GrafanaSnapshotter(make_api(), storage, configuration_name=CONFIGURATION, clock=clock, **kwargs)


@pytest.fixture(name="clock")
def fixture_clock() -> FakeClock:
    """A fixed now and a monotonic clock the fake advances."""
    return FakeClock()


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> FakeGrafana:
    """A Grafana 12.2.1 with the fixture dashboards."""
    monkeypatch.setattr("horey.snapshot_contract.timeutil.utc_now", lambda: NOW)
    return FakeGrafana("12.2.1", clock).install(monkeypatch)


@pytest.fixture(name="storage")
def fixture_storage(tmp_path: Any) -> Any:
    """A snapshot storage in a temporary directory."""
    return SnapshotStorage(tmp_path / "snapshots")
