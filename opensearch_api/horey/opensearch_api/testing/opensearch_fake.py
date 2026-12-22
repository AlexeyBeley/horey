"""
A fake OpenSearch cluster for the snapshot tests (of horey.opensearch_api and horey.snapshot_api): an in-memory cluster
state answering the requests OpensearchAPI sends - cluster, nodes, indices (settings, mappings, stats, aliases,
templates, data streams), ISM and jobs, alerting (monitors, dry runs, alerts, workflows), notifications, security,
Dashboards saved objects, snapshots - and searches over deterministic documents: every index holds documents per day,
spread evenly over the day, so counts, date histograms, terms, min / max and cardinality are exact and two captures of
the same state are identical. Placeholders only; no pytest import (the tests patch with their monkeypatch).

    fake = FakeOpenSearch("3.7.0").install(monkeypatch)
    ... capture ...
    fake.upgrade("3.9.0")          # versions and plugins change, as after an upgrade
    fake.failures["_plugins/_security/api/roles"] = [(403, FORBIDDEN)]

State attributes change the cluster between captures (indices, monitors, channels, roles, settings, health); failures
inject per-route errors (status, "timeout", "connection", "malformed"); max_in_flight proves request ceilings.
"""

import copy
import datetime
import hashlib
import json
import re
import threading
import time
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import parse_qs, unquote, urlsplit

import requests

# pylint: disable= missing-function-docstring, too-many-lines

URL = "https://search.horey.com"
TESTED_OPENSEARCH_VERSIONS = ("3.7.0", "3.9.0")
DAY_MS = 86400000
NOW = datetime.datetime(2026, 12, 20, 3, 7, 0, tzinfo=datetime.timezone.utc)
TIMESTAMP_FIELD = "timestamp_horey"
FINGERPRINT_FIELD = "field_horey"
JOB_ID_FIELD = "job_id_horey"
FORBIDDEN = {"error": {"root_cause": [{"type": "security_exception", "reason": "no permissions for [cluster:monitor/horey] and User [name=user-horey]"}],
                       "type": "security_exception", "reason": "no permissions"}, "status": 403}
NOT_FOUND = {"error": {"root_cause": [{"type": "resource_not_found_exception", "reason": "not found"}], "type": "resource_not_found_exception"}, "status": 404}
PLUGINS = ("opensearch-alerting", "opensearch-index-management", "opensearch-job-scheduler", "opensearch-notifications", "opensearch-security",
           "opensearch-sql")
FINGERPRINT_VALUES = ("value-horey-a", "value-horey-b", "value-horey-c", "value-horey-d")


def seed(*parts: Any) -> int:
    """
    A stable number from the parts.
    """

    return int(hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:8], 16)


def flatten(value: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """
    Nested settings as OpenSearch's flat_settings: {"index.number_of_shards": "2"}.
    """

    ret: dict[str, Any] = {}
    for key, item in value.items():
        name = f"{prefix}{key}"
        if isinstance(item, dict) and item:
            ret.update(flatten(item, f"{name}."))
        else:
            ret[name] = item
    return ret


def epoch_ms(value: datetime.datetime) -> int:
    return round(value.timestamp() * 1000)


def month_start(year: int, month: int) -> datetime.datetime:
    return datetime.datetime(year, month, 1, tzinfo=datetime.timezone.utc)


def monthly_index(name_prefix: str, year: int, month: int, created_version: str) -> dict[str, Any]:
    """
    A monthly index: its days, settings, mapping, aliases.
    """

    start = month_start(year, month)
    end = month_start(year + (month // 12), month % 12 + 1)
    name = f"{name_prefix}-{year:04d}.{month:02d}"
    return {"name": name, "start_ms": epoch_ms(start), "end_ms": epoch_ms(end), "status": "open", "health": "green", "shards": 2, "replicas": 1,
            "uuid": f"uuid-{seed(name) % 10 ** 8:08d}", "creation_date": str(epoch_ms(start)), "version_created": created_version,
            "settings": {"refresh_interval": "30s", "codec": "best_compression", "plugins.index_state_management.policy_id": "policy-horey-retention"},
            "mapping": {"properties": {TIMESTAMP_FIELD: {"type": "date"}, FINGERPRINT_FIELD: {"type": "keyword"}, JOB_ID_FIELD: {"type": "keyword"},
                                       "message_horey": {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 256}}},
                                       "value_horey": {"type": "long"}}},
            "aliases": {f"{name_prefix}-current": {}} if (year, month) == (NOW.year, NOW.month) else {}, "ism_failed": False}


class FakeOpenSearch:  # pylint: disable= too-many-instance-attributes, too-many-public-methods
    """
    The fake cluster. Attributes are the state; change them between captures.
    """

    def __init__(self, version: str = "3.7.0", clock: Any = None, now: datetime.datetime = NOW) -> None:
        self.version = version
        self.now = now
        self.clock = clock
        self.cluster_name = "cluster-horey"
        self.cluster_uuid = "cluster-uuid-horey"
        self.cluster_status = "green"
        self.nodes = [{"id": f"node-id-horey-{index}", "name": f"node-horey-{index}", "ip": f"10.0.0.{index}", "roles": ["data", "ingest", "cluster_manager"]}
                      for index in (1, 2, 3)]
        self.plugins = {name: version for name in PLUGINS}
        self.settings = {"persistent": {"cluster": {"routing": {"allocation": {"disk": {"watermark": {"low": "85%", "high": "90%"}}}}}},
                         "transient": {}}
        self.indices = {index["name"]: index for index in (monthly_index("index_horey", 2026, month, "3070099") for month in (10, 11, 12))}
        self.indices["index_horey-odd-1"] = {**monthly_index("index_horey-odd", 2026, 11, "3070099"), "name": "index_horey-odd-1", "health": "yellow"}
        self.templates = {"template-horey": {"index_patterns": ["index_horey-*"], "priority": 100, "composed_of": ["component-horey"],
                                             "template": {"settings": {"number_of_shards": 2}}}}
        self.component_templates = {"component-horey": {"template": {"mappings": {"properties": {TIMESTAMP_FIELD: {"type": "date"}}}}}}
        self.legacy_templates: dict[str, Any] = {}
        self.data_streams: list[dict[str, Any]] = []
        self.ism_policies = {"policy-horey-retention": {"policy_id": "policy-horey-retention", "description": "retention horey", "default_state": "hot",
                                                        "states": [{"name": "hot", "actions": [], "transitions": [{"state_name": "delete",
                                                                                                                    "conditions": {"min_index_age": "90d"}}]},
                                                                   {"name": "delete", "actions": [{"delete": {}}], "transitions": []}],
                                                        "ism_template": [{"index_patterns": ["index_horey-*"], "priority": 100}],
                                                        "last_updated_time": 1767225600000, "schema_version": 21}}
        self.rollups: list[dict[str, Any]] = []
        self.transforms: list[dict[str, Any]] = []
        self.sm_policies: list[dict[str, Any]] = []
        self.monitors = {f"monitor-horey-{index}": self.make_monitor(f"monitor-horey-{index}", f"Monitor Horey {index}", f'{FINGERPRINT_FIELD}:"{value}"')
                         for index, value in enumerate(FINGERPRINT_VALUES[:3], start=1)}
        self.workflows: dict[str, Any] = {}
        self.alerts = [{"id": "alert-horey-1", "monitor_id": "monitor-horey-1", "monitor_name": "Monitor Horey 1", "state": "ACTIVE", "severity": "1",
                        "start_time": 1797730000000}]
        self.channels = {"channel-horey-1": {"name": "Channel Horey", "config_type": "slack", "is_enabled": True,
                                             "slack": {"url": "https://hooks.horey.com/services/token-horey"}}}
        self.roles = {"role-horey-read": {"reserved": False, "cluster_permissions": ["cluster_monitor"],
                                          "index_permissions": [{"index_patterns": ["index_horey-*"], "allowed_actions": ["read"]}], "tenant_permissions": []}}
        self.role_mappings = {"role-horey-read": {"reserved": False, "users": ["user-horey"], "backend_roles": [], "hosts": []}}
        self.internal_users = {"user-horey": {"hash": "$2y$12$hashhoreyhashhoreyhashhorey", "reserved": False, "backend_roles": ["backend-horey"],
                                              "attributes": {"team": "horey"}, "description": "user horey"}}
        self.tenants = {"global_tenant": {"reserved": True, "description": "Global tenant"}, "tenant-horey": {"reserved": False, "description": "horey"}}
        self.action_groups = {"action-group-horey": {"reserved": False, "allowed_actions": ["indices:data/read/*"], "type": "index"}}
        self.saved_objects = {"global_tenant": [{"id": "dashboard-horey-1", "type": "dashboard", "attributes": {"title": "Dashboard Horey"},
                                                 "migrationVersion": {"dashboard": "7.9.3"}, "updated_at": "2026-06-01T00:00:00.000Z"},
                                                {"id": "index-pattern-horey", "type": "index-pattern", "attributes": {"title": "index_horey-*"},
                                                 "migrationVersion": {"index-pattern": "7.6.0"}, "updated_at": "2026-06-01T00:00:00.000Z"}]}
        self.repositories = {"cs-automated-horey": {"type": "s3", "settings": {"bucket": "bucket-horey"}}}
        self.snapshots = [{"snapshot": "automated-horey-2026-12-20", "state": "SUCCESS", "start_time_in_millis": 1797723000000,
                           "end_time_in_millis": 1797723600000, "indices": ["index_horey-2026.12"]}]
        self.pending_tasks: list[dict[str, Any]] = []
        self.tasks: list[dict[str, Any]] = []
        self.late_documents: dict[tuple[str, int], int] = {}
        self.took_ms = 5
        self.search_queue = 0
        self.request_seconds = 0.0
        self.failures: dict[str, list[Any]] = {}
        self.permanent_failures: dict[str, Any] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.queries: list[tuple[str, str, dict[str, str]]] = []
        self.lock = threading.Lock()
        self.in_flight = 0
        self.max_in_flight = 0
        self.authinfo = {"user_name": "user-horey", "backend_roles": ["backend-horey"], "roles": ["role-horey-read"], "tenants": {"global_tenant": True}}

    @staticmethod
    def make_monitor(monitor_id: str, name: str, query: str) -> dict[str, Any]:
        return {"id": monitor_id, "type": "monitor", "monitor_type": "query_level_monitor", "name": name, "enabled": True,
                "schedule": {"period": {"interval": 5, "unit": "MINUTES"}}, "last_update_time": 1767225600000,
                "inputs": [{"search": {"indices": ["index_horey-*"], "query": {"size": 0, "query": {"bool": {"filter": [
                    {"range": {TIMESTAMP_FIELD: {"gte": "{{period_end}}||-5m", "lte": "{{period_end}}", "format": "epoch_millis"}}},
                    {"query_string": {"query": query}}]}}}}}],
                "triggers": [{"query_level_trigger": {"id": f"trigger-{monitor_id}", "name": f"Trigger {name}", "severity": "1",
                                                      "condition": {"script": {"source": "ctx.results[0].hits.total.value > 0", "lang": "painless"}},
                                                      "actions": [{"name": "action-horey", "destination_id": "channel-horey-1"}]}}]}

    # Time travel.

    def upgrade(self, version: str) -> None:
        """
        The cluster after an engine upgrade: the version and the bundled plugins change, the nodes are new.
        """

        self.version = version
        self.plugins = {name: version for name in self.plugins}
        self.nodes = [{**node, "id": node["id"].replace("node-id", "node-id-new")} for node in self.nodes]

    def rollover(self) -> None:
        """
        A month later: a new monthly index, the oldest deleted by ISM retention.
        """

        names = sorted(name for name in self.indices if re.fullmatch(r"index_horey-\d{4}\.\d{2}", name))
        year, month = (int(part) for part in names[-1].split("-")[1].split("."))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        new = monthly_index("index_horey", year, month, self.version.replace(".", "0") + "99")
        self.indices[new["name"]] = new
        del self.indices[names[0]]

    # Patching.

    def install(self, monkeypatch: Any) -> "FakeOpenSearch":
        """
        Patch requests in horey.opensearch_api.opensearch_api.
        """

        for method in ("get", "post", "put", "patch", "delete"):
            monkeypatch.setattr(f"horey.opensearch_api.opensearch_api.requests.{method}", lambda url, method=method, **kwargs: self.request(method.upper(), url, kwargs))
        return self

    def requests_of(self, method: str, prefix: str = "") -> list[tuple[str, str, Any]]:
        return [call for call in self.calls if call[0] == method and call[1].startswith(prefix)]

    def request(self, method: str, url: str, kwargs: dict[str, Any]) -> MagicMock:
        parts = urlsplit(url)
        path = unquote(parts.path).lstrip("/")
        query = {key: values[-1] for key, values in parse_qs(parts.query).items()}
        if (kwargs.get("headers") or {}).get("securitytenant"):
            query["tenant"] = kwargs["headers"]["securitytenant"]
        body = kwargs.get("json")
        if body is None and kwargs.get("data"):
            body = json.loads(kwargs["data"])
        with self.lock:
            self.calls.append((method, path, copy.deepcopy(body)))
            self.queries.append((method, path, dict(query)))
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.request_seconds:
                time.sleep(self.request_seconds)
            if self.clock is not None:
                self.clock.sleep(0.01)
            failure = self.failure_of(path)
            if failure is not None:
                return self.fail(failure)
            status, payload = self.route(method, path, query, body or {})
            return self.reply(status, payload)
        finally:
            with self.lock:
                self.in_flight -= 1

    def failure_of(self, path: str) -> Any:
        with self.lock:
            for prefix, queue in self.failures.items():
                if path.startswith(prefix) and queue:
                    return queue.pop(0)
        for prefix, failure in self.permanent_failures.items():
            if path.startswith(prefix):
                return failure
        return None

    def fail(self, failure: Any) -> MagicMock:
        if failure == "timeout":
            raise requests.Timeout("read timed out")
        if failure == "connection":
            raise requests.ConnectionError("connection refused")
        if failure == "malformed":
            response = self.reply(200, {})
            response.json.side_effect = ValueError("Expecting value")
            response.text = "<html>malformed horey</html>"
            return response
        status, payload = failure if isinstance(failure, tuple) else (failure, FORBIDDEN if failure == 403 else {"error": "horey"})
        return self.reply(status, payload)

    def reply(self, status: int, payload: Any) -> MagicMock:
        response = MagicMock()
        response.status_code = status
        response.json.return_value = copy.deepcopy(payload)
        response.text = json.dumps(payload)
        response.headers = {"Date": self.now.strftime("%a, %d %b %Y %H:%M:%S GMT")}
        return response

    # Routes.

    def route(self, method: str, path: str, query: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements, too-many-branches
        if path == "":
            return 200, {"name": self.nodes[0]["name"], "cluster_name": self.cluster_name, "cluster_uuid": self.cluster_uuid, "tagline": "The OpenSearch Project",
                         "version": {"distribution": "opensearch", "number": self.version, "build_type": "tar", "lucene_version": "10.1.0",
                                     "minimum_wire_compatibility_version": "2.19.0"}}
        if path.startswith("_cluster/"):
            return self.cluster_route(path, query)
        if path.startswith("_cat/"):
            return self.cat_route(path)
        if path.startswith("_nodes"):
            return self.nodes_route(path)
        if path == "_tasks":
            return 200, {"nodes": {node["id"]: {"name": node["name"], "tasks": {f"{node['id']}:{index}": task for index, task in enumerate(self.tasks)}}
                                   for node in self.nodes[:1]}}
        if path.startswith("_plugins/") or path.startswith("_dashboards/"):
            return self.plugin_route(method, path, query, body)
        if path.startswith("_snapshot"):
            return self.snapshot_route(path)
        if path.startswith("_index_template"):
            return 200, {"index_templates": [{"name": name, "index_template": template} for name, template in sorted(self.templates.items())]}
        if path.startswith("_component_template"):
            return 200, {"component_templates": [{"name": name, "component_template": template} for name, template in sorted(self.component_templates.items())]}
        if path.startswith("_template"):
            return 200, dict(self.legacy_templates)
        if path.startswith("_data_stream"):
            return 200, {"data_streams": list(self.data_streams)}
        if path in ("_alias", "_aliases"):
            return 200, {name: {"aliases": index["aliases"]} for name, index in sorted(self.indices.items())}
        return self.index_route(method, path, query, body)

    def cluster_route(self, path: str, query: dict[str, str]) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements
        unassigned = sum(index["shards"] * index["replicas"] for index in self.indices.values() if index["health"] == "yellow")
        if path == "_cluster/health":
            health = {"cluster_name": self.cluster_name, "status": self.cluster_status, "number_of_nodes": len(self.nodes), "number_of_data_nodes": len(self.nodes),
                      "active_primary_shards": sum(index["shards"] for index in self.indices.values()),
                      "active_shards": sum(index["shards"] * (1 + index["replicas"]) for index in self.indices.values()) - unassigned,
                      "relocating_shards": 0, "initializing_shards": 0, "unassigned_shards": unassigned, "number_of_pending_tasks": len(self.pending_tasks),
                      "active_shards_percent_as_number": 100.0 if not unassigned else 95.0}
            if query.get("level") == "indices":
                health["indices"] = {name: {"status": index["health"], "number_of_shards": index["shards"], "number_of_replicas": index["replicas"]}
                                     for name, index in sorted(self.indices.items())}
            return 200, health
        if path == "_cluster/settings":
            settings = {**copy.deepcopy(self.settings), **({"defaults": {"cluster": {"max_shards_per_node": "1000"}}} if query.get("include_defaults") else {})}
            return 200, {scope: flatten(values) for scope, values in settings.items()} if query.get("flat_settings") == "true" else settings
        if path == "_cluster/stats":
            return 200, {"cluster_name": self.cluster_name, "status": self.cluster_status, "nodes": {"count": {"total": len(self.nodes)},
                                                                                                    "versions": [self.version]},
                         "indices": {"count": len(self.indices), "docs": {"count": sum(self.total_count(index) for index in self.indices.values())}}}
        if path == "_cluster/pending_tasks":
            return 200, {"tasks": list(self.pending_tasks)}
        if path == "_cluster/allocation/explain":
            if not unassigned:
                return 400, {"error": {"type": "illegal_argument_exception", "reason": "unable to find any unassigned shards to explain"}, "status": 400}
            return 200, {"index": "index_horey-odd-1", "shard": 0, "primary": False, "current_state": "unassigned",
                         "unassigned_info": {"reason": "NODE_LEFT"}, "can_allocate": "no"}
        return 404, NOT_FOUND

    def cat_route(self, path: str) -> tuple[int, Any]:
        kind = path.split("/")[1]
        if kind == "nodes":
            return 200, [{"name": node["name"], "ip": node["ip"], "version": self.version, "node.role": "dim", "heap.percent": "42"} for node in self.nodes]
        if kind == "plugins":
            return 200, [{"name": node["name"], "component": name, "version": version} for node in self.nodes for name, version in sorted(self.plugins.items())]
        if kind == "allocation":
            return 200, [{"node": node["name"], "shards": "10", "disk.percent": "41", "disk.used": "100gb", "disk.total": "250gb"} for node in self.nodes]
        if kind == "shards":
            return 200, [{"index": name, "shard": str(shard), "prirep": prirep, "state": "UNASSIGNED" if prirep == "r" and index["health"] == "yellow" else "STARTED",
                          "node": None if prirep == "r" and index["health"] == "yellow" else self.nodes[shard % len(self.nodes)]["name"]}
                         for name, index in sorted(self.indices.items()) for shard in range(index["shards"]) for prirep in ("p", "r")]
        if kind == "indices":
            return 200, [{"index": name, "health": index["health"], "status": index["status"], "docs.count": str(self.total_count(index)),
                          "pri": str(index["shards"]), "rep": str(index["replicas"])} for name, index in sorted(self.indices.items())]
        return 404, NOT_FOUND

    def nodes_route(self, path: str) -> tuple[int, Any]:
        if "/stats" in path:
            return 200, {"nodes": {node["id"]: {"name": node["name"], "jvm": {"mem": {"heap_used_percent": 42}},
                                                "thread_pool": {"search": {"queue": self.search_queue, "rejected": 0}, "write": {"queue": 0, "rejected": 0}},
                                                "breakers": {"parent": {"tripped": 0}}, "fs": {"total": {"available_in_bytes": 150 * 1024 ** 3,
                                                                                                         "total_in_bytes": 250 * 1024 ** 3}}}
                                   for node in self.nodes}}
        return 200, {"nodes": {node["id"]: {"name": node["name"], "version": self.version, "roles": node["roles"],
                                            "plugins": [{"name": name, "version": version} for name, version in sorted(self.plugins.items())],
                                            "jvm": {"version": "21.0.6", "mem": {"heap_max_in_bytes": 16 * 1024 ** 3}}} for node in self.nodes}}

    def snapshot_route(self, path: str) -> tuple[int, Any]:
        parts = path.split("/")
        if len(parts) == 1:
            return 200, copy.deepcopy(self.repositories)
        if parts[1] not in self.repositories:
            return 404, NOT_FOUND
        return 200, {"snapshots": copy.deepcopy(self.snapshots)}

    def plugin_route(self, method: str, path: str, query: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements, too-many-branches
        if path.startswith("_plugins/_ism/policies"):
            return 200, {"policies": [{"_id": policy_id, "_seq_no": 1, "_primary_term": 1, "policy": policy} for policy_id, policy in sorted(self.ism_policies.items())],
                         "total_policies": len(self.ism_policies)}
        if path.startswith("_plugins/_ism/explain/"):
            pattern = path[len("_plugins/_ism/explain/"):]
            return 200, {**{name: self.ism_explain(index) for name, index in sorted(self.indices.items()) if self.matches(name, pattern)},
                         "total_managed_indices": len(self.indices)}
        if path.startswith("_plugins/_rollup/jobs"):
            return 200, {"rollups": list(self.rollups), "total_rollups": len(self.rollups)}
        if path.startswith("_plugins/_transform"):
            return 200, {"transforms": list(self.transforms), "total_transforms": len(self.transforms)}
        if path.startswith("_plugins/_sm/policies"):
            return (200, {"policies": list(self.sm_policies), "total_policies": len(self.sm_policies)}) if self.sm_policies else (404, NOT_FOUND)
        if path.startswith("_plugins/_alerting/"):
            return self.alerting_route(method, path, query, body)
        if path == "_plugins/_notifications/configs":
            return 200, {"config_list": [{"config_id": config_id, "last_updated_time_ms": 1767225600000, "config": copy.deepcopy(config)}
                                         for config_id, config in sorted(self.channels.items())], "total_hits": len(self.channels)}
        if path == "_plugins/_notifications/features":
            return 200, {"allowed_config_type_list": ["slack", "chime", "webhook", "email", "sns"], "plugin_features": {"tooltip_support": "true"}}
        if path.startswith("_plugins/_security/"):
            return self.security_route(path)
        if path == "_dashboards/api/status":
            return 200, {"name": "dashboards-horey", "version": {"number": self.version}, "status": {"overall": {"state": "green"}}}
        if path == "_dashboards/api/saved_objects/_find":
            objects = [item for item in self.saved_objects.get(query.get("tenant", "global_tenant"), []) if item["type"] == query.get("type")]
            per_page = int(query.get("per_page", 1000))
            return 200, {"page": 1, "per_page": per_page, "total": len(objects), "saved_objects": copy.deepcopy(objects[:per_page])}
        return 404, NOT_FOUND

    def alerting_route(self, method: str, path: str, query: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements
        rest = path[len("_plugins/_alerting/"):]
        if rest == "monitors/_search":
            hits = [{"_index": ".opendistro-alerting-config", "_id": monitor_id, "_version": 1, "_seq_no": 1, "_primary_term": 1, "_score": 1.0,
                     "_source": {key: value for key, value in monitor.items() if key != "id"}} for monitor_id, monitor in sorted(self.monitors.items())]
            size = int((body or {}).get("size", 10000))
            offset = int((body or {}).get("from", 0))
            return 200, {"hits": {"total": {"value": len(hits), "relation": "eq"}, "hits": hits[offset:offset + size]}}
        if rest == "monitors/alerts":
            return 200, {"alerts": [alert for alert in self.alerts if not query.get("monitorId") or alert["monitor_id"] == query["monitorId"]],
                         "totalAlerts": len(self.alerts)}
        if rest.startswith("monitors/") and rest.endswith("/_execute"):
            monitor_id = rest.split("/")[1]
            if monitor_id not in self.monitors:
                return 404, NOT_FOUND
            if query.get("dryrun") != "true":
                return 400, {"error": "the fake runs dry runs only"}
            return 200, self.dry_run(self.monitors[monitor_id], int(query.get("period_end", epoch_ms(self.now))))
        if rest.startswith("monitors/"):
            monitor = self.monitors.get(rest.split("/")[1])
            if monitor is None:
                return 404, NOT_FOUND
            return 200, {"_id": monitor["id"], "_version": 1, "monitor": {key: value for key, value in monitor.items() if key != "id"}}
        if rest.startswith("workflows"):
            return (200, {"workflows": list(self.workflows.values())}) if self.workflows else (404, NOT_FOUND)
        if rest == "findings/_search":
            return 200, {"total_findings": 0, "findings": []}
        if method == "GET" and rest == "stats":
            return 200, {"plugins.scheduled_jobs.enabled": True}
        return 404, NOT_FOUND

    def security_route(self, path: str) -> tuple[int, Any]:
        rest = path[len("_plugins/_security/"):]
        if rest == "authinfo":
            return 200, dict(self.authinfo)
        documents = {"api/roles": self.roles, "api/rolesmapping": self.role_mappings, "api/internalusers": self.internal_users, "api/tenants": self.tenants,
                     "api/actiongroups": self.action_groups, "api/allowlist": {"config": {"enabled": False, "requests": {}}}, "api/account": {
                         "user_name": "user-horey", "is_reserved": False, "backend_roles": ["backend-horey"]}}
        for prefix, document in documents.items():
            if rest == prefix or rest.startswith(prefix + "/"):
                return 200, copy.deepcopy(document)
        return 404, NOT_FOUND

    def ism_explain(self, index: dict[str, Any]) -> dict[str, Any]:
        explain: dict[str, Any] = {"index.plugins.index_state_management.policy_id": "policy-horey-retention", "index": index["name"], "index_uuid": index["uuid"],
                                   "policy_id": "policy-horey-retention", "enabled": True, "state": {"name": "hot"}, "action": {"name": "transition"}}
        if index.get("ism_failed"):
            explain.update({"action": {"name": "rollover", "failed": True}, "info": {"message": "Failed to rollover index horey"}})
        return explain

    # Indices and documents.

    @staticmethod
    def matches(name: str, pattern: str) -> bool:
        return any(re.fullmatch(re.escape(part).replace(r"\*", ".*"), name) for part in pattern.split(",") if part)

    def matching(self, pattern: str) -> list[dict[str, Any]]:
        return [index for name, index in sorted(self.indices.items()) if self.matches(name, pattern) and index["status"] == "open"]

    def day_count(self, index: dict[str, Any], day_start: int) -> int:
        """
        The documents of an index on a day: deterministic, plus late documents.
        """

        if not index["start_ms"] <= day_start < index["end_ms"] or day_start > epoch_ms(self.now):
            return 0
        return 1000 + seed(index["name"], day_start) % 500 + self.late_documents.get((index["name"], day_start), 0)

    def total_count(self, index: dict[str, Any]) -> int:
        return sum(self.day_count(index, day) for day in range(index["start_ms"], index["end_ms"], DAY_MS))

    def times(self, index: dict[str, Any], gte: int | None, lt: int | None) -> list[int]:
        """
        The document times of an index in [gte, lt): spread evenly over each day, none after now.
        """

        now_ms = epoch_ms(self.now)
        start = max(index["start_ms"], gte if gte is not None else index["start_ms"])
        end = min(index["end_ms"], lt if lt is not None else index["end_ms"], now_ms + 1)
        times = []
        day = start - (start - index["start_ms"]) % DAY_MS
        while day < end:
            count = self.day_count(index, day)
            times += [moment for moment in (day + k * DAY_MS // count for k in range(count)) if start <= moment < end and moment <= now_ms]
            day += DAY_MS
        return times

    @staticmethod
    def time_range(query: dict[str, Any]) -> tuple[int | None, int | None, str]:
        """
        The timestamp range of a query (gte / gt / lte / lt, epoch milliseconds) and its query_string text.
        """

        gte, lt, text = None, None, ""
        clauses = [query]
        while clauses:
            clause = clauses.pop()
            if not isinstance(clause, dict):
                continue
            if "range" in clause:
                bounds = next(iter(clause["range"].values()))
                if "gte" in bounds or "gt" in bounds:
                    gte = int(bounds.get("gte", bounds.get("gt", 0))) + (1 if "gt" in bounds else 0)
                if "lt" in bounds or "lte" in bounds:
                    lt = int(bounds.get("lt", bounds.get("lte", 0))) + (1 if "lte" in bounds else 0)
            if "query_string" in clause:
                text = str(clause["query_string"].get("query"))
            for key in ("bool", "filter", "must"):
                value = clause.get(key)
                if isinstance(value, dict):
                    clauses += list(value.values()) if key == "bool" else [value]
                elif isinstance(value, list):
                    clauses += value
        return gte, lt, text

    def query_times(self, indices: list[dict[str, Any]], query: dict[str, Any]) -> list[tuple[str, int, int]]:
        """
        The matching documents: (index name, time, document number); a query_string keeps the documents whose fingerprint
        value it names.
        """

        gte, lt, text = self.time_range(query)
        documents = []
        for index in indices:
            documents += [(index["name"], moment, position) for position, moment in enumerate(self.times(index, gte, lt))]
        named = [value for value in FINGERPRINT_VALUES if value in text]
        if named:
            documents = [document for document in documents if FINGERPRINT_VALUES[(document[1] // 1000) % len(FINGERPRINT_VALUES)] in named]
        return documents

    def index_route(self, method: str, path: str, query: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:  # pylint: disable= too-many-return-statements
        target, _, endpoint = path.partition("/")
        if target in ("_search", "_count"):
            target, endpoint = "*", target
        indices = self.matching(target)
        if endpoint == "_count":
            return 200, {"count": len(self.query_times(indices, body.get("query") or {})), "_shards": {"total": 1, "successful": 1, "failed": 0}}
        if endpoint == "_search":
            return 200, self.search(indices, body)
        if not indices and "*" not in target and query.get("ignore_unavailable") != "true":
            return 404, {"error": {"type": "index_not_found_exception", "reason": f"no such index [{target}]"}, "status": 404}
        if endpoint == "_settings":
            settings = {index["name"]: {"index": {"number_of_shards": str(index["shards"]), "number_of_replicas": str(index["replicas"]),
                                                  "uuid": index["uuid"], "creation_date": index["creation_date"], "provided_name": index["name"],
                                                  "version": {"created": index["version_created"]}, **copy.deepcopy(index["settings"])}} for index in indices}
            return 200, {name: {"settings": flatten(value) if query.get("flat_settings") == "true" else value} for name, value in settings.items()}
        if endpoint == "_mapping":
            return 200, {index["name"]: {"mappings": copy.deepcopy(index["mapping"])} for index in indices}
        if endpoint.split("/")[0] == "_stats":
            return 200, {"indices": {index["name"]: {"uuid": index["uuid"], "health": index["health"], "status": index["status"],
                                                     "primaries": {"docs": {"count": self.total_count(index), "deleted": 0},
                                                                   "segments": {"count": 4}, "store": {"size_in_bytes": self.total_count(index) * 512}}}
                                     for index in indices}}
        if endpoint in ("_alias", "_aliases"):
            return 200, {index["name"]: {"aliases": copy.deepcopy(index["aliases"])} for index in indices}
        if endpoint == "" and method == "GET":
            return 200, {index["name"]: {"aliases": index["aliases"], "mappings": index["mapping"], "settings": {"index": {"uuid": index["uuid"]}}}
                         for index in indices}
        return 404, NOT_FOUND

    def search(self, indices: list[dict[str, Any]], body: dict[str, Any]) -> dict[str, Any]:
        documents = self.query_times(indices, body.get("query") or {})
        response: dict[str, Any] = {"took": self.took_ms, "timed_out": False, "_shards": {"total": max(len(indices), 1), "successful": max(len(indices), 1),
                                                                                         "skipped": 0, "failed": 0},
                                    "hits": {"total": {"value": len(documents), "relation": "eq"}, "max_score": None, "hits": []}}
        size = int(body.get("size", 10))
        if size:
            response["hits"]["hits"] = [{"_index": name, "_id": f"{name}-{position}", "_source": self.document(name, moment, position)}
                                        for name, moment, position in sorted(documents, key=lambda document: -document[1])[:size]]
        aggregations = body.get("aggs") or body.get("aggregations")
        if aggregations:
            response["aggregations"] = {name: self.aggregate(definition, documents) for name, definition in aggregations.items()}
        return response

    @staticmethod
    def document(name: str, moment: int, position: int) -> dict[str, Any]:
        return {TIMESTAMP_FIELD: moment, FINGERPRINT_FIELD: FINGERPRINT_VALUES[(moment // 1000) % len(FINGERPRINT_VALUES)],
                JOB_ID_FIELD: f"job-horey-{position % 7}", "message_horey": f"message horey {position}", "value_horey": position % 100, "index": name}

    def field_value(self, document: tuple[str, int, int], field: str) -> Any:
        return self.document(*document).get(field)

    def aggregate(self, definition: dict[str, Any], documents: list[tuple[str, int, int]]) -> dict[str, Any]:
        kind = next(key for key in definition if key not in ("aggs", "aggregations"))
        settings = definition[kind]
        sub = definition.get("aggs") or definition.get("aggregations") or {}
        if kind == "date_histogram":
            buckets: dict[int, list[tuple[str, int, int]]] = {}
            for document in documents:
                buckets.setdefault(document[1] - document[1] % DAY_MS, []).append(document)
            return {"buckets": [{"key": key, "key_as_string": str(key), "doc_count": len(members),
                                 **{name: self.aggregate(child, members) for name, child in sub.items()}} for key, members in sorted(buckets.items())]}
        if kind == "terms":
            groups: dict[Any, list[tuple[str, int, int]]] = {}
            for document in documents:
                groups.setdefault(self.field_value(document, settings["field"]), []).append(document)
            ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), str(item[0])))[:int(settings.get("size", 10))]
            return {"doc_count_error_upper_bound": 0, "sum_other_doc_count": len(documents) - sum(len(members) for _, members in ordered),
                    "buckets": [{"key": key, "doc_count": len(members), **{name: self.aggregate(child, members) for name, child in sub.items()}}
                                for key, members in ordered]}
        values = [self.field_value(document, settings["field"]) for document in documents]
        if kind == "min":
            return {"value": min(values) if values else None}
        if kind == "max":
            return {"value": max(values) if values else None}
        if kind == "cardinality":
            return {"value": len(set(values))}
        if kind == "value_count":
            return {"value": len(values)}
        raise ValueError(f"the fake does not aggregate {kind}")

    def dry_run(self, monitor: dict[str, Any], period_end: int) -> dict[str, Any]:
        search = monitor["inputs"][0]["search"]
        rendered = json.loads(json.dumps(search["query"]).replace('"{{period_end}}||-5m"', str(period_end - 300000)).replace('"{{period_end}}"', str(period_end)))
        result = self.search(self.matching(",".join(search["indices"])), rendered)
        triggered = result["hits"]["total"]["value"] > 0
        return {"ok": True, "monitor_name": monitor["name"], "period_start": period_end - 300000, "period_end": period_end, "error": None,
                "input_results": {"results": [result], "error": None},
                "trigger_results": {trigger["query_level_trigger"]["id"]: {"name": trigger["query_level_trigger"]["name"], "triggered": triggered, "error": None,
                                                                          "action_results": {}} for trigger in monitor["triggers"]}}


def make_api(read_only: bool = True) -> Any:
    """
    A read-only OpensearchAPI of the fake.
    """

    from horey.opensearch_api.opensearch_api import OpensearchAPI  # pylint: disable= import-outside-toplevel
    return OpensearchAPI(MagicMock(server_address=URL, user="user-horey", password="password-horey"), read_only=read_only, request_timeout=30)
