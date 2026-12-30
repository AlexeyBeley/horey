"""
The read-only inspection methods of OpensearchAPI (a mixin): cluster, nodes, shards, indices, templates, ISM, tasks,
snapshots, security, Dashboards saved objects, notification channels and monitor dry runs. Used by the MCP tools and the
snapshot provider. Secrets never leave: internal users without their hashes, channel URLs and tokens as host + sha256.

An endpoint that does not exist on the server (an unknown route, a plugin not installed: 400, 404, 405, 501) gives a
not_available result, never an exception: {"not_available": True, "status_code", "request", "message"}.
"""

from typing import Any

from horey.snapshot_contract.hashing import json_sha256
from horey.snapshot_contract.sanitize import secret_fingerprint

NOT_AVAILABLE_STATUS_CODES = (400, 404, 405, 501)
SECURITY_KINDS = ("roles", "rolesmapping", "internalusers", "tenants", "actiongroups")
# Security fields that are secrets: dropped.
SECRET_SECURITY_FIELDS = ("hash", "password", "opendistro_security_roles_hash")
# Notification channel fields holding a secret (a webhook URL, a token, a header value): kept as host + sha256.
SECRET_CHANNEL_FIELDS = ("url", "host", "token", "password", "header_params", "secret", "web_hook_url", "webhook_url")
SAVED_OBJECT_TYPES = ("index-pattern", "search", "visualization", "dashboard")


def is_not_available(value: Any) -> bool:
    """
    Whether a result is a not_available result.

    :param value:
    :return:
    """

    return isinstance(value, dict) and value.get("not_available") is True


def mask_channel(config: Any) -> Any:
    """
    A notification channel's config with its secrets as host + sha256, recursively.

    :param config:
    :return:
    """

    if isinstance(config, dict):
        return {key: (secret_fingerprint(value) if key in SECRET_CHANNEL_FIELDS and isinstance(value, (str, int)) else
                      {name: secret_fingerprint(item) for name, item in value.items()} if key in SECRET_CHANNEL_FIELDS and isinstance(value, dict) else
                      mask_channel(value)) for key, value in config.items()}
    if isinstance(config, list):
        return [mask_channel(item) for item in config]
    return config


class OpensearchReadsMixin:
    """
    Read-only inspection methods; the host class provides get_json (OpensearchAPI).
    """

    def get_json(self, request_path: str, params: dict[str, Any] | None = None, method: str = "GET", body: Any = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 headers: dict[str, str] | None = None) -> Any:
        """
        Provided by OpensearchAPI.

        :param request_path:
        :param params:
        :param method:
        :param body:
        :param headers:
        :return:
        """

        raise NotImplementedError

    def get_optional(self, request_path: str, params: dict[str, Any] | None = None, method: str = "GET", body: Any = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                     headers: dict[str, str] | None = None) -> Any:
        """
        get_json, or a not_available result when the endpoint does not exist on this server.

        :param request_path:
        :param params:
        :param method:
        :param body:
        :param headers:
        :return:
        """

        from horey.opensearch_api.opensearch_api import OpensearchAPIError  # pylint: disable= import-outside-toplevel
        try:
            return self.get_json(request_path, params, method, body, headers)
        except OpensearchAPIError as error_inst:
            if error_inst.status_code not in NOT_AVAILABLE_STATUS_CODES:
                raise
            return {"not_available": True, "status_code": error_inst.status_code, "request": f"{method.upper()} {request_path.partition('?')[0]}",
                    "message": error_inst.body_excerpt[:300]}

    # Cluster and nodes.

    def get_cluster_info(self) -> dict[str, Any]:
        """
        GET /: name, cluster name and uuid, version (number, distribution, build type, Lucene).

        :return:
        """

        return self.get_json("")

    def get_cluster_settings(self, include_defaults: bool = False) -> dict[str, Any]:
        """
        The cluster settings, flat: {"persistent", "transient", "defaults" (include_defaults)}.

        :param include_defaults:
        :return:
        """

        return self.get_json("_cluster/settings", {"flat_settings": "true", **({"include_defaults": "true"} if include_defaults else {})})

    def list_nodes(self) -> list[dict[str, Any]]:
        """
        The nodes: id, name, version, roles, plugins (name, version), JVM version, sorted by name.

        :return:
        """

        nodes = self.get_json("_nodes/plugins,jvm,os").get("nodes") or {}
        return sorted(({"id": node_id, "name": node.get("name"), "version": node.get("version"), "roles": sorted(node.get("roles") or []),
                        "plugins": sorted(({"name": plugin.get("name"), "version": plugin.get("version")} for plugin in node.get("plugins") or []),
                                          key=lambda plugin: str(plugin["name"])),
                        "jvm_version": (node.get("jvm") or {}).get("version")} for node_id, node in nodes.items()), key=lambda node: str(node["name"]))

    def get_nodes_stats(self, metrics: tuple[str, ...] = ("jvm", "thread_pool", "breaker", "fs")) -> dict[str, Any]:
        """
        Selected node statistics, e.g. heap pressure, thread pool queues and rejections, circuit breakers, disk.

        :param metrics:
        :return: {"nodes": {id: {...}}}
        """

        return self.get_json(f"_nodes/stats/{','.join(metrics)}")

    def list_plugins(self) -> list[dict[str, Any]]:
        """
        The plugins of every node: node, component, version, sorted.

        :return:
        """

        rows = self.get_json("_cat/plugins", {"format": "json", "h": "name,component,version"})
        return sorted(({"node": row.get("name"), "component": row.get("component"), "version": row.get("version")} for row in rows),
                      key=lambda row: (str(row["component"]), str(row["node"])))

    def list_shards(self, index: str = "") -> list[dict[str, Any]]:
        """
        The shards (of an index pattern): index, shard, primary or replica, state, node, unassigned reason.

        :param index:
        :return:
        """

        return self.get_json(f"_cat/shards/{index}" if index else "_cat/shards", {"format": "json", "h": "index,shard,prirep,state,node,unassigned.reason"})

    def explain_allocation(self) -> dict[str, Any]:
        """
        Why the first unassigned shard is not allocated; {"unassigned_shards": False} when every shard is allocated.

        :return:
        """

        result = self.get_optional("_cluster/allocation/explain")
        if is_not_available(result) and "unassigned" in str(result.get("message")):
            return {"unassigned_shards": False}
        return result

    def list_tasks(self) -> dict[str, Any]:
        """
        The running tasks (action, running time, cancellable) and the pending cluster tasks.

        :return:
        """

        tasks = []
        for node in (self.get_json("_tasks", {"detailed": "false"}).get("nodes") or {}).values():
            for task_id, task in (node.get("tasks") or {}).items():
                tasks.append({"id": task_id, "action": task.get("action"), "running_time_in_nanos": task.get("running_time_in_nanos"),
                              "cancellable": task.get("cancellable")})
        return {"tasks": sorted(tasks, key=lambda task: str(task["id"])), "pending_tasks": self.get_json("_cluster/pending_tasks").get("tasks") or []}

    # Indices.

    def get_index_settings(self, index: str) -> dict[str, Any]:
        """
        The settings of the indices of a pattern, flat: {index: {setting: value}}.

        :param index:
        :return:
        """

        return {name: value.get("settings") or {} for name, value in
                self.get_json(f"{index}/_settings", {"flat_settings": "true", "ignore_unavailable": "true", "allow_no_indices": "true"}).items()}

    def get_index_stats(self, index: str) -> dict[str, Any]:
        """
        Documents, store size and segments of the indices of a pattern (primaries): {index: {...}}.

        :param index:
        :return:
        """

        indices = self.get_json(f"{index}/_stats/docs,store,segments", {"ignore_unavailable": "true", "allow_no_indices": "true"}).get("indices") or {}
        return {name: {"health": value.get("health"), "status": value.get("status"), "uuid": value.get("uuid"), "primaries": value.get("primaries") or {}}
                for name, value in sorted(indices.items())}

    def get_index_mappings(self, index: str) -> dict[str, Any]:
        """
        The full mappings of the indices of a pattern (dynamic templates, analyzers, ignore_above, _meta): {index: mappings}.

        :param index:
        :return:
        """

        return {name: value.get("mappings") or {} for name, value in sorted(self.get_json(f"{index}/_mapping", {"ignore_unavailable": "true",
                                                                                                              "allow_no_indices": "true"}).items())}

    def list_aliases(self, index: str = "") -> dict[str, Any]:
        """
        The aliases (of an index pattern): {index: [alias]}.

        :param index:
        :return:
        """

        result = self.get_json(f"{index}/_alias" if index else "_alias")
        return {name: sorted((value.get("aliases") or {})) for name, value in sorted(result.items())}

    def list_data_streams(self) -> Any:
        """
        The data streams, or not_available.

        :return:
        """

        result = self.get_optional("_data_stream")
        return result if is_not_available(result) else sorted(result.get("data_streams") or [], key=lambda stream: str(stream.get("name")))

    def get_index_templates(self) -> dict[str, Any]:
        """
        Every index template, full bodies: composable, component and legacy.

        :return:
        """

        composable = self.get_optional("_index_template")
        component = self.get_optional("_component_template")
        return {"composable": composable if is_not_available(composable) else
                {item.get("name"): item.get("index_template") for item in composable.get("index_templates") or []},
                "component": component if is_not_available(component) else
                {item.get("name"): item.get("component_template") for item in component.get("component_templates") or []},
                "legacy": self.get_optional("_template")}

    # ISM and jobs.

    def get_index_management_policy(self, policy_id: str = "") -> Any:
        """
        One ISM policy, or every policy (full documents), or not_available.

        :param policy_id:
        :return:
        """

        return self.get_optional(f"_plugins/_ism/policies/{policy_id}" if policy_id else "_plugins/_ism/policies", None if policy_id else {"size": 10000})

    def explain_index_management(self, index: str) -> Any:
        """
        The ISM state of the indices of a pattern: policy, state, action, failure info; or not_available.

        :param index:
        :return:
        """

        return self.get_optional(f"_plugins/_ism/explain/{index}")

    def list_index_management_jobs(self) -> dict[str, Any]:
        """
        Rollups, transforms and snapshot management policies (each not_available when the plugin does not answer).

        :return:
        """

        return {"rollups": self.get_optional("_plugins/_rollup/jobs"), "transforms": self.get_optional("_plugins/_transform"),
                "snapshot_management": self.get_optional("_plugins/_sm/policies")}

    # Snapshots.

    def list_snapshot_repositories(self) -> dict[str, Any]:
        """
        The snapshot repositories: {name: {"type", "settings"}} (settings without secrets).

        :return:
        """

        return {name: {"type": value.get("type"), "settings": {key: item for key, item in (value.get("settings") or {}).items()
                                                               if not any(word in key.lower() for word in ("key", "secret", "token", "password"))}}
                for name, value in sorted(self.get_json("_snapshot").items())}

    def list_snapshots(self, repository: str, limit: int = 20) -> list[dict[str, Any]]:
        """
        The newest snapshots of a repository: name, state, start / end time, index count.

        :param repository:
        :param limit:
        :return:
        """

        snapshots = self.get_json(f"_snapshot/{repository}/_all").get("snapshots") or []
        ordered = sorted(snapshots, key=lambda snapshot: int(snapshot.get("start_time_in_millis") or 0), reverse=True)[:limit]
        return [{"snapshot": snapshot.get("snapshot"), "state": snapshot.get("state"), "start_time_in_millis": snapshot.get("start_time_in_millis"),
                 "end_time_in_millis": snapshot.get("end_time_in_millis"), "indices": len(snapshot.get("indices") or [])} for snapshot in ordered]

    # Security, Dashboards, notifications, alerting.

    def list_security(self, kind: str) -> Any:
        """
        A security plugin listing - roles, rolesmapping, internalusers (hashes dropped), tenants, actiongroups - or
        not_available.

        :param kind:
        :return:
        """

        if kind not in SECURITY_KINDS:
            raise ValueError(f"kind must be one of {SECURITY_KINDS}, got {kind!r}")
        result = self.get_optional(f"_plugins/_security/api/{kind}")
        if is_not_available(result):
            return result
        return {name: {key: value for key, value in (item or {}).items() if key not in SECRET_SECURITY_FIELDS} for name, item in sorted(result.items())}

    def get_authinfo(self) -> Any:
        """
        Who the client is: user name, roles, backend roles, tenants; or not_available.

        :return:
        """

        return self.get_optional("_plugins/_security/authinfo")

    def list_saved_objects(self, object_type: str, tenant: str = "", per_page: int = 100) -> Any:
        """
        Dashboards saved objects of a type (index-pattern, search, visualization, dashboard) of a tenant: id, title,
        migration version, updated; or not_available.

        :param object_type:
        :param tenant: selected with the securitytenant header; default: the user's default tenant
        :param per_page:
        :return:
        """

        result = self.get_optional("_dashboards/api/saved_objects/_find", {"type": object_type, "per_page": str(per_page)},
                                   headers={"securitytenant": tenant} if tenant else None)
        if is_not_available(result):
            return result
        return {"total": result.get("total"), "saved_objects": [{"id": item.get("id"), "type": item.get("type"),
                                                                 "title": (item.get("attributes") or {}).get("title"),
                                                                 "migration_version": item.get("migrationVersion"), "updated_at": item.get("updated_at")}
                                                                for item in result.get("saved_objects") or []]}

    def get_masked_notification_channels(self) -> Any:
        """
        The notification channels with their secrets (URLs, tokens, headers) as host + sha256; or not_available.
        (OpensearchAPI.get_notification_channels returns the raw configs, secrets included, for provisioning.)

        :return:
        """

        result = self.get_optional("_plugins/_notifications/configs", {"max_items": "1000"})
        if is_not_available(result):
            return result
        return sorted(({"config_id": item.get("config_id"), "config": mask_channel(item.get("config") or {})} for item in result.get("config_list") or []),
                      key=lambda item: str(item["config_id"]))

    def search_monitors(self, size: int = 1000, offset: int = 0) -> dict[str, Any]:
        """
        The alerting monitors (full definitions): {"total", "monitors": [{"id", ...definition}]}.

        :param size:
        :param offset:
        :return:
        """

        result = self.get_json("_plugins/_alerting/monitors/_search", method="POST",
                               body={"query": {"exists": {"field": "monitor"}}, "size": size, "from": offset,
                                     "sort": [{"monitor.name.keyword": {"order": "asc", "unmapped_type": "keyword"}}]})
        hits = result.get("hits") or {}
        return {"total": (hits.get("total") or {}).get("value"), "monitors": [{"id": hit.get("_id"), **(hit.get("_source") or {})} for hit in hits.get("hits") or []]}

    def execute_monitor_dry_run(self, monitor_id: str, period_end: int | None = None) -> Any:
        """
        Run a monitor without its actions (no notification is sent): input results, trigger results, errors.

        :param monitor_id:
        :param period_end: epoch milliseconds the run's window ends at, None - now
        :return: the run, or not_available
        """

        params = {"dryrun": "true", **({"period_end": str(period_end)} if period_end is not None else {})}
        return self.get_optional(f"_plugins/_alerting/monitors/{monitor_id}/_execute", params, method="POST", body={})

    @staticmethod
    def mapping_hash(mappings: dict[str, Any]) -> str:
        """
        The hash of one index's mappings (equal mappings, equal hashes).

        :param mappings:
        :return:
        """

        return json_sha256(mappings)[:16]
