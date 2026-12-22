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
from horey.snapshot_contract.output import truncate_strings

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

DOWNLOADS_DIR_PATH = Path(tempfile.gettempdir()) / "horey_mcp" / "opensearch_api"
# The tools' timeout per request (the library default is 60 s).
MCP_REQUEST_TIMEOUT_SECONDS = 30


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
    def list_monitors(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the alerting monitors: id, name, type, enabled, schedule, trigger names."""
        api = opensearch_api(configuration_name)
        api.init_monitors()
        return [{"id": monitor.id, "name": monitor.name, "monitor_type": monitor.monitor_type,
                 "enabled": monitor.enabled, "schedule": monitor.schedule,
                 "triggers": [registry.to_jsonable(trigger) for trigger in monitor.triggers or []]}
                for monitor in api.monitors]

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
               aggregations: dict[str, Any] | None = None, max_string_length: int = 2000,
               configuration_name: str | None = None) -> dict[str, Any]:
        """
        Search documents (e.g. logs) in an index or index pattern, e.g. "logs-horey-*".
        query: Lucene query string, e.g. 'host:"host-horey" AND level:ERROR', or a query DSL clause dict,
        empty - all documents. time_from / time_to: ISO 8601, epoch millis or date math ("now-1h"), applied as a
        range filter on time_field, None - no bound. size: hits to return (0 - aggregations only, max 500).
        sort: default newest first. fields: _source fields to return, None - all.
        aggregations: aggs DSL, e.g. errors per host per 5 minutes:
        {"per_host": {"terms": {"field": "host.keyword"},
                      "aggs": {"per_5m": {"date_histogram": {"field": "@timestamp", "fixed_interval": "5m"}}}}}.
        Long strings are cut at max_string_length. Use get_index_mapping for the field names.
        """
        response = opensearch_api(configuration_name).search(
            index, query=query, time_field=time_field, time_from=time_from, time_to=time_to, size=min(size, 500),
            sort=sort, source_fields=fields, aggregations=aggregations)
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
    def get_index_mapping(index: str, field_contains: str = "",
                          configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get the field names and types of an index or index pattern, merged over the matching indices
        (a list of types where the indices disagree). field_contains: substring filter on the field path.
        """
        fields = opensearch_api(configuration_name).get_index_mapping_fields(index)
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
