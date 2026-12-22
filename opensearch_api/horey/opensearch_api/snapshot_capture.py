"""
The metadata capture of the OpenSearch REST snapshot provider, one file per item:

    cluster/      info, health (per index), settings (persistent, transient, defaults), nodes, plugins, shards,
                  allocation, allocation_explain, tasks, nodes_stats
    indices/      list, <index> (settings, mapping hash, aliases, stats), mappings/<hash>, templates, data_streams
    ism/          policies, explain, jobs (rollups, transforms, snapshot management)
    alerting/     monitors (the index) and monitors/<id> (definitions), dry_runs/<id> (at the anchor), alerts,
                  workflows, channels (secrets as host + sha256)
    security/     roles, role_mappings, internal_users (no hashes), tenants, action_groups
    dashboards/   <tenant>/<type> saved objects
    backups/      repositories, snapshots/<repository>

A section that walks objects (indices, monitors, tenants, repositories) stores their list on its first call: a resumed
call continues with the same list. A route the cluster does not have is stored as a not_available document (never an
empty one). Every request holds one of the endpoint's process-wide slots: at most REST_CEILING requests in flight per
endpoint, whatever the number of runs.
"""

from typing import Any, Callable, Iterable

from horey.opensearch_api import snapshot_fingerprint as fingerprint
from horey.snapshot_contract.model import Phase
from horey.snapshot_contract.paths import safe_name

REST_CEILING = 2
SAVED_OBJECT_TYPES = ("index-pattern", "search", "visualization", "dashboard")
SECURITY_KINDS = (("roles", "roles"), ("role_mappings", "rolesmapping"), ("internal_users", "internalusers"), ("tenants", "tenants"),
                  ("action_groups", "actiongroups"))
DEFAULT_TENANT = "global_tenant"
MONITOR_PAGE = 1000


def is_not_available(document: Any) -> bool:
    """
    A not_available document (the route does not exist on the cluster).
    """

    return isinstance(document, dict) and document.get("not_available") is True


def index_path(name: str) -> str:
    """
    The file of an index.
    """

    return f"indices/{safe_name(name)}.json"


class OpenSearchCapture:
    """
    The phases of one create call. ctx.client is the run's read-only OpensearchAPI.
    """

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.api = ctx.client
        self.slot_key = f"{ctx.manifest.get('server_key') or 'opensearch'}#rest"

    # ---- requests and items ----

    def call(self, function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """
        One request, holding one of the endpoint's slots.
        """

        with self.ctx.slots([self.slot_key], REST_CEILING):
            return function(*args, **kwargs)

    @property
    def plan(self) -> dict[str, Any]:
        """
        The manifest's plans per section.
        """

        return self.ctx.manifest.setdefault("plan", {})

    def items(self, kind: str, entries: Iterable[tuple[str, Callable[[], Any]]]) -> bool:
        """
        One-request items as jobs (at most options.concurrency at once); the written ones are skipped.

        :return: True when every item's file exists
        """

        entries = list(entries)
        pending = [(path, produce) for path, produce in entries if not self.ctx.has(path)]

        def job(path: str, produce: Callable[[], Any]) -> Callable[[], None]:
            return self.ctx.guarded(path, kind, lambda: self.ctx.file_item(path, kind, produce))

        self.ctx.run_jobs(job(path, produce) for path, produce in pending)
        return all(self.ctx.has(path) for path, _ in entries)

    def listed(self, path: str, kind: str, produce: Callable[[], Any], key: str) -> list[str] | None:
        """
        The names a list item holds (the section's plan), None until the list is captured.
        """

        if not self.ctx.file_item(path, kind, produce):
            return None
        document = self.ctx.read(path) or {}
        names = document.get(key) if isinstance(document, dict) else None
        return [str(name) for name in names] if isinstance(names, list) else []

    def phases(self) -> list[Phase]:
        """
        The metadata phases, in order.
        """

        return [Phase("cluster", lambda _ctx: self.phase_cluster()), Phase("indices", lambda _ctx: self.phase_indices()),
                Phase("ism", lambda _ctx: self.phase_ism()), Phase("alerting", lambda _ctx: self.phase_alerting()),
                Phase("security", lambda _ctx: self.phase_security()), Phase("dashboards", lambda _ctx: self.phase_dashboards()),
                Phase("backups", lambda _ctx: self.phase_backups())]

    # ---- cluster ----

    def phase_cluster(self) -> bool:
        """
        Section 2.
        """

        api = self.api
        return self.items("cluster", [
            ("cluster/info.json", lambda: fingerprint.cluster_info(self.call(api.get_cluster_info))),
            ("cluster/health.json", lambda: fingerprint.cluster_health(self.call(api.get_json, "_cluster/health", {"level": "indices"}))),
            ("cluster/settings.json", lambda: self.call(api.get_cluster_settings, True)),
            ("cluster/nodes.json", lambda: fingerprint.nodes(self.call(api.list_nodes))),
            ("cluster/plugins.json", lambda: fingerprint.plugins(self.call(api.list_plugins))),
            ("cluster/shards.json", lambda: fingerprint.shards(self.call(api.list_shards))),
            ("cluster/allocation.json", lambda: {"nodes": self.call(api.get_json, "_cat/allocation", {"format": "json", "bytes": "b"})}),
            ("cluster/allocation_explain.json", lambda: self.call(api.explain_allocation)),
            ("cluster/tasks.json", lambda: self.call(api.list_tasks)),
            ("cluster/nodes_stats.json", lambda: fingerprint.nodes_stats(self.call(api.get_nodes_stats)))])

    # ---- indices ----

    def index_list(self) -> dict[str, Any]:
        """
        indices/list.json: the indices (system indices counted only), their health, status, shards and replicas.
        """

        rows = self.call(self.api.get_json, "_cat/indices", {"format": "json", "h": "index,health,status,pri,rep", "expand_wildcards": "all"})
        indices = sorted(({"index": row.get("index"), "health": row.get("health"), "status": row.get("status"), "pri": row.get("pri"),
                           "rep": row.get("rep")} for row in rows if not fingerprint.system_index(str(row.get("index")))),
                         key=lambda row: str(row["index"]))
        return {"indices": indices, "names": [row["index"] for row in indices],
                "system_indices": sum(1 for row in rows if fingerprint.system_index(str(row.get("index"))))}

    def index_document(self, name: str, row: dict[str, Any]) -> dict[str, Any]:
        """
        indices/<index>.json; the mapping goes to indices/mappings/<hash>.json once.
        """

        settings = self.call(self.api.get_index_settings, name).get(name) or {}
        mapping = self.call(self.api.get_index_mappings, name).get(name) or {}
        digest = fingerprint.mapping_hash(mapping)
        mapping_path = f"indices/mappings/{digest}.json"
        if not self.ctx.has(mapping_path):
            self.ctx.write(mapping_path, mapping)
        document: dict[str, Any] = {"index": name, "health": row.get("health"), "status": row.get("status"),
                                    "settings": fingerprint.index_settings(settings), "mapping_hash": digest,
                                    "aliases": self.call(self.api.list_aliases, name).get(name) or []}
        if row.get("status") == "open":
            primaries = (self.call(self.api.get_index_stats, name).get(name) or {}).get("primaries") or {}
            document["stats"] = {"docs": (primaries.get("docs") or {}).get("count"), "store_size_in_bytes": (primaries.get("store") or {}).get("size_in_bytes"),
                                 "segments": (primaries.get("segments") or {}).get("count")}
        return document

    def phase_indices(self) -> bool:
        """
        Section 3.
        """

        names = self.listed("indices/list.json", "indices", self.index_list, "names")
        if names is None:
            return False
        rows = {row.get("index"): row for row in (self.ctx.read("indices/list.json") or {}).get("indices") or []}
        self.plan.setdefault("indices", names)
        entries = [(index_path(name), lambda name=name: self.index_document(name, rows.get(name) or {})) for name in names]
        entries += [("indices/templates.json", lambda: self.call(self.api.get_index_templates)),
                    ("indices/data_streams.json", self.data_streams)]
        return self.items("indices", entries)

    def data_streams(self) -> Any:
        """
        indices/data_streams.json.
        """

        result = self.call(self.api.list_data_streams)
        return result if is_not_available(result) else {"data_streams": result}

    # ---- ISM ----

    def ism_policies(self) -> Any:
        """
        ism/policies.json: the policies by id.
        """

        result = self.call(self.api.get_index_management_policy)
        if is_not_available(result):
            return result
        return {"policies": {str(item.get("_id")): item.get("policy") or {} for item in result.get("policies") or []}}

    def ism_explain(self) -> Any:
        """
        ism/explain.json: per index its policy, state, action, failure and message.
        """

        result = self.call(self.api.explain_index_management, "*")
        if is_not_available(result):
            return result
        indices = {}
        for name, explain in sorted(result.items()):
            if not isinstance(explain, dict) or fingerprint.system_index(name):
                continue
            indices[name] = {"policy_id": explain.get("policy_id") or explain.get("index.plugins.index_state_management.policy_id"),
                             "enabled": explain.get("enabled"), "state": (explain.get("state") or {}).get("name"),
                             "action": (explain.get("action") or {}).get("name"), "failed": bool((explain.get("action") or {}).get("failed")),
                             "message": (explain.get("info") or {}).get("message")}
        return {"indices": indices}

    def phase_ism(self) -> bool:
        """
        Section 4.
        """

        return self.items("ism", [("ism/policies.json", self.ism_policies), ("ism/explain.json", self.ism_explain),
                                  ("ism/jobs.json", lambda: self.call(self.api.list_index_management_jobs))])

    # ---- alerting ----

    def monitor_list(self) -> dict[str, Any]:
        """
        alerting/monitors.json (the index) and alerting/monitors/<id>.json (the definitions, from the same search).
        """

        monitors: list[dict[str, Any]] = []
        while True:
            page = self.call(self.api.search_monitors, MONITOR_PAGE, len(monitors))
            monitors += page.get("monitors") or []
            if not page.get("monitors") or len(monitors) >= int(page.get("total") or 0):
                break
        index = {}
        for definition in sorted(monitors, key=lambda item: str(item.get("id"))):
            monitor_id = str(definition.get("id"))
            normalized = fingerprint.monitor(definition)
            self.ctx.write(f"alerting/monitors/{safe_name(monitor_id)}.json", normalized)
            index[monitor_id] = {"name": definition.get("name"), "enabled": definition.get("enabled"), "monitor_type": definition.get("monitor_type"),
                                 "last_update_time": definition.get("last_update_time")}
        return {"monitors": index, "ids": sorted(index)}

    def dry_run(self, monitor_id: str) -> Any:
        """
        alerting/dry_runs/<id>.json: the monitor run without actions, its period ending at the anchor.
        """

        result = self.call(self.api.execute_monitor_dry_run, monitor_id, self.ctx.anchor_ms)
        if is_not_available(result):
            return result
        definition = self.ctx.read(f"alerting/monitors/{safe_name(monitor_id)}.json") or {}
        return {**fingerprint.dry_run(result), "rendered_inputs": fingerprint.render_period(definition.get("inputs") or [], self.ctx.anchor_ms)}

    def alert_counts(self) -> Any:
        """
        alerting/alerts.json: alert counts per monitor and state (alert ids and times move).
        """

        result = self.call(self.api.get_optional, "_plugins/_alerting/monitors/alerts", {"size": "1000"})
        if is_not_available(result):
            return result
        counts: dict[str, dict[str, int]] = {}
        for alert in result.get("alerts") or []:
            states = counts.setdefault(str(alert.get("monitor_id")), {})
            states[str(alert.get("state"))] = states.get(str(alert.get("state")), 0) + 1
        return {"total": result.get("totalAlerts"), "by_monitor": {key: dict(sorted(value.items())) for key, value in sorted(counts.items())}}

    def phase_alerting(self) -> bool:
        """
        Section 5 (the dry runs only with include_data: they search the data).
        """

        ids = self.listed("alerting/monitors.json", "alerting", self.monitor_list, "ids")
        if ids is None:
            return False
        self.plan.setdefault("monitors", ids)
        entries = [("alerting/alerts.json", self.alert_counts),
                   ("alerting/workflows.json", lambda: self.call(self.api.get_optional, "_plugins/_alerting/workflows")),
                   ("alerting/channels.json", self.channels)]
        if self.ctx.options.include_data:
            entries += [(f"alerting/dry_runs/{safe_name(monitor_id)}.json", lambda monitor_id=monitor_id: self.dry_run(monitor_id)) for monitor_id in ids]
        return self.items("alerting", entries)

    def channels(self) -> Any:
        """
        alerting/channels.json: the notification channels, their secrets as host + sha256.
        """

        result = self.call(self.api.get_masked_notification_channels)
        return result if is_not_available(result) else {"channels": result}

    # ---- security, Dashboards, backups ----

    def phase_security(self) -> bool:
        """
        Section 6 (password hashes dropped by the reads).
        """

        return self.items("security", [(f"security/{name}.json", lambda kind=kind: self.call(self.api.list_security, kind)) for name, kind in SECURITY_KINDS])

    def tenants(self) -> list[str]:
        """
        The tenants of the Dashboards saved objects: the security tenants, else the default tenant.
        """

        if "tenants" not in self.plan:
            document = self.ctx.read("security/tenants.json")
            names = sorted(document) if isinstance(document, dict) and not is_not_available(document) and not document.get("capture_error") else []
            self.plan["tenants"] = names or [DEFAULT_TENANT]
        return list(self.plan["tenants"])

    def saved_objects(self, object_type: str, tenant: str) -> Any:
        """
        dashboards/<tenant>/<type>.json, sorted by id.
        """

        result = self.call(self.api.list_saved_objects, object_type, tenant, 1000)
        if is_not_available(result):
            return result
        return {"total": result.get("total"), "saved_objects": sorted(result.get("saved_objects") or [], key=lambda item: str(item.get("id")))}

    def phase_dashboards(self) -> bool:
        """
        Section 7.
        """

        return self.items("saved_objects", [(f"dashboards/{safe_name(tenant)}/{object_type}.json",
                                             lambda tenant=tenant, object_type=object_type: self.saved_objects(object_type, tenant))
                                            for tenant in self.tenants() for object_type in SAVED_OBJECT_TYPES])

    def repositories(self) -> dict[str, Any]:
        """
        backups/repositories.json.
        """

        repositories = self.call(self.api.list_snapshot_repositories)
        return {"repositories": repositories, "names": sorted(repositories)}

    def phase_backups(self) -> bool:
        """
        Section 10: the repositories and their newest snapshots.
        """

        names = self.listed("backups/repositories.json", "backups", self.repositories, "names")
        if names is None:
            return False
        return self.items("backups", [(f"backups/snapshots/{safe_name(name)}.json", lambda name=name: {"snapshots": self.call(self.api.list_snapshots, name)})
                                      for name in names])

    # ---- progress and finish ----

    def expected_paths(self) -> dict[str, list[str]]:
        """
        The item files per progress kind, as far as the plans are known.
        """

        plan = self.plan
        paths = {"cluster": [f"cluster/{name}.json" for name in ("info", "health", "settings", "nodes", "plugins", "shards", "allocation",
                                                                  "allocation_explain", "tasks", "nodes_stats")],
                 "indices": ["indices/list.json", *(index_path(name) for name in plan.get("indices") or []), "indices/templates.json",
                             "indices/data_streams.json"],
                 "ism": ["ism/policies.json", "ism/explain.json", "ism/jobs.json"],
                 "alerting": ["alerting/monitors.json", "alerting/alerts.json", "alerting/workflows.json", "alerting/channels.json",
                              *(f"alerting/dry_runs/{safe_name(monitor_id)}.json" for monitor_id in (plan.get("monitors") or [])
                                if self.ctx.options.include_data)],
                 "security": [f"security/{name}.json" for name, _ in SECURITY_KINDS],
                 "saved_objects": [f"dashboards/{safe_name(tenant)}/{object_type}.json" for tenant in plan.get("tenants") or []
                                   for object_type in SAVED_OBJECT_TYPES],
                 "backups": ["backups/repositories.json"]}
        repositories = self.ctx.read("backups/repositories.json")
        if isinstance(repositories, dict):
            paths["backups"] += [f"backups/snapshots/{safe_name(name)}.json" for name in repositories.get("names") or []]
        return paths

    def progress(self) -> None:
        """
        The totals per item type.
        """

        progress = self.ctx.manifest.setdefault("progress", {})
        for kind, paths in self.expected_paths().items():
            progress.setdefault(kind, {"done": 0, "total": 0, "errors": 0})["total"] = len(paths)

    def finish(self) -> None:
        """
        The items not captured and the routes the cluster does not have, in the manifest's opensearch block.
        """

        opensearch = self.ctx.manifest.setdefault("opensearch", {})
        errors, not_available = [], []
        for paths in self.expected_paths().values():
            for path in paths:
                document = self.ctx.read(path)
                if isinstance(document, dict) and document.get("capture_error"):
                    errors.append(path)
                elif is_not_available(document):
                    not_available.append(path)
        opensearch["capture_errors"], opensearch["not_available"] = sorted(errors), sorted(not_available)
