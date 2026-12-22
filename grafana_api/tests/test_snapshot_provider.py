"""
Testing the Grafana snapshot provider against the contract's fakes, without the engine (rule R3): the provider
conformance tests, the phases through a FakeCaptureContext (files, counts, errors, a replay of a baseline), the compare
areas and the health checks through the fake contexts, the error classifier and the preflight check. Offline.
"""

import datetime
from typing import Any

import pytest
import requests
from grafana_fake import NOW, FakeClock, FakeGrafana, fixture_clock, fixture_fake, make_api  # pylint: disable= unused-import

from horey.grafana_api.grafana_api import GrafanaAPIError, GrafanaDeadlineError
from horey.grafana_api.snapshot_provider import GRAFANA_DESCRIPTOR, GrafanaErrorClassifier, GrafanaSnapshotProvider, SnapshotOptions
from horey.snapshot_contract.testing import FakeCaptureContext, FakeCompareContext, FakeHealthContext, FakeSnapshotView
from horey.snapshot_contract.testing.conformance import ProviderConformanceTests
from horey.snapshot_contract.timeutil import to_unix_milliseconds

# pylint: disable= missing-function-docstring, unused-argument

CONFIGURATION = "grafana_api_configuration.json"
ANCHOR = "2026-12-20T02:05:00Z"
STEP_FIELDS = {"time_from": "1797710700000", "time_to": "1797732300000", "variables": "{}", "max_data_points": 1000, "interval_ms": 60000,
               "after_evidence": "dashboards/dashboard-horey/data/7.json", "after_snapshot_id": "20261220T050700Z-after-000002",
               "after_path": "dashboards/dashboard-horey/data/7.json", "anchor": ANCHOR}


class TestGrafanaConformance(ProviderConformanceTests):
    """The contract's checks of the Grafana provider."""

    pytestmark = pytest.mark.unit
    step_fields = STEP_FIELDS

    def make_provider(self) -> Any:
        return GrafanaSnapshotProvider(make_api(), CONFIGURATION)

    def make_descriptor(self) -> Any:
        return GRAFANA_DESCRIPTOR


def capture(clock: FakeClock, options: SnapshotOptions, snapshot_id: str, baseline: FakeCaptureContext | None = None) -> FakeCaptureContext:
    provider = GrafanaSnapshotProvider(make_api(), CONFIGURATION)
    manifest = {"snapshot_id": snapshot_id, "anchor_ms": to_unix_milliseconds(ANCHOR), "anchor": ANCHOR, "progress": {}, "created": "2026-12-20T03:07:00Z",
                "server_url": provider.identity().server_url, "status": "complete",
                **provider.manifest_fields(options, baseline.manifest if baseline else None, {"version": "12.2.1"})}
    manifest.pop("warnings")
    if baseline is not None:
        manifest["baseline_snapshot_id"] = baseline.snapshot_id
    ctx = FakeCaptureContext(options, manifest, provider.configure_client(30, None, clock), provider, clock=clock,
                             baseline=baseline.manifest if baseline else None, baseline_files=baseline.files if baseline else None)
    for phase in provider.capture_phases(ctx):
        assert phase.run(ctx), phase.name
    provider.finish_capture(ctx)
    provider.capture_progress(ctx)
    return ctx


def view(ctx: FakeCaptureContext) -> FakeSnapshotView:
    return FakeSnapshotView(ctx.snapshot_id, ctx.manifest, ctx.files)


@pytest.mark.unit
def test_phases_through_the_fake_context(clock: FakeClock, fake: FakeGrafana) -> None:
    ctx = capture(clock, SnapshotOptions(anchor=ANCHOR, include_live_check=False), "20261220T030700Z-before-000001")
    assert ctx.manifest["counts"]["dashboards"] == 3 and ctx.manifest["counts"]["alert_rules"] == 2
    assert ctx.manifest["errors"]["query_error"] >= 1 and ctx.manifest["grafana"]["version"] == "12.2.1"
    assert [plugin["id"] for plugin in ctx.read("server/plugins.json")["plugins"]][:2] == ["cloudwatch", "elasticsearch"]
    data = ctx.read("dashboards/dashboard-horey-sql/data/1.json")
    assert data["results"]["A"]["status"] == "error" and data["results"]["B"]["status"] == "ok" and data["window"]["to"] == to_unix_milliseconds(ANCHOR)
    assert "token-horey" not in str(ctx.files) and "password-horey" not in str(ctx.files), "sanitized"
    assert ctx.manifest["progress"]["panels"]["done"] == ctx.manifest["progress"]["panels"]["total"]


@pytest.mark.unit
def test_compare_and_health_through_the_fake_contexts(clock: FakeClock, fake: FakeGrafana) -> None:
    options = SnapshotOptions(anchor=ANCHOR, include_live_check=False)
    before = capture(clock, options, "20261220T030700Z-before-000001")
    fake.plugins = [plugin for plugin in fake.plugins if plugin["id"] != "plugin-horey-panel"]
    clock.wall = NOW + datetime.timedelta(hours=2)
    after = capture(clock, options, "20261220T050700Z-after-000002", baseline=before)
    assert after.read("dashboards/dashboard-horey-status/data/2.json")["window_source"] == "baseline", "the replay takes the baseline's windows"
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
    provider = GrafanaSnapshotProvider(make_api(), CONFIGURATION)
    [check] = provider.preflight_checks(SnapshotOptions())
    result = check.run(type("Run", (), {"clock": clock})())
    assert result.outcome == "failed" and "rejected the credentials of configuration grafana_api_configuration.json (401)" in result.message
