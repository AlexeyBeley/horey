"""
Testing the Grafana snapshot provider against the contract's fakes, without the engine (rule R3): the provider
conformance tests, the phases run through a FakeCaptureContext write the files the engine writes, the compare areas and
health checks through the fake contexts, the error classifier and the preflight check. Offline.
"""

from typing import Any

import pytest
import requests
from grafana_fake import NOW, FakeClock, FakeGrafana, fixture_clock, fixture_fake, fixture_storage, make_api, snapshotter  # pylint: disable= unused-import

from horey.grafana_api.grafana_api import GrafanaAPIError, GrafanaDeadlineError
from horey.grafana_api.snapshot import SnapshotOptions
from horey.grafana_api.snapshot_provider import GRAFANA_DESCRIPTOR, GrafanaErrorClassifier, GrafanaSnapshotProvider
from horey.grafana_api.snapshot_storage import SnapshotStorage
from horey.snapshot_contract.testing import FakeCaptureContext, FakeCompareContext, FakeHealthContext, FakeSnapshotView
from horey.snapshot_contract.testing.conformance import ProviderConformanceTests

# pylint: disable= missing-function-docstring, unused-argument

STEP_FIELDS = {"time_from": "1797732300000", "time_to": "1766217900000", "variables": "{}", "max_data_points": 1000, "interval_ms": 60000,
               "after_evidence": "dashboards/dashboard-horey/data/7.json", "after_snapshot_id": "20261220T050700Z-after-000002",
               "after_path": "dashboards/dashboard-horey/data/7.json", "anchor": "2026-12-20T02:05:00Z"}


class TestGrafanaConformance(ProviderConformanceTests):
    """The contract's checks of the Grafana provider."""

    pytestmark = pytest.mark.unit
    step_fields = STEP_FIELDS

    def make_provider(self) -> Any:
        return GrafanaSnapshotProvider(make_api(), "grafana_api_configuration.json")

    def make_descriptor(self) -> Any:
        return GRAFANA_DESCRIPTOR


def capture_with_fakes(provider: GrafanaSnapshotProvider, clock: FakeClock, options: SnapshotOptions) -> FakeCaptureContext:
    manifest = {"snapshot_id": "20261220T030700Z-fake-000001", "anchor_ms": 1797732300000, "anchor": "2026-12-20T02:05:00Z", "progress": {},
                "server_url": provider.identity().server_url, **provider.manifest_fields(options, None, {"version": "12.2.1"})}
    manifest.pop("warnings")
    ctx = FakeCaptureContext(options, manifest, provider.configure_client(30, None, clock), provider, clock=clock)
    for phase in provider.capture_phases(ctx):
        assert phase.run(ctx), phase.name
    provider.finish_capture(ctx)
    provider.capture_progress(ctx)
    return ctx


@pytest.mark.unit
def test_phases_through_the_fake_context_write_the_engine_files(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    options = SnapshotOptions(anchor="2026-12-20T02:05:00Z", include_live_check=False)
    engine = snapshotter(storage, clock).create("engine", options)
    ctx = capture_with_fakes(GrafanaSnapshotProvider(make_api(), "grafana_api_configuration.json"), clock, options)
    for path in ("server/plugins.json", "datasources/list.json", "folders.json", "dashboards/dashboard-horey-status/model.json",
                 "dashboards/dashboard-horey-status/variables/host.json", "dashboards/dashboard-horey-sql/data/1.json", "alerting/policies.json",
                 "alerting/evaluations/rule-horey-cpu.json"):
        expected = storage.read_json(engine.id, path)
        assert ctx.read(path) == expected or _without_timing(ctx.read(path)) == _without_timing(expected), path
    assert ctx.manifest["counts"] == engine.manifest["counts"] and ctx.manifest["errors"] == engine.manifest["errors"]


def _without_timing(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _without_timing(item) for key, item in value.items() if key != "timing"}
    if isinstance(value, list):
        return [_without_timing(item) for item in value]
    return value


@pytest.mark.unit
def test_compare_and_health_through_the_fake_contexts(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    before = snapshotter(storage, clock).create("before", SnapshotOptions(include_live_check=False))
    fake.plugins = [plugin for plugin in fake.plugins if plugin["id"] != "plugin-horey-panel"]
    clock.wall = NOW.replace(hour=5)
    after = snapshotter(storage, clock).create("after", SnapshotOptions(include_live_check=False), baseline_id=before.id)

    def view(snapshot: Any) -> FakeSnapshotView:
        base = storage.snapshot_path(snapshot.id)
        files = {path.relative_to(base).as_posix(): storage.read_json(snapshot.id, path.relative_to(base).as_posix())
                 for path in base.rglob("*.json") if path.name != "manifest.json" and not path.name.startswith(".")}
        return FakeSnapshotView(snapshot.id, storage.load_manifest(snapshot.id), files)

    ctx = FakeCompareContext(GRAFANA_DESCRIPTOR, view(before), view(after))
    categories = {finding.category for finding in ctx.run_areas()}
    assert {"plugin_removed", "panel_plugin_missing"} <= categories
    health = FakeHealthContext(GRAFANA_DESCRIPTOR, view(before), "13.4.0")
    GRAFANA_DESCRIPTOR.health_checks(health)
    assert {"plugin_incompatible", "datasource_unhealthy"} <= {finding.category for finding in health.findings}


@pytest.mark.unit
def test_error_classifier() -> None:
    classifier = GrafanaErrorClassifier()
    http_503 = GrafanaAPIError(503, "unavailable", "GET", "api/health")
    assert classifier.is_budget_stop(GrafanaDeadlineError("deadline")) and not classifier.is_budget_stop(http_503)
    assert classifier.is_retryable(http_503) and classifier.is_retryable(requests.Timeout()) and not classifier.is_retryable(ValueError("x"))
    wrapped = TimeoutError("retries")
    wrapped.__cause__ = http_503
    assert classifier.unwrap(wrapped) is http_503 and classifier.describe(http_503)["status_code"] == 503


@pytest.mark.unit
def test_preflight_check_failure_message(clock: FakeClock, fake: FakeGrafana) -> None:
    fake.credentials_valid = False
    provider = GrafanaSnapshotProvider(make_api(), "grafana_api_configuration.json")
    [check] = provider.preflight_checks(SnapshotOptions())
    result = check.run(type("Run", (), {"clock": clock})())
    assert result.outcome == "failed" and "rejected the credentials of configuration grafana_api_configuration.json (401)" in result.message
