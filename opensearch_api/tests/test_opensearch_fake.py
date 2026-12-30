"""
Testing the fake OpenSearch cluster itself through the read-only client: the routes, the versions, the deterministic
documents (counts, histograms, terms, min / max, cardinality), monitor dry runs, failure injection, the in-flight
counters and the time travel (upgrade, rollover, late data). Offline.
"""

import threading
from typing import Any

import pytest
import requests

from horey.opensearch_api.opensearch_api import OpensearchAPIError
from horey.opensearch_api.testing.opensearch_fake import (DAY_MS, FINGERPRINT_FIELD, JOB_ID_FIELD, TESTED_OPENSEARCH_VERSIONS, TIMESTAMP_FIELD, FakeOpenSearch,
                                                          make_api)

# pylint: disable= missing-function-docstring

DAY = 1796083200000  # 2026-12-01T00:00:00Z


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenSearch:
    return FakeOpenSearch("3.7.0").install(monkeypatch)


@pytest.mark.unit
@pytest.mark.parametrize("version", TESTED_OPENSEARCH_VERSIONS)
def test_routes(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    FakeOpenSearch(version).install(monkeypatch)
    api = make_api()
    assert api.get("")["version"]["number"] == version
    assert api.get("_cluster/health?level=indices")["indices"]["index_horey-odd-1"]["status"] == "yellow"
    assert api.get("_cluster/health")["unassigned_shards"] == 2
    assert {item["component"] for item in api.get("_cat/plugins?format=json")} >= {"opensearch-alerting", "opensearch-security"}
    assert len(api.get("_nodes")["nodes"]) == 3 and api.get("_nodes/stats")["nodes"]
    assert set(api.get("index_horey-*/_settings")) == {"index_horey-2026.10", "index_horey-2026.11", "index_horey-2026.12", "index_horey-odd-1"}
    assert api.get("index_horey-2026.12/_mapping")["index_horey-2026.12"]["mappings"]["properties"][TIMESTAMP_FIELD] == {"type": "date"}
    assert api.get("_plugins/_ism/policies")["total_policies"] == 1 and api.get("_plugins/_ism/explain/index_horey-*")["total_managed_indices"] == 4
    assert api.get("_plugins/_alerting/monitors/_search", {"size": 1})["hits"]["total"]["value"] == 3
    assert api.get("_plugins/_alerting/monitors/monitor-horey-1")["monitor"]["name"] == "Monitor Horey 1"
    assert api.get("_plugins/_notifications/configs")["total_hits"] == 1 and api.get("_plugins/_security/api/roles")
    assert api.get("_dashboards/api/saved_objects/_find?type=dashboard&per_page=1")["total"] == 1
    assert api.get("_snapshot/cs-automated-horey/_all")["snapshots"][0]["state"] == "SUCCESS"
    with pytest.raises(OpensearchAPIError) as error_info:
        api.get("_plugins/_sm/policies")
    assert error_info.value.status_code == 404


@pytest.mark.unit
def test_documents_are_deterministic_and_exact(fake: FakeOpenSearch) -> None:
    api = make_api()
    index = fake.indices["index_horey-2026.12"]
    day_count = fake.day_count(index, DAY)
    query = {"query": {"range": {TIMESTAMP_FIELD: {"gte": DAY, "lt": DAY + DAY_MS, "format": "epoch_millis"}}}}
    assert api.post("index_horey-2026.12/_count", query)["count"] == day_count
    half = {"query": {"range": {TIMESTAMP_FIELD: {"gte": DAY, "lt": DAY + DAY_MS // 2}}}}
    assert api.post("index_horey-2026.12/_count", half)["count"] in (day_count // 2, day_count // 2 + 1)
    week = {"size": 0, "query": {"range": {TIMESTAMP_FIELD: {"gte": DAY, "lt": DAY + 7 * DAY_MS}}},
            "aggs": {"days": {"date_histogram": {"field": TIMESTAMP_FIELD, "fixed_interval": "1d"}},
                     "values": {"terms": {"field": FINGERPRINT_FIELD, "size": 10}}, "jobs": {"cardinality": {"field": JOB_ID_FIELD}},
                     "first": {"min": {"field": TIMESTAMP_FIELD}}, "last": {"max": {"field": TIMESTAMP_FIELD}}}}
    result = api.post("index_horey-2026.12/_search", week)
    assert [bucket["doc_count"] for bucket in result["aggregations"]["days"]["buckets"]] == [fake.day_count(index, DAY + day * DAY_MS) for day in range(7)]
    assert sum(bucket["doc_count"] for bucket in result["aggregations"]["values"]["buckets"]) == result["hits"]["total"]["value"]
    assert result["aggregations"]["jobs"]["value"] == 7 and result["aggregations"]["first"]["value"] == DAY
    assert result == api.post("index_horey-2026.12/_search", week), "deterministic"
    assert api.post("index_horey-2026.12/_count", {"query": {"range": {TIMESTAMP_FIELD: {"gte": 1798000000000}}}})["count"] == 0, "nothing after now"


@pytest.mark.unit
def test_monitor_dry_run(fake: FakeOpenSearch) -> None:
    result = make_api().send("POST", "_plugins/_alerting/monitors/monitor-horey-1/_execute?dryrun=true&period_end=1797730000000").json()
    assert result["period_end"] == 1797730000000 and result["input_results"]["results"][0]["hits"]["total"]["value"] > 0
    assert next(iter(result["trigger_results"].values()))["triggered"] is True
    assert fake.requests_of("POST", "_plugins/_alerting/monitors/monitor-horey-1/_execute")


@pytest.mark.unit
def test_failure_injection(fake: FakeOpenSearch) -> None:
    api = make_api()
    fake.failures["_plugins/_security/api/roles"] = [(403, {"error": "forbidden horey"})]
    with pytest.raises(OpensearchAPIError) as error_info:
        api.get("_plugins/_security/api/roles")
    assert error_info.value.status_code == 403 and api.get("_plugins/_security/api/roles"), "one failure, then the route answers"
    fake.permanent_failures["_cat/shards"] = "timeout"
    with pytest.raises(requests.Timeout):
        api.get("_cat/shards?format=json")
    fake.permanent_failures["_tasks"] = "malformed"
    with pytest.raises(OpensearchAPIError, match="not JSON"):
        api.get_json("_tasks")
    fake.failures["_cluster/health"] = [(503, {}), (200, {"status": "green", "fake": True})]
    api.sleep = lambda seconds: None
    assert api.get("_cluster/health") == {"status": "green", "fake": True}


@pytest.mark.unit
def test_in_flight_counter(fake: FakeOpenSearch) -> None:
    fake.request_seconds = 0.02
    api = make_api()
    threads = [threading.Thread(target=api.get, args=("_cluster/health",)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert 2 <= fake.max_in_flight <= 4 and fake.in_flight == 0


@pytest.mark.unit
def test_time_travel(fake: FakeOpenSearch) -> None:
    api = make_api()
    before = api.post("index_horey-2026.12/_count", {"query": {"match_all": {}}})["count"]
    fake.late_documents[("index_horey-2026.12", DAY)] = 25
    assert api.post("index_horey-2026.12/_count", {"query": {"match_all": {}}})["count"] == before + 25
    fake.upgrade("3.9.0")
    assert api.get("")["version"]["number"] == "3.9.0" and {item["version"] for item in api.get("_cat/plugins?format=json")} == {"3.9.0"}
    fake.rollover()
    names: Any = set(api.get("index_horey-*/_settings"))
    assert "index_horey-2027.01" in names and "index_horey-2026.10" not in names
