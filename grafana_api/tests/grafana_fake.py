"""
The fake Grafana of the snapshot tests (horey.grafana_api.testing.grafana_fake) and its pytest fixtures.
"""

from typing import Any

import pytest

from horey.grafana_api.testing.grafana_fake import (ALERT_RULES, ANCHOR_MS, CLOUDWATCH, CONTACT_POINTS, DATASOURCES, FOLDERS, INFLUX,  # pylint: disable= unused-import
                                                     K8S_NOT_FOUND, LIBRARY_ELEMENT, NOW, PLUGINS, POLICIES, POSTGRES, SECRETS, URL, FakeClock, FakeGrafana,
                                                     cloudwatch_dashboard, frame, make_api, read, seed, sql_dashboard, status_dashboard, without_timing)

# pylint: disable= missing-function-docstring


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
    from horey.grafana_api.snapshot_storage import SnapshotStorage  # pylint: disable= import-outside-toplevel
    return SnapshotStorage(tmp_path / "snapshots")


def snapshotter(storage: Any, clock: FakeClock, **kwargs: Any) -> Any:
    """A snapshotter of the fake."""
    from horey.grafana_api.snapshot import GrafanaSnapshotter  # pylint: disable= import-outside-toplevel
    return GrafanaSnapshotter(make_api(), storage, configuration_name="grafana_api_configuration.json", clock=clock, **kwargs)
