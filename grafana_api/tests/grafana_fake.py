"""
The fake Grafana of the snapshot tests (horey.grafana_api.testing.grafana_fake) and its pytest fixtures.
"""

import pytest

from horey.grafana_api.testing.grafana_fake import (ALERT_RULES, ANCHOR_MS, CLOUDWATCH, CONTACT_POINTS, DATASOURCES, FOLDERS, INFLUX,  # pylint: disable= unused-import
                                                     K8S_NOT_FOUND, LIBRARY_ELEMENT, NOW, PLUGINS, POLICIES, POSTGRES, SECRETS, URL, FakeGrafana,
                                                     cloudwatch_dashboard, frame, make_api, read, seed, sql_dashboard, status_dashboard, without_timing)
from horey.snapshot_contract.testing import FakeClock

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
