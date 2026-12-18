"""
MCP tools of horey.grafana_api. Loaded by horey.mcp, see mcp/README.md.
"""

from typing import TYPE_CHECKING, Any

from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.grafana_api_configuration_policy import GrafanaAPIConfigurationPolicy
from horey.grafana_api.receiver import Receiver

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry


def _title_and_uid(dict_src: dict[str, Any]) -> dict[str, Any]:
    """
    Dashboards and folders come from the Kubernetes style API: uid in metadata.name, title in spec.title.
    """

    metadata = dict_src.get("metadata") or {}
    spec = dict_src.get("spec") or {}
    annotations = metadata.get("annotations") or {}
    return {"uid": metadata.get("name"), "title": spec.get("title"),
            "folder_uid": annotations.get("grafana.app/folder")}


def summarize_query_response(response: dict[str, Any], max_rows: int) -> dict[str, Any]:
    """
    /api/ds/query response to compact frames: per refId the frames with name, labels, columns, the row count,
    min/max/avg/last of the numeric columns and the newest max_rows rows.

    :param response:
    :param max_rows:
    :return:
    """

    ret = {}
    for ref_id, result in (response.get("results") or {}).items():
        frames = []
        for frame in result.get("frames") or []:
            fields = (frame.get("schema") or {}).get("fields") or []
            values = (frame.get("data") or {}).get("values") or []
            rows = [list(row) for row in zip(*values)] if values else []
            frame_dict = {"name": (frame.get("schema") or {}).get("name"),
                          "columns": [field.get("name") for field in fields],
                          "labels": [field.get("labels") for field in fields if field.get("labels")],
                          "row_count": len(rows)}
            stats = {}
            for field, column in zip(fields, values):
                numbers = [value for value in column or [] if isinstance(value, (int, float))
                           and not isinstance(value, bool)]
                if field.get("type") == "number" and numbers:
                    stats[field.get("name")] = {"min": min(numbers), "max": max(numbers),
                                                "avg": sum(numbers) / len(numbers), "last": numbers[-1]}
            if stats:
                frame_dict["stats"] = stats
            frame_dict["truncated"] = len(rows) > max_rows
            frame_dict["rows"] = rows[-max_rows:] if max_rows else []
            frames.append(frame_dict)
        ret[ref_id] = {"frames": frames}
        if result.get("error"):
            ret[ref_id]["error"] = result["error"]
    return ret


def summarize_dashboard(dashboard: dict[str, Any], meta: dict[str, Any], url: str) -> dict[str, Any]:
    """
    Dashboard JSON model to the parts needed to understand it: variables and panels with their queries and
    thresholds.

    :param dashboard:
    :param meta:
    :param url:
    :return:
    """

    variables = [{"name": variable.get("name"), "type": variable.get("type"), "query": variable.get("query"),
                  "datasource": variable.get("datasource"),
                  "current": (variable.get("current") or {}).get("value"),
                  "multi": variable.get("multi"), "include_all": variable.get("includeAll")}
                 for variable in (dashboard.get("templating") or {}).get("list", [])]
    panels = []
    for panel in GrafanaAPI.iterate_panels(dashboard.get("panels")):
        field_defaults = (panel.get("fieldConfig") or {}).get("defaults") or {}
        panels.append({"id": panel.get("id"), "title": panel.get("title"), "type": panel.get("type"),
                       "datasource": panel.get("datasource"), "unit": field_defaults.get("unit"),
                       "thresholds": field_defaults.get("thresholds"),
                       "targets": [{key: value for key, value in target.items() if key not in ["datasource"]}
                                   for target in panel.get("targets") or []]})
    return {"uid": dashboard.get("uid"), "title": dashboard.get("title"), "url": url,
            "folder": meta.get("folderTitle"), "folder_uid": meta.get("folderUid"),
            "tags": dashboard.get("tags"), "time": dashboard.get("time"), "refresh": dashboard.get("refresh"),
            "updated": meta.get("updated"), "version": dashboard.get("version"),
            "variables": variables, "panels": panels}


def summarize_alert_rule(rule: AlertRule) -> dict[str, Any]:
    """
    Alert rule to a compact view: identity, folder, group, evaluation settings and the expressions.

    :param rule:
    :return:
    """

    spec = rule.spec or {}
    return {"uid": rule.name, "title": rule.title, "folder_uid": rule.folder_uid, "group": rule.group,
            "group_index": rule.group_index, "paused": bool(spec.get("paused")),
            "interval": (spec.get("trigger") or {}).get("interval"), "for": spec.get("for"),
            "no_data_state": spec.get("noDataState"), "exec_err_state": spec.get("execErrState"),
            "labels": spec.get("labels") or {}, "annotations": spec.get("annotations") or {},
            "notification_settings": spec.get("notificationSettings"),
            "expressions": {ref_id: {"datasource_uid": expression.get("datasourceUID"),
                                     "source": bool(expression.get("source")),
                                     "relative_time_range": expression.get("relativeTimeRange"),
                                     "model": expression.get("model")}
                            for ref_id, expression in (spec.get("expressions") or {}).items()}}


def summarize_receiver(receiver: Receiver) -> dict[str, Any]:
    """
    Contact point to a compact view: identity, provenance, usage and the integrations. The API never returns secret
    setting values: secure_fields lists only the setting paths that have one stored.

    :param receiver:
    :return:
    """

    return {"uid": receiver.name, "title": receiver.title, "provenance": receiver.provenance or "none",
            "in_use": {"routes": receiver.in_use_routes, "rules": receiver.in_use_rules},
            "integrations": [{"uid": integration.get("uid"), "type": integration.get("type"),
                              "version": integration.get("version"),
                              "disable_resolve_message": bool(integration.get("disableResolveMessage")),
                              "secure_fields": sorted(path for path, stored in (integration.get("secureFields") or {}).items()
                                                      if stored is True),
                              "settings": integration.get("settings") or {}}
                             for integration in receiver.integrations]}


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def grafana_api(configuration_name: str | None) -> GrafanaAPI:
        return GrafanaAPI(registry.get_configuration(GrafanaAPIConfigurationPolicy, configuration_name))

    @registry.tool(read_only=True)
    def list_dashboards(title_contains: str = "", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Grafana dashboards: uid, title, folder uid. Optional title substring filter."""
        dashboards = [_title_and_uid(dashboard.dict_src) for dashboard in grafana_api(configuration_name).init_dashboards()]
        return [dashboard for dashboard in dashboards if title_contains.lower() in (dashboard["title"] or "").lower()]

    @registry.tool(read_only=True)
    def list_folders(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Grafana dashboard folders: uid, title, parent folder uid."""
        return [_title_and_uid(folder.dict_src) for folder in grafana_api(configuration_name).init_folders()]

    @registry.tool(read_only=True)
    def list_datasources(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Grafana data sources: uid, name, type, url, database, default. Credentials are not returned."""
        fields = ["id", "uid", "name", "type", "url", "database", "isDefault"]
        return [{field: datasource.dict_src.get(field) for field in fields}
                for datasource in grafana_api(configuration_name).init_datasources()]

    @registry.tool(read_only=True)
    def list_alert_rules(folder_uid: str = "", group: str = "",
                         configuration_name: str | None = None) -> dict[str, list[dict[str, Any]]]:
        """
        List the Grafana managed alert rules per folder uid: group name, rule title, uid, paused.
        Optional exact match filters: folder_uid (get the uids with list_folders) and group name. Empty - all.
        """
        ret: dict[str, list[dict[str, Any]]] = {}
        for rule in grafana_api(configuration_name).init_alert_rules(folder_uid or None, group or None):
            ret.setdefault(rule.folder_uid or "", []).append({"group": rule.group, "title": rule.title, "uid": rule.name,
                                                              "paused": bool((rule.spec or {}).get("paused"))})
        return ret

    @registry.tool(read_only=True)
    def get_alert_rule(uid: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get a Grafana managed alert rule by uid: title, folder, group, evaluation interval, pending period ("for"),
        no data and error states, labels, annotations, notification settings and the expressions (data source
        queries with their relative time ranges and server side expressions; source=true is the alert condition).
        Get the uids with list_alert_rules.
        """
        dict_src = grafana_api(configuration_name).get_alert_rule_raw(uid)
        if dict_src is None:
            raise ValueError(f"Alert rule not found: {uid}")
        return summarize_alert_rule(AlertRule(dict_src))

    @registry.tool(read_only=True)
    def list_contact_points(title: str = "", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Grafana contact points (alerting receivers), Grafana's default one included. Each: uid, title,
        provenance ("none", "api", "file" or "converted_prometheus"), in_use (the number of notification policies
        "routes" and alert rules "rules" using it) and the integrations (uid, type, version, disable_resolve_message,
        settings). Optional exact title filter. Secret setting values are never returned: secure_fields lists the
        setting paths that have a stored secret.
        """
        return [summarize_receiver(receiver) for receiver in grafana_api(configuration_name).init_receivers(title or None)]

    @registry.tool(read_only=True)
    def get_contact_point(uid: str = "", title: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get a Grafana contact point (alerting receiver) by uid or by exact title, exactly one of them. Returns the
        list_contact_points item: uid, title, provenance, in_use counts and the integrations with their settings.
        Secret setting values are never returned: secure_fields lists the setting paths that have a stored secret.
        Alert rules reference contact points by title (notification_settings.receiver of get_alert_rule).
        """
        if bool(uid) == bool(title):
            raise ValueError("Pass exactly one of uid and title")
        api = grafana_api(configuration_name)
        if uid:
            dict_src = api.get_receiver_raw(uid)
            receiver = None if dict_src is None else Receiver(dict_src)
        else:
            receiver = api.find_receiver_by_title(title)
        if receiver is None:
            raise ValueError(f"Contact point not found: {uid or title}")
        return summarize_receiver(receiver)

    @registry.tool(read_only=True)
    def get_dashboard(uid: str, raw: bool = False, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get a Grafana dashboard by uid: title, link, folder, variables (with current values) and panels (id, title,
        type, data source, unit, thresholds, queries). raw=True returns the full dashboard JSON model instead.
        Use the panel id with get_panel_data.
        """
        api = grafana_api(configuration_name)
        response = api.get_dashboard(uid)
        url = api.get_dashboard_url(uid, dashboard_meta=response.get("meta") or {})
        if raw:
            return {"url": url, "meta": response.get("meta"), "dashboard": response.get("dashboard")}
        return summarize_dashboard(response.get("dashboard") or {}, response.get("meta") or {}, url)

    @registry.tool(read_only=True)
    def query_datasource(datasource_uid: str, query: str, time_from: str = "now-1h", time_to: str = "now",
                         extra: dict[str, Any] | None = None, max_data_points: int = 1000, max_rows: int = 100,
                         configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run a query through a Grafana data source (POST /api/ds/query) and return compact frames: columns,
        labels, row count, min/max/avg/last of the numeric columns and the newest max_rows rows.
        query: InfluxQL or Flux (influxdb), SQL (mysql/postgres/mssql), PromQL (prometheus), LogQL (loki), placed
        in the field the data source type expects. InfluxQL may use $timeFilter and $__interval.
        time_from / time_to: "now-6h", "now", or epoch milliseconds.
        extra: more data source specific query fields, e.g. CloudWatch {"namespace": ..., "metricName": ...,
        "dimensions": ..., "statistic": ..., "region": ...}. Get the uids with list_datasources.
        """
        api = grafana_api(configuration_name)
        datasource = api.get_datasource(datasource_uid)
        request = api.build_query(datasource, query, extra=extra)
        request["maxDataPoints"] = max_data_points
        response = api.query_datasources([request], time_from=time_from, time_to=time_to)
        return {"datasource": {"uid": datasource.get("uid"), "name": datasource.get("name"),
                               "type": datasource.get("type")},
                "results": summarize_query_response(response, max_rows)}

    @registry.tool(read_only=True)
    def get_panel_data(dashboard_uid: str, panel_id: int, time_from: str = "now-1h", time_to: str = "now",
                       variables: dict[str, Any] | None = None, max_rows: int = 100,
                       configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run a dashboard panel's own queries and return compact frames (as query_datasource). The dashboard
        template variables take their current values, override them with variables, e.g. {"host": "host-horey"}
        or {"host": ["host-horey-1", "host-horey-2"]}. Get the panel ids with get_dashboard.
        """
        panel, queries, response = grafana_api(configuration_name).get_panel_data(
            dashboard_uid, panel_id, time_from=time_from, time_to=time_to, variables=variables)
        return {"panel": {"id": panel.get("id"), "title": panel.get("title"), "type": panel.get("type")},
                "queries": [{key: value for key, value in query.items() if key not in ["maxDataPoints"]}
                            for query in queries],
                "results": summarize_query_response(response, max_rows)}

    @registry.tool(read_only=True)
    def list_alert_states(state: str = "", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Grafana managed alert rules with their evaluation state: folder, group, rule name, state
        (firing/pending/inactive/recovering), health, last error, last evaluation and the active alert instances
        (labels, state, active since, value). state: filter, e.g. "firing". Empty - all rules.
        """
        ret = []
        for group in grafana_api(configuration_name).get_alert_rule_states():
            for rule in group.get("rules", []):
                if state and rule.get("state") != state:
                    continue
                ret.append({"folder": group.get("file"), "group": group.get("name"), "name": rule.get("name"),
                            "uid": (rule.get("labels") or {}).get("__alert_rule_uid__") or rule.get("uid"),
                            "state": rule.get("state"), "health": rule.get("health"),
                            "last_error": rule.get("lastError") or None,
                            "last_evaluation": rule.get("lastEvaluation"),
                            "alerts": [{"labels": alert.get("labels"), "state": alert.get("state"),
                                        "active_at": alert.get("activeAt"), "value": alert.get("value")}
                                       for alert in rule.get("alerts") or []]})
        return ret

    @registry.tool(read_only=True)
    def get_dashboard_url(uid: str = "", configuration_name: str | None = None) -> str:
        """Get a working link to a Grafana dashboard by uid. Empty uid - the Grafana base URL."""
        return grafana_api(configuration_name).get_dashboard_url(uid or None)
