"""
The preflight checks of the OpenSearch REST snapshot provider on the fake cluster: a healthy cluster passes (routes it
lacks are not_available), the gate's failure modes (credentials, access, network, not OpenSearch, version), every
failing lane check listed with its permission and fix, the profile's fields, the server's time, no secret in the
results, the manifest record. Offline.
"""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from snapshot_support import PROFILE, make_provider

from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.snapshot_preflight import GATE_CHECK
from horey.opensearch_api.testing.opensearch_fake import FORBIDDEN, NOT_FOUND, FakeOpenSearch
from horey.snapshot_contract.model import PreflightResult
from horey.snapshot_contract.testing import FakeClock

# pylint: disable= missing-function-docstring

OPTIONS = OpenSearchSnapshotOptions(profile=PROFILE)


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenSearch:
    return FakeOpenSearch("3.7.0").install(monkeypatch)


def run_checks(options: OpenSearchSnapshotOptions = OPTIONS, stage: str | None = None) -> tuple[dict[str, PreflightResult], dict[str, Any]]:
    provider = make_provider()
    checks = [check for check in provider.preflight_checks(options) if stage is None or check.stage == stage]
    results: dict[str, PreflightResult] = {}
    for check in checks:
        results[check.id] = check.run(SimpleNamespace(options=options, clock=FakeClock(), baseline=None, results=dict(results)))
    return results, {check.id: check for check in checks}


@pytest.mark.unit
def test_a_healthy_cluster_passes(fake: FakeOpenSearch) -> None:
    del fake
    results, checks = run_checks()
    outcomes = {check_id: result.outcome for check_id, result in results.items()}
    assert {check_id for check_id, outcome in outcomes.items() if outcome == "not_available"} == {
        "opensearch.alerting.workflows", "opensearch.ism.snapshot_management"}, "routes the fake lacks do not block"
    assert set(outcomes.values()) == {"passed", "not_available"}
    assert all(check.lane == "rest" for check in checks.values() if check.stage == "lanes")
    assert results["opensearch.data.fields"].data == {"index": "index_horey-odd-1"}
    gate = results[GATE_CHECK].data
    assert gate["cluster"] == {"version": "3.7.0", "distribution": "opensearch", "lucene_version": "10.1.0", "cluster_name": "cluster-horey",
                               "cluster_uuid": "cluster-uuid-horey"}
    assert gate["server_time"] == "2026-12-20T03:07:00+00:00", "the engine's clock check reads it"


@pytest.mark.unit
@pytest.mark.parametrize("failure, message", [
    ((401, {"error": "unauthorized"}), "rejected the credentials of configuration opensearch_api_configuration_horey.json (401)"),
    ((403, FORBIDDEN), "is not allowed in at search.horey.com (403)"),
    ("timeout", "the domain's access policy must admit this host's egress address"),
    ("connection", "Could not connect to OpenSearch at search.horey.com"),
    ("malformed", "did not answer GET / with JSON"),
])
def test_gate_failures(fake: FakeOpenSearch, failure: Any, message: str) -> None:
    fake.permanent_failures[""] = failure
    results, _ = run_checks(stage="gate")
    assert results[GATE_CHECK].outcome == "failed" and message in results[GATE_CHECK].message


@pytest.mark.unit
def test_unsupported_version(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeOpenSearch("3.5.0").install(monkeypatch)
    results, _ = run_checks(stage="gate")
    assert results[GATE_CHECK].outcome == "failed" and "OpenSearch 3.5.0 at search.horey.com is not supported" in results[GATE_CHECK].message
    results, _ = run_checks(OpenSearchSnapshotOptions(profile=PROFILE, allow_unsupported_version=True), stage="gate")
    assert results[GATE_CHECK].outcome == "passed"


@pytest.mark.unit
def test_every_failing_check_is_listed(fake: FakeOpenSearch) -> None:
    for prefix in ("_plugins/_security/api/", "_plugins/_notifications/configs", "_cat/shards"):
        fake.permanent_failures[prefix] = (403, FORBIDDEN)
    fake.permanent_failures["_dashboards/api/status"] = (404, NOT_FOUND)
    results, checks = run_checks()
    failed = sorted(check_id for check_id, result in results.items() if result.outcome == "failed")
    assert failed == ["opensearch.cluster.shards", "opensearch.notifications.configs", "opensearch.security.actiongroups",
                      "opensearch.security.internalusers", "opensearch.security.roles", "opensearch.security.rolesmapping",
                      "opensearch.security.tenants"]
    assert results["opensearch.dashboards.status"].outcome == "not_available"
    roles = checks["opensearch.security.roles"]
    assert roles.permission == "security_rest_api_access, or the endpoint permission restapi:admin/roles"
    assert roles.fix.startswith("Map the user of configuration opensearch_api_configuration_horey.json to a role granting")
    assert results["opensearch.security.roles"].status_code == 403 and results["opensearch.security.roles"].request == "GET _plugins/_security/api/roles"
    messages = json.dumps([result.message for result in results.values()])
    assert "user-horey" not in messages and "password-horey" not in messages and "User [name=user:" in messages, "the user name is masked"


@pytest.mark.unit
@pytest.mark.parametrize("profile_change, message", [
    ({"fingerprint_fields": ["message_horey"]}, "message_horey is text, not aggregatable"),
    ({"job_id_field": "missing_horey"}, "missing_horey is missing, not aggregatable"),
    ({"timestamp_field": "value_horey"}, "timestamp_field value_horey is long, not a date"),
    ({"index_patterns": ["nothing_horey-*"]}, "No index matches nothing_horey-*"),
])
def test_profile_fields(fake: FakeOpenSearch, profile_change: dict, message: str) -> None:
    del fake
    results, _ = run_checks(OpenSearchSnapshotOptions(profile={**PROFILE, **profile_change}))
    assert results["opensearch.data.fields"].outcome == "failed" and message in results["opensearch.data.fields"].message


@pytest.mark.unit
def test_no_profile_no_data_checks(fake: FakeOpenSearch) -> None:
    del fake
    _, checks = run_checks(OpenSearchSnapshotOptions())
    assert not [check_id for check_id in checks if check_id.startswith("opensearch.data.")]


@pytest.mark.unit
def test_preflight_record(fake: FakeOpenSearch) -> None:
    del fake
    results, _ = run_checks()
    record = make_provider().preflight_record(SimpleNamespace(results=results))
    assert record["cluster"]["version"] == "3.7.0" and record["server_time"] == "2026-12-20T03:07:00+00:00"
    assert record["not_available"] == ["opensearch.alerting.workflows", "opensearch.ism.snapshot_management"]
    assert record["outcomes"]["opensearch.security.roles"] == "passed" and record["warnings"] == []
    fields = make_provider().manifest_fields(OPTIONS, None, record)
    assert fields["opensearch"]["version"] == "3.7.0" and fields["opensearch"]["cluster_uuid"] == "cluster-uuid-horey"
