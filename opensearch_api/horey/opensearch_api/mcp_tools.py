"""
MCP tools of horey.opensearch_api. Loaded by horey.mcp, see mcp/README.md.

Every tool uses a read-only client (OpensearchAPI.check_read_only): a request that could change OpenSearch is refused
before it is sent. Requests time out after MCP_REQUEST_TIMEOUT_SECONDS; 429 and 5xx answers are retried with backoff.
"""

import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from horey.opensearch_api.opensearch_api import OpensearchAPI
from horey.opensearch_api.opensearch_api_configuration_policy import OpensearchAPIConfigurationPolicy
from horey.opensearch_api.opensearch_reads import SAVED_OBJECT_TYPES
from horey.snapshot_contract.output import MAX_OUTPUT_CHARACTERS, check_limit, check_offset, fit_to_size, output_size, truncate_strings

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

DOWNLOADS_DIR_PATH = Path(tempfile.gettempdir()) / "horey_mcp" / "opensearch_api"
# The tools' timeout per request (the library default is 60 s).
MCP_REQUEST_TIMEOUT_SECONDS = 30


def compact_monitor(monitor: dict[str, Any]) -> dict[str, Any]:
    """
    A monitor in one line: id, name, type, enabled, schedule, its triggers' names and severities.

    :param monitor:
    :return:
    """

    triggers = [next(iter(trigger.values())) if isinstance(trigger, dict) and len(trigger) == 1 else trigger for trigger in monitor.get("triggers") or []]
    return {"id": monitor.get("id"), "name": monitor.get("name"), "monitor_type": monitor.get("monitor_type"), "enabled": monitor.get("enabled"),
            "schedule": monitor.get("schedule"), "triggers": [{"name": (trigger or {}).get("name"), "severity": (trigger or {}).get("severity")}
                                                              for trigger in triggers]}


def fit_items(items: dict[str, Any], key: str = "items") -> dict[str, Any]:
    """
    A mapping of items as an output under MAX_OUTPUT_CHARACTERS: the last items dropped, "truncated" set.

    :param items:
    :param key:
    :return: {key: {...}, "count", "truncated"}
    """

    names = list(items)
    result: dict[str, Any] = {"count": len(names), key: dict(items), "truncated": False}
    while names and output_size(result) > MAX_OUTPUT_CHARACTERS:
        names = names[:len(names) * 3 // 4]
        result[key] = {name: items[name] for name in names}
        result["truncated"] = True
    return result


def search_result(response: dict[str, Any], max_string_length: int) -> dict[str, Any]:
    """
    A search response as the search tool returns it: totals, took, timed_out, the hits with long strings cut, and the
    aggregations when there are any.

    :param response:
    :param max_string_length:
    :return:
    """

    hits = response.get("hits") or {}
    ret = {"total": (hits.get("total") or {}).get("value"),
           "total_relation": (hits.get("total") or {}).get("relation"), "took_ms": response.get("took"),
           "timed_out": response.get("timed_out"),
           "hits": [{"_index": hit.get("_index"), "_id": hit.get("_id"),
                     "_source": truncate_strings(hit.get("_source"), max_string_length)}
                    for hit in hits.get("hits") or []]}
    if response.get("aggregations"):
        ret["aggregations"] = response["aggregations"]
    return ret


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def opensearch_api(configuration_name: str | None) -> OpensearchAPI:
        return OpensearchAPI(registry.get_configuration(OpensearchAPIConfigurationPolicy, configuration_name), read_only=True,
                             request_timeout=MCP_REQUEST_TIMEOUT_SECONDS)

    @registry.tool(read_only=True)
    def get_cluster_health(configuration_name: str | None = None) -> dict[str, Any]:
        """Get the OpenSearch cluster health: status (green/yellow/red), nodes, shards."""
        return opensearch_api(configuration_name).get("_cluster/health")

    @registry.tool(read_only=True)
    def list_indices(pattern: str = "*", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the indices matching a pattern: name, health, status, documents count, size."""
        indices = opensearch_api(configuration_name).get(f"_cat/indices/{pattern}?format=json&bytes=b&s=index")
        return [{"index": index.get("index"), "health": index.get("health"), "status": index.get("status"),
                 "docs_count": index.get("docs.count"), "size_bytes": index.get("store.size")} for index in indices]

    @registry.tool(read_only=True)
    def list_monitors(compact: bool = True, limit: int = 100, offset: int = 0, configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the alerting monitors, a page at a time: compact (id, name, type, enabled, schedule, trigger names and
        severities) or full definitions (inputs and triggers, long strings cut). Pages: limit (1 to 1000), offset,
        next_offset; the output is cut to stay small (truncated).
        """
        check_limit(limit, 1000)
        check_offset(offset)
        result = opensearch_api(configuration_name).search_monitors(size=limit, offset=offset)
        monitors = [compact_monitor(monitor) if compact else truncate_strings(monitor, 500) for monitor in result["monitors"]]
        output = fit_to_size({"total": result["total"], "offset": offset, "monitors": monitors}, "monitors")
        end = offset + len(output["monitors"])
        output["next_offset"] = end if result["total"] and end < result["total"] else None
        output.setdefault("truncated", False)
        return output

    @registry.tool(read_only=True)
    def list_index_management_policies(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the index state management (ISM) policies: id, description, default state, states, index patterns."""
        api = opensearch_api(configuration_name)
        api.init_index_management_policies()
        return [{"id": policy.id, "description": policy.description, "default_state": policy.default_state,
                 "states": [(state or {}).get("name") for state in policy.states or []],
                 "ism_template": registry.to_jsonable(policy.ism_template)}
                for policy in api.index_management_policies]

    @registry.tool(read_only=True)
    def list_index_templates(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the composable index templates: name, index patterns, priority."""
        templates = opensearch_api(configuration_name).get("_index_template").get("index_templates", [])
        return [{"name": template.get("name"),
                 "index_patterns": (template.get("index_template") or {}).get("index_patterns"),
                 "priority": (template.get("index_template") or {}).get("priority")} for template in templates]

    @registry.tool(read_only=True)
    def list_notification_channels(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the notification channels: id, name, type, enabled."""
        return [{"id": channel.get("config_id"), "name": channel.get("name"), "type": channel.get("config_type"),
                 "enabled": channel.get("is_enabled")} for channel in opensearch_api(configuration_name).init_notification_channels()]

    @registry.tool(read_only=True)
    def search(index: str, query: str | dict[str, Any] | None = None, time_from: str | None = "now-1h",  # pylint: disable= too-many-arguments, too-many-positional-arguments
               time_to: str | None = "now", time_field: str = "@timestamp", size: int = 20,
               sort: list[Any] | None = None, fields: list[str] | None = None,
               aggregations: dict[str, Any] | None = None, max_string_length: int = 2000, timeout_seconds: int | None = None,
               request_cache: bool | None = None, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Search documents (e.g. logs) in an index or index pattern, e.g. "logs-horey-*".
        query: Lucene query string, e.g. 'host:"host-horey" AND level:ERROR', or a query DSL clause dict,
        empty - all documents. time_from / time_to: ISO 8601, epoch millis or date math ("now-1h"), applied as a
        range filter on time_field, None - no bound. size: hits to return (0 - aggregations only, max 500).
        sort: default newest first. fields: _source fields to return, None - all.
        aggregations: aggs DSL, e.g. errors per host per 5 minutes:
        {"per_host": {"terms": {"field": "host.keyword"},
                      "aggs": {"per_5m": {"date_histogram": {"field": "@timestamp", "fixed_interval": "5m"}}}}}.
        Long strings are cut at max_string_length. Use get_index_mapping for the field names. timeout_seconds: the
        search's own timeout (partial results after it, timed_out true). request_cache: use or skip the shard request
        cache (None - the index default). time_from / time_to as epoch millis reproduce a snapshot's window exactly.
        """
        return search_result(opensearch_api(configuration_name).search(
            index, query=query, time_field=time_field, time_from=time_from, time_to=time_to, size=min(size, 500),
            sort=sort, source_fields=fields, aggregations=aggregations, timeout=f"{int(timeout_seconds)}s" if timeout_seconds else None,
            request_cache=request_cache), max_string_length)

    @registry.tool(read_only=True)
    def count(index: str, query: str | dict[str, Any] | None = None, time_from: str | None = "now-1h",  # pylint: disable= too-many-arguments, too-many-positional-arguments
              time_to: str | None = "now", time_field: str = "@timestamp",
              configuration_name: str | None = None) -> int:
        """
        Count the documents matching a query in an index or index pattern, e.g. to spot a log volume spike or an
        error burst. Parameters as in search.
        """
        return opensearch_api(configuration_name).count(index, query=query, time_field=time_field,
                                                        time_from=time_from, time_to=time_to)

    @registry.tool(read_only=True)
    def get_index_mapping(index: str, field_contains: str = "", raw: bool = False,
                          configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get the field names and types of an index or index pattern, merged over the matching indices
        (a list of types where the indices disagree). field_contains: substring filter on the field path.
        raw=True: the full mappings per index (dynamic templates, analyzers, ignore_above, _meta) with a hash per
        index (equal hashes, equal mappings); indices are dropped from the end to stay small (truncated).
        """
        api = opensearch_api(configuration_name)
        if raw:
            mappings = api.get_index_mappings(index)
            items = [{"index": name, "hash": api.mapping_hash(mapping), "mappings": mapping} for name, mapping in mappings.items()]
            return fit_to_size({"count": len(items), "indices": items}, "indices")
        fields = api.get_index_mapping_fields(index)
        return {path: field_type for path, field_type in fields.items() if field_contains in path}

    @registry.tool(destructive=True, idempotent=True)
    def download_logs(index: str, query: str | dict[str, Any], file_name: str, time_from: str | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                      time_to: str | None = None, time_field: str = "@timestamp", fields: list[str] | None = None,
                      max_documents: int = 100000, overwrite: bool = False,
                      configuration_name: str | None = None) -> dict[str, Any]:
        """
        Export all the documents matching a query to a local NDJSON file (one document per line, oldest first),
        for result sets too large for search, e.g. every log line of a session or job:
        query='"11111111-2222-3333-4444-555555555555"' or 'job_id:"job-horey"'.
        file_name: a file name (no directories), written to the horey_mcp/opensearch_api directory in the system
        temp directory. Returns the path, the documents count and the size in bytes.
        """
        if not re.fullmatch(r"[A-Za-z0-9._-]+", file_name) or file_name.startswith("."):
            raise ValueError(f"file_name must be a plain file name: {file_name}")
        DOWNLOADS_DIR_PATH.mkdir(parents=True, exist_ok=True)
        file_path = DOWNLOADS_DIR_PATH / file_name
        if file_path.exists() and not overwrite:
            raise FileExistsError(f"{file_path} exists, set overwrite=True to replace it")
        written = opensearch_api(configuration_name).download_documents(
            file_path, index, query=query, time_field=time_field, time_from=time_from, time_to=time_to,
            source_fields=fields, max_documents=max_documents)
        return {"file_path": str(file_path), "documents": written, "size_bytes": file_path.stat().st_size,
                "truncated": written >= max_documents}

    @registry.tool(read_only=True)
    def get_monitor(monitor_id: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get an alerting monitor definition: name, type, enabled, schedule, inputs (the queries and indices it runs)
        and triggers (severity, condition, actions). Get the ids with list_monitors.
        """
        monitor = opensearch_api(configuration_name).get_monitor(monitor_id)
        return {"id": monitor_id, "name": monitor.get("name"), "monitor_type": monitor.get("monitor_type"),
                "enabled": monitor.get("enabled"), "schedule": monitor.get("schedule"),
                "last_update_time": monitor.get("last_update_time"), "inputs": monitor.get("inputs"),
                "triggers": monitor.get("triggers")}

    @registry.tool(read_only=True)
    def list_alerts(alert_state: str = "ACTIVE", monitor_id: str = "", size: int = 100,
                    configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the alerting plugin alerts, newest first: monitor, trigger, state, severity, start / last notification /
        end time (epoch millis), error message. alert_state: ALL, ACTIVE, ACKNOWLEDGED, COMPLETED, ERROR, DELETED.
        """
        alerts = opensearch_api(configuration_name).get_alerts(alert_state=alert_state, monitor_id=monitor_id or None,
                                                               size=size)
        return [{"id": alert.get("id"), "monitor_id": alert.get("monitor_id"),
                 "monitor_name": alert.get("monitor_name"), "trigger_name": alert.get("trigger_name"),
                 "state": alert.get("state"), "severity": alert.get("severity"),
                 "start_time": alert.get("start_time"), "last_notification_time": alert.get("last_notification_time"),
                 "end_time": alert.get("end_time"), "acknowledged_time": alert.get("acknowledged_time"),
                 "error_message": alert.get("error_message")} for alert in alerts]

    register_inspection_tools(registry, opensearch_api)


def security_tool_of(opensearch_api: Any, kind: str, what: str) -> Any:
    """
    A tool listing one kind of the security plugin's objects (its schema has only configuration_name).

    :param opensearch_api: the client per configuration
    :param kind: roles, rolesmapping, internalusers, tenants, actiongroups
    :param what: the description
    :return:
    """

    def security_tool(configuration_name: str | None = None) -> dict[str, Any]:
        result = opensearch_api(configuration_name).list_security(kind)
        return result if result.get("not_available") else fit_items(result, "items")

    security_tool.__doc__ = f"The security plugin's {what}; not_available when the security API does not answer."
    return security_tool


def register_inspection_tools(registry: "MCPToolsRegistry", opensearch_api: Any) -> None:  # pylint: disable= too-many-statements, too-many-locals
    """
    The raw read-only inspection tools (also named by the snapshot findings' next steps).

    :param registry:
    :param opensearch_api: the client per configuration
    :return:
    """

    @registry.tool(read_only=True)
    def get_cluster_info(configuration_name: str | None = None) -> dict[str, Any]:
        """GET /: the cluster name and uuid, the node answering, the version (number, distribution, build type, Lucene)."""
        return opensearch_api(configuration_name).get_cluster_info()

    @registry.tool(read_only=True)
    def get_cluster_settings(include_defaults: bool = False, setting_contains: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """
        The cluster settings, flat: persistent, transient and (include_defaults) defaults. setting_contains filters the
        setting names.
        """
        settings = opensearch_api(configuration_name).get_cluster_settings(include_defaults)
        return fit_items({scope: {name: value for name, value in (values or {}).items() if setting_contains in name}
                          for scope, values in settings.items()}, "settings")

    @registry.tool(read_only=True)
    def list_nodes(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """The nodes: id, name, version, roles, plugins (name, version), JVM version."""
        return opensearch_api(configuration_name).list_nodes()

    @registry.tool(read_only=True)
    def get_nodes_stats(metrics: list[str] | None = None, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Node statistics, default jvm (heap pressure), thread_pool (queues, rejections), breaker (trips) and fs (disk);
        metrics: any of OpenSearch's node stats metrics.
        """
        stats = opensearch_api(configuration_name).get_nodes_stats(tuple(metrics) if metrics else ("jvm", "thread_pool", "breaker", "fs"))
        return fit_items(stats.get("nodes") or {}, "nodes")

    @registry.tool(read_only=True)
    def list_plugins(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """The plugins of every node: node, component, version."""
        return opensearch_api(configuration_name).list_plugins()

    @registry.tool(read_only=True)
    def list_shards(index: str = "", state: str = "", limit: int = 500, configuration_name: str | None = None) -> dict[str, Any]:
        """
        The shards (of an index or pattern): index, shard, prirep, state, node, unassigned reason. state filters, e.g.
        UNASSIGNED. Up to limit (1 to 5000) shards.
        """
        check_limit(limit, 5000)
        shards = [shard for shard in opensearch_api(configuration_name).list_shards(index) if not state or shard.get("state") == state]
        return fit_to_size({"count": len(shards), "shards": shards[:limit], "truncated": len(shards) > limit}, "shards")

    @registry.tool(read_only=True)
    def explain_allocation(configuration_name: str | None = None) -> dict[str, Any]:
        """Why the first unassigned shard is not allocated ({"unassigned_shards": false} when every shard is allocated)."""
        return truncate_strings(opensearch_api(configuration_name).explain_allocation(), 2000)

    @registry.tool(read_only=True)
    def get_index_settings(index: str, configuration_name: str | None = None) -> dict[str, Any]:
        """The settings of the indices of a pattern, flat (shards, replicas, refresh, codec, lifecycle, version.created)."""
        return fit_items(opensearch_api(configuration_name).get_index_settings(index), "indices")

    @registry.tool(read_only=True)
    def get_index_stats(index: str, configuration_name: str | None = None) -> dict[str, Any]:
        """Documents, deleted documents, store size and segments (primaries) of the indices of a pattern, with health and status."""
        return fit_items(opensearch_api(configuration_name).get_index_stats(index), "indices")

    @registry.tool(read_only=True)
    def list_aliases(index: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """The aliases of every index (or of a pattern)."""
        return fit_items(opensearch_api(configuration_name).list_aliases(index), "indices")

    @registry.tool(read_only=True)
    def list_data_streams(configuration_name: str | None = None) -> dict[str, Any]:
        """The data streams (not_available when the cluster has no data stream API)."""
        result = opensearch_api(configuration_name).list_data_streams()
        return result if isinstance(result, dict) else fit_to_size({"count": len(result), "data_streams": result}, "data_streams")

    @registry.tool(read_only=True)
    def get_index_templates(name_contains: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """Every index template with its full body: composable, component and legacy. name_contains filters the names."""
        templates = opensearch_api(configuration_name).get_index_templates()
        selected = {kind: {name: body for name, body in values.items() if name_contains in str(name)} if isinstance(values, dict) and not values.get("not_available")
                    else values for kind, values in templates.items()}
        return fit_items(selected, "templates")

    @registry.tool(read_only=True)
    def get_index_management_policy(policy_id: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """One index state management policy in full (states, actions, transitions, ISM templates), or every policy."""
        return truncate_strings(opensearch_api(configuration_name).get_index_management_policy(policy_id), 2000)

    @registry.tool(read_only=True)
    def explain_index_management(index: str, configuration_name: str | None = None) -> dict[str, Any]:
        """The ISM state of the indices of a pattern: policy, state, action, whether it failed and why."""
        result = opensearch_api(configuration_name).explain_index_management(index)
        return result if result.get("not_available") else fit_items({name: value for name, value in result.items() if isinstance(value, dict)}, "indices")

    @registry.tool(read_only=True)
    def list_index_management_jobs(configuration_name: str | None = None) -> dict[str, Any]:
        """Rollup jobs, transforms and snapshot management policies (each not_available when the plugin does not answer)."""
        return truncate_strings(opensearch_api(configuration_name).list_index_management_jobs(), 1000)

    @registry.tool(read_only=True)
    def list_tasks(configuration_name: str | None = None) -> dict[str, Any]:
        """The running tasks (action, running time, cancellable) and the pending cluster tasks."""
        return fit_to_size(opensearch_api(configuration_name).list_tasks(), "tasks")

    @registry.tool(read_only=True)
    def list_snapshot_repositories(configuration_name: str | None = None) -> dict[str, Any]:
        """The snapshot repositories: type and settings (without secrets)."""
        return opensearch_api(configuration_name).list_snapshot_repositories()

    @registry.tool(read_only=True)
    def list_snapshots(repository: str, limit: int = 20, configuration_name: str | None = None) -> list[dict[str, Any]]:
        """The newest snapshots of a repository: name, state, start / end time (epoch millis), index count."""
        check_limit(limit, 500)
        return opensearch_api(configuration_name).list_snapshots(repository, limit)

    for kind, tool_name, what in (("roles", "list_security_roles", "the roles (cluster, index and tenant permissions)"),
                                  ("rolesmapping", "list_security_role_mappings", "the role mappings (users, backend roles, hosts)"),
                                  ("internalusers", "list_security_users", "the internal users (backend roles, attributes; never the password hashes)"),
                                  ("tenants", "list_security_tenants", "the tenants"),
                                  ("actiongroups", "list_security_action_groups", "the action groups")):
        registry.tool(name=tool_name, read_only=True)(security_tool_of(opensearch_api, kind, what))

    @registry.tool(read_only=True)
    def list_saved_objects(object_type: str, tenant: str = "", per_page: int = 100, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Dashboards saved objects of a type (index-pattern, search, visualization, dashboard) of a tenant (default: the
        user's): id, title, migration version, updated. Up to per_page (1 to 1000) objects.
        """
        if object_type not in SAVED_OBJECT_TYPES:
            raise ValueError(f"object_type must be one of {SAVED_OBJECT_TYPES}, got {object_type!r}")
        check_limit(per_page, 1000)
        result = opensearch_api(configuration_name).list_saved_objects(object_type, tenant, per_page)
        return result if result.get("not_available") else fit_to_size(result, "saved_objects")

    @registry.tool(read_only=True)
    def get_notification_channels(configuration_name: str | None = None) -> dict[str, Any]:
        """The notification channels: id, name, type, enabled, with their URLs and tokens as host + sha256 (never the secret)."""
        result = opensearch_api(configuration_name).get_masked_notification_channels()
        return result if isinstance(result, dict) else fit_to_size({"count": len(result), "channels": result}, "channels")

    @registry.tool(read_only=True)
    def execute_monitor_dry_run(monitor_id: str, period_end: int | None = None, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run a monitor without its actions (dry run: no notification is sent) and return its input and trigger results
        and errors. period_end (epoch millis) replays a past window, e.g. a snapshot's anchor.
        """
        return truncate_strings(opensearch_api(configuration_name).execute_monitor_dry_run(monitor_id, period_end), 2000)
