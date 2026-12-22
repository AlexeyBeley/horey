"""
The metadata capture of the OpenSearch REST snapshot provider on the fake cluster: every section's files, the mapping
stored once per hash, not_available routes recorded (never empty), no secret stored, a resumed capture equal to an
uninterrupted one, two captures of an unchanged cluster equal, the request ceiling under real concurrency. Offline.
"""

import json

import pytest
from snapshot_support import PROFILE, ThreadedCaptureContext, capture, make_provider, manifest_of, run

from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.testing.opensearch_fake import NOT_FOUND, FakeOpenSearch
from horey.snapshot_contract.testing import FakeCaptureContext, FakeClock

# pylint: disable= missing-function-docstring

METADATA = OpenSearchSnapshotOptions(profile=PROFILE, include_data=False)


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenSearch:
    return FakeOpenSearch("3.7.0").install(monkeypatch)


@pytest.mark.unit
def test_every_section_is_captured(fake: FakeOpenSearch) -> None:
    del fake
    ctx = capture(make_provider(), METADATA)
    files = set(ctx.files)
    expected = {"cluster/info.json", "cluster/health.json", "cluster/settings.json", "cluster/nodes.json", "cluster/plugins.json", "cluster/shards.json",
                "cluster/allocation.json", "cluster/allocation_explain.json", "cluster/tasks.json", "cluster/nodes_stats.json", "indices/list.json",
                "indices/index_horey-2026.10.json", "indices/index_horey-2026.11.json", "indices/index_horey-2026.12.json", "indices/index_horey-odd-1.json",
                "indices/templates.json", "indices/data_streams.json", "ism/policies.json", "ism/explain.json", "ism/jobs.json", "alerting/monitors.json",
                "alerting/monitors/monitor-horey-1.json", "alerting/alerts.json", "alerting/workflows.json", "alerting/channels.json",
                "security/roles.json", "security/role_mappings.json", "security/internal_users.json", "security/tenants.json",
                "security/action_groups.json", "dashboards/global_tenant/dashboard.json", "dashboards/tenant-horey/index-pattern.json",
                "backups/repositories.json", "backups/snapshots/cs-automated-horey.json"}
    assert expected <= files, sorted(expected - files)
    mappings = [path for path in files if path.startswith("indices/mappings/")]
    assert len(mappings) == 1, "equal mappings are stored once"
    assert ctx.files["indices/index_horey-2026.12.json"]["mapping_hash"] in mappings[0]
    assert ctx.manifest["plan"]["indices"] == ["index_horey-2026.10", "index_horey-2026.11", "index_horey-2026.12", "index_horey-odd-1"]
    assert ctx.manifest["plan"]["tenants"] == ["global_tenant", "tenant-horey"] and len(ctx.manifest["plan"]["monitors"]) == 3
    assert ctx.manifest["opensearch"]["capture_errors"] == [] and "alerting/workflows.json" in ctx.manifest["opensearch"]["not_available"]
    assert ctx.manifest["progress"]["indices"] == {"done": 7, "total": 7, "errors": 0}
    assert not [path for path in files if path.startswith("alerting/dry_runs/")], "dry runs search the data: include_data only"


@pytest.mark.unit
def test_documents_are_normalized(fake: FakeOpenSearch) -> None:
    del fake
    ctx = capture(make_provider(), METADATA)
    assert ctx.files["cluster/info.json"] == {"cluster_name": "cluster-horey", "cluster_uuid": "cluster-uuid-horey", "version": {
        "number": "3.7.0", "distribution": "opensearch", "build_type": "tar", "lucene_version": "10.1.0", "minimum_wire_compatibility_version": "2.19.0"}}
    assert ctx.files["cluster/nodes.json"]["count"] == 3 and "id" not in ctx.files["cluster/nodes.json"]["nodes"][0]
    assert ctx.files["cluster/plugins.json"]["opensearch-alerting"] == {"versions": ["3.7.0"], "nodes": 3}
    assert ctx.files["cluster/shards.json"]["counts"]["UNASSIGNED"] == 2
    index = ctx.files["indices/index_horey-2026.12.json"]
    assert index["aliases"] == ["index_horey-current"] and index["settings"]["index.version.created"] == "3070099"
    assert "index.uuid" not in index["settings"] and "index.creation_date" not in index["settings"]
    assert ctx.files["ism/explain.json"]["indices"]["index_horey-2026.10"]["policy_id"] == "policy-horey-retention"
    assert ctx.files["alerting/monitors.json"]["monitors"]["monitor-horey-1"]["enabled"] is True
    assert "_seq_no" not in ctx.files["alerting/monitors/monitor-horey-1.json"]


@pytest.mark.unit
def test_secrets_are_never_stored(fake: FakeOpenSearch) -> None:
    del fake
    stored = json.dumps(capture(make_provider(), METADATA).files)
    for secret in ("$2y$", "hashhorey", "token-horey", "password-horey"):
        assert secret not in stored, secret
    assert '"host": "hooks.horey.com"' in stored


@pytest.mark.unit
def test_not_available_routes_are_recorded(fake: FakeOpenSearch) -> None:
    fake.permanent_failures["_plugins/_security/api/tenants"] = (404, NOT_FOUND)
    fake.permanent_failures["_dashboards"] = (404, NOT_FOUND)
    ctx = capture(make_provider(), METADATA)
    assert ctx.files["security/tenants.json"]["not_available"] is True
    assert ctx.manifest["plan"]["tenants"] == ["global_tenant"], "without the tenants API: the default tenant"
    assert ctx.files["dashboards/global_tenant/dashboard.json"]["not_available"] is True
    assert {"security/tenants.json", "dashboards/global_tenant/dashboard.json"} <= set(ctx.manifest["opensearch"]["not_available"])


@pytest.mark.unit
def test_failed_requests_are_capture_errors(fake: FakeOpenSearch) -> None:
    fake.permanent_failures["_plugins/_security/api/internalusers"] = (403, {"error": "no permissions"})
    ctx = capture(make_provider(), METADATA)
    assert ctx.files["security/internal_users.json"]["capture_error"]["status_code"] == 403
    assert ctx.manifest["opensearch"]["capture_errors"] == ["security/internal_users.json"]


@pytest.mark.unit
def test_resumed_capture_equals_an_uninterrupted_one(fake: FakeOpenSearch) -> None:
    del fake
    provider = make_provider()
    whole = capture(provider, METADATA)
    ctx = FakeCaptureContext(METADATA, manifest_of(METADATA), provider.configure_client(30, None, FakeClock()), provider, budget_items=3)
    calls = 1
    while not run(provider, ctx):
        ctx.budget_items += 3
        calls += 1
    assert calls > 5 and json.dumps(ctx.files, sort_keys=True) == json.dumps(whole.files, sort_keys=True)
    assert ctx.manifest["plan"] == whole.manifest["plan"]


@pytest.mark.unit
def test_two_captures_of_an_unchanged_cluster_are_equal(fake: FakeOpenSearch) -> None:
    del fake
    provider = make_provider()
    first, second = capture(provider, METADATA), capture(provider, METADATA)
    assert json.dumps(first.files, sort_keys=True) == json.dumps(second.files, sort_keys=True)


@pytest.mark.unit
def test_request_ceiling_under_concurrency(fake: FakeOpenSearch) -> None:
    fake.request_seconds = 0.004
    ctx = capture(make_provider(), METADATA, context_class=ThreadedCaptureContext)
    assert ctx.manifest["opensearch"]["capture_errors"] == []
    assert fake.max_in_flight == 2, "8 workers, at most 2 requests in flight"


@pytest.mark.unit
def test_dashboards_tenants_use_the_tenant_header(fake: FakeOpenSearch) -> None:
    fake.saved_objects["tenant-horey"] = [{"id": "dashboard-horey-2", "type": "dashboard", "attributes": {"title": "Dashboard Horey 2"},
                                           "migrationVersion": {"dashboard": "7.9.3"}, "updated_at": "2026-06-01T00:00:00.000Z"}]
    ctx = capture(make_provider(), METADATA)
    assert [item["id"] for item in ctx.files["dashboards/tenant-horey/dashboard.json"]["saved_objects"]] == ["dashboard-horey-2"]
    assert [item["id"] for item in ctx.files["dashboards/global_tenant/dashboard.json"]["saved_objects"]] == ["dashboard-horey-1"]
