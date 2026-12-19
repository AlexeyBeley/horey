"""
MCP tools of horey.grafana_api. Loaded by horey.mcp, see mcp/README.md.

Every tool is read only: GET requests, or POST to the endpoints that query or evaluate and change nothing (/api/ds/query,
/api/v1/eval). The results are formatted by mcp_formatting: compact, size capped, without secrets or personal data.
"""

from typing import TYPE_CHECKING, Any, Callable

from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.grafana_api import GrafanaAPI, GrafanaAPIError
from horey.grafana_api.grafana_api_configuration_policy import GrafanaAPIConfigurationPolicy
from horey.grafana_api.mcp_formatting import (
    ALERT_STATES,
    EMAIL_REDACTED,
    EMAIL_REGEX,
    MAX_ROUTES,
    SCAN_DASHBOARDS,
    SILENCE_STATES,
    check_limit,
    count_routes,
    fit_to_size,
    redact_message,
    redact_route,
    redact_text,
    summarize_alert_rule,
    summarize_alertmanager_alert,
    summarize_annotation,
    summarize_dashboard,
    summarize_evaluation,
    summarize_panel_data,
    summarize_query_response_within_size,
    summarize_receiver,
    summarize_search,
    summarize_silence,
    summarize_state_history,
    summarize_time_interval,
    title_and_uid,
)
from horey.grafana_api.notification_policy import NotificationPolicyTree
from horey.grafana_api.receiver import Receiver

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

ApiFactory = Callable[[str | None], GrafanaAPI]


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def grafana_api(configuration_name: str | None) -> GrafanaAPI:
        return GrafanaAPI(registry.get_configuration(GrafanaAPIConfigurationPolicy, configuration_name))

    register_dashboard_tools(registry, grafana_api)
    register_datasource_tools(registry, grafana_api)
    register_alerting_tools(registry, grafana_api)
    register_notification_tools(registry, grafana_api)


def register_dashboard_tools(registry: "MCPToolsRegistry", grafana_api: ApiFactory) -> None:
    """
    Dashboards, panels, variables, annotations.

    :param registry:
    :param grafana_api: GrafanaAPI per configuration
    """

    @registry.tool(read_only=True)
    def list_dashboards(title_contains: str = "", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Grafana dashboards: uid, title, folder uid. Optional title substring filter."""
        dashboards = [title_and_uid(dashboard.dict_src) for dashboard in grafana_api(configuration_name).init_dashboards()]
        return [dashboard for dashboard in dashboards if title_contains.lower() in (dashboard["title"] or "").lower()]

    @registry.tool(read_only=True)
    def list_folders(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Grafana dashboard folders: uid, title, parent folder uid."""
        return [title_and_uid(folder.dict_src) for folder in grafana_api(configuration_name).init_folders()]

    @registry.tool(read_only=True)
    def get_dashboard(uid: str, raw: bool = False, panel_id: int | None = None,
                      configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get a Grafana dashboard by uid: title, link, folder, variables (with current values) and panels (id, title,
        type, data source, unit, thresholds, compact targets: refId, the query text, InfluxDB builder fields condensed,
        CloudWatch metric fields). panel_id: only that panel, with all its targets. A dashboard too large for a full
        summary lists its panels without targets (target_count): then call again with panel_id.
        raw=True returns the full dashboard JSON model instead, which can be very large (with panel_id: that panel's
        model). Use the panel id with get_panel_data.
        """
        api = grafana_api(configuration_name)
        response = api.get_dashboard(uid)
        url = api.get_dashboard_url(uid, dashboard_meta=response.get("meta") or {})
        dashboard = response.get("dashboard") or {}
        if raw:
            if panel_id is not None:
                return {"url": url, "panel": api.find_panel(dashboard, panel_id, uid)}
            return {"url": url, "meta": response.get("meta"), "dashboard": dashboard}
        return summarize_dashboard(dashboard, response.get("meta") or {}, url, panel_id=panel_id)

    @registry.tool(read_only=True)
    def get_panel_data(dashboard_uid: str, panel_id: int, time_from: str = "now-1h", time_to: str = "now",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                       variables: dict[str, Any] | None = None, max_rows: int = 100, include_queries: bool = False,
                       configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run a dashboard panel's own queries and return compact frames (as query_datasource). The dashboard template
        variables take their current values, override them with variables, e.g. {"host": "host-horey"} or
        {"host": ["host-horey-1", "host-horey-2"]}. Values are formatted for each data source as Grafana does
        (CloudWatch dimension value lists, InfluxQL / Prometheus escaped regexes, SQL quoted lists, ${var:csv} and the
        other format modifiers); $__all is resolved, or the tool says to pass the values (see get_variable_options).
        Returns: resolved_variables (the values used), results per refId with frames or an error, labelled with what the
        target shows (alias, measurement, metric), no_data_ref_ids (refIds without frames), and the compact queries of
        the refIds with no data or an error (include_queries=True: every query sent, in full). When some targets
        fail, the others' results are still returned. time_from / time_to: "now-6h", "now", epoch ms or ISO 8601.
        Get the panel ids with get_dashboard.
        """
        details = grafana_api(configuration_name).get_panel_data_details(
            dashboard_uid, panel_id, time_from=time_from, time_to=time_to, variables=variables)
        return summarize_panel_data(details, max_rows, include_queries)

    @registry.tool(read_only=True)
    def get_dashboard_url(uid: str = "", configuration_name: str | None = None) -> str:
        """Get a working link to a Grafana dashboard by uid. Empty uid - the Grafana base URL."""
        return grafana_api(configuration_name).get_dashboard_url(uid or None)

    @registry.tool(read_only=True)
    def get_variable_options(dashboard_uid: str, name: str, variables: dict[str, Any] | None = None, limit: int = 200,
                             configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the valid values of a dashboard template variable (names from get_dashboard's variables), with the other
        variables resolved: their current values plus the overrides in variables, as get_panel_data does.
        Returns options [{"text", "value"}] (limit, truncated), the saved current value and current_is_valid: false
        means the saved default is no longer a valid value, pass a valid one to get_panel_data.
        Supported: custom, constant, textbox, interval and datasource variables, and query variables of InfluxDB
        (InfluxQL), SQL and CloudWatch (regions, namespaces, metrics, dimension keys and values, log groups,
        statistics) data sources; other query variables raise an error: pass their values explicitly.
        """
        check_limit(limit, 1000)
        result = grafana_api(configuration_name).get_variable_options(dashboard_uid, name, variables=variables)
        options = [{"text": EMAIL_REGEX.sub(EMAIL_REDACTED, option["text"]), "value": EMAIL_REGEX.sub(EMAIL_REDACTED, option["value"])}
                   for option in result["options"]]
        return {**result, "options": options[:limit], "option_count": len(options), "truncated": len(options) > limit}

    @registry.tool(read_only=True)
    def search_dashboards(text: str = "", tag: str = "", limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Find dashboards by title or tag (Grafana search), and by panel title or query text, e.g. a measurement, metric
        or table name (the dashboard models are scanned, at most 100 dashboards: scan_truncated says when the scan was
        cut). Returns dashboards: uid, title, folder, tags, matched_by ("title", "tag", "panel") and the matching
        panels (id, title).
        """
        if not text and not tag:
            raise ValueError("Pass text, tag or both")
        check_limit(limit, 500)
        api = grafana_api(configuration_name)
        hits = api.search_dashboards(query=text, tag=tag, limit=limit)
        scan = api.find_dashboard_panels(text, tag=tag, max_dashboards=SCAN_DASHBOARDS) if text else None
        return summarize_search(hits, scan, text, tag, limit)

    @registry.tool(read_only=True)
    def list_annotations(time_from: str = "now-24h", time_to: str = "now", dashboard_uid: str = "",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                         panel_id: int | None = None, tags: list[str] | None = None,
                         type: str = "",  # pylint: disable= redefined-builtin
                         limit: int = 100, configuration_name: str | None = None) -> dict[str, Any]:
        """
        List Grafana annotations in a time range, to line problems up with deploys and incidents: time, time_end,
        text, tags, dashboard uid, panel id, login, and the alert state fields of alert annotations. Filters:
        dashboard_uid and panel_id (from get_dashboard), tags (all must match), type "annotation" or "alert".
        Newest first, limit, truncated. time_from / time_to: "now-24h", "now", epoch ms or ISO 8601.
        """
        check_limit(limit, 1000)
        annotations = grafana_api(configuration_name).get_annotations(time_from, time_to, dashboard_uid=dashboard_uid or None,
                                                                      panel_id=panel_id, tags=tags, annotation_type=type or None,
                                                                      limit=limit)
        ret = {"annotations": [summarize_annotation(annotation) for annotation in annotations[:limit]],
               "truncated": len(annotations) >= limit}
        return fit_to_size(ret, "annotations")


def register_datasource_tools(registry: "MCPToolsRegistry", grafana_api: ApiFactory) -> None:
    """
    Data sources, queries, health.

    :param registry:
    :param grafana_api: GrafanaAPI per configuration
    """

    @registry.tool(read_only=True)
    def list_datasources(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Grafana data sources: uid, name, type, url, database, default. Credentials are not returned."""
        fields = ["id", "uid", "name", "type", "url", "database", "isDefault"]
        return [{field: datasource.dict_src.get(field) for field in fields}
                for datasource in grafana_api(configuration_name).init_datasources()]

    @registry.tool(read_only=True)
    def query_datasource(datasource_uid: str, query: str, time_from: str = "now-1h", time_to: str = "now",
                         extra: dict[str, Any] | None = None, max_data_points: int = 1000, max_rows: int = 100,
                         configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run a query through a Grafana data source (POST /api/ds/query) and return compact frames: columns,
        labels, row count, min/max/avg/last of the numeric columns and the newest max_rows rows.
        query: InfluxQL or Flux (influxdb), SQL (mysql/postgres/mssql), PromQL (prometheus), LogQL (loki), placed
        in the field the data source type expects. InfluxQL may use $timeFilter and $__interval.
        time_from / time_to: "now-6h", "now", epoch milliseconds or ISO 8601.
        extra: more data source specific query fields. CloudWatch metrics: {"queryMode": "Metrics", "namespace": "AWS/ECS",
        "metricName": "CPUUtilization", "dimensions": {"ServiceName": ["service-horey"]} (values as lists),
        "statistic": "Average", "region": "us-east-1", "period": "300", "matchExact": true, "metricQueryType": 0,
        "metricEditorMode": 0}. CloudWatch Logs Insights: {"queryMode": "Logs", "expression": "fields @message | limit
        20", "logGroups": [{"arn": "...", "name": "..."}], "region": "us-east-1"} (query can be empty then).
        A failed query returns its "error". Server side expressions ("__expr__") need their input queries: use
        query_datasources. Get the uids with list_datasources.
        """
        if datasource_uid in AlertRule.EXPRESSION_DATASOURCE_UIDS:
            raise ValueError("Server side expressions (\"__expr__\") need the queries they refer to: use query_datasources with "
                             "the input queries and the expression together")
        api = grafana_api(configuration_name)
        datasource = api.get_datasource(datasource_uid)
        request = api.build_query(datasource, query, extra=extra)
        request["maxDataPoints"] = max_data_points
        response = api.query_datasources([request], time_from=time_from, time_to=time_to, allow_partial=True)
        results, truncated = summarize_query_response_within_size(response, max_rows)
        ret = {"datasource": {"uid": datasource.get("uid"), "name": datasource.get("name"),
                              "type": datasource.get("type")},
               "results": results}
        if truncated:
            ret["truncated"] = True
        return ret

    @registry.tool(read_only=True)
    def query_datasources(queries: list[dict[str, Any]], time_from: str = "now-1h", time_to: str = "now", max_rows: int = 100,
                          configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run several queries in one /api/ds/query request, e.g. to rerun an alert rule's pipeline by hand. Each query:
        {"ref_id": "A", "datasource_uid": "...", "query": "...", "extra": {...}} as in query_datasource. The
        datasource_uid "__expr__" makes a server side expression on the other refIds: extra holds its model, e.g.
        {"type": "reduce", "expression": "A", "reducer": "last"}, {"type": "math", "expression": "$B > 80"} (query is
        used as the expression when extra has none), {"type": "threshold", "expression": "B", "conditions":
        [{"evaluator": {"type": "gt", "params": [80]}}]}, also resample and classic_conditions.
        Returns the compact frames per refId (failed refIds with their error) and no_data_ref_ids.
        """
        api = grafana_api(configuration_name)
        requests_list, datasources = api.build_queries(queries)
        response = api.query_datasources(requests_list, time_from=time_from, time_to=time_to, allow_partial=True)
        results, truncated = summarize_query_response_within_size(response, max_rows)
        ret = {"datasources": {uid: {"name": datasource.get("name"), "type": datasource.get("type")}
                               for uid, datasource in datasources.items()},
               "results": {ref_id: result for ref_id, result in results.items() if result["frames"] or result.get("error")},
               "no_data_ref_ids": [query["refId"] for query in requests_list
                                   if not (results.get(query["refId"]) or {}).get("frames")
                                   and not (results.get(query["refId"]) or {}).get("error")]}
        if truncated:
            ret["truncated"] = True
        return ret

    @registry.tool(read_only=True)
    def check_datasource_health(uid: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run a data source's health check (the "Save & test" of the Grafana UI): status OK or ERROR (or NOT_SUPPORTED
        when the plugin has no health check) and the message. Get the uids with list_datasources.
        """
        api = grafana_api(configuration_name)
        try:
            datasource = api.get_datasource(uid)
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 404:
                raise ValueError(f"Data source not found: {uid}, get the uids with list_datasources") from error_inst
            raise
        health = api.check_datasource_health(uid)
        ret = {"uid": uid, "name": datasource.get("name"), "type": datasource.get("type"), "status": health.get("status"),
               "message": redact_message(health.get("message"))}
        details = health.get("details")
        if isinstance(details, dict):
            ret["details"] = {str(key): redact_message(value, 500) for key, value in details.items() if isinstance(value, str)}
        return ret

    @registry.tool(read_only=True)
    def get_server_info(configuration_name: str | None = None) -> dict[str, Any]:
        """Get the Grafana server's version, commit and database status (GET /api/health)."""
        health = grafana_api(configuration_name).get_server_health()
        return {"version": health.get("version"), "commit": health.get("commit"), "database": health.get("database")}


def register_alerting_tools(registry: "MCPToolsRegistry", grafana_api: ApiFactory) -> None:
    """
    Alert rules, their states, history and evaluation.

    :param registry:
    :param grafana_api: GrafanaAPI per configuration
    """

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
    def get_alert_state_history(rule_uid: str = "", time_from: str = "now-24h", time_to: str = "now",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                                labels: dict[str, str] | None = None, current_state: str = "", previous_state: str = "",
                                limit: int = 100, configuration_name: str | None = None) -> dict[str, Any]:
        """
        When alerts started or resolved and whether they flap: the alert state transitions (newest first) with time,
        rule uid and title, instance labels, previous -> current state ("Normal", "Pending", "Alerting", "NoData",
        "Error"...), values or error, and a summary: count per transition, firing_count, first and last firing time.
        rule_uid (from list_alert_rules or list_alert_states) is required when Grafana keeps the history in
        annotations. labels: instance labels to match exactly. current_state / previous_state filter, e.g. "Alerting".
        time_from / time_to: "now-24h", "now", epoch ms or ISO 8601. limit, truncated.
        """
        check_limit(limit, 1000)
        frame = grafana_api(configuration_name).get_alert_state_history(
            rule_uid or None, time_from, time_to, labels=labels, current_state=current_state or None,
            previous_state=previous_state or None, limit=limit)
        return summarize_state_history(frame, limit)

    @registry.tool(read_only=True)
    def evaluate_alert_rule(uid: str, now: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """
        Evaluate an alert rule's queries and server side expressions now (or at "now": epoch ms or ISO 8601), with the
        rule's own relative time ranges, without changing anything (POST /api/v1/eval). Returns the compact results
        per refId (frames or error), condition_result per series (labels, value, "firing" when non-zero or "normal"),
        a summary, the rule's no data and error states, and notes explaining when they apply. Get the uids with
        list_alert_rules.
        """
        return summarize_evaluation(grafana_api(configuration_name).evaluate_alert_rule(uid, now=now or None))


def register_notification_tools(registry: "MCPToolsRegistry", grafana_api: ApiFactory) -> None:
    """
    Where alerts go: contact points, notification policies, Alertmanager alerts and silences.

    :param registry:
    :param grafana_api: GrafanaAPI per configuration
    """

    @registry.tool(read_only=True)
    def list_contact_points(name_contains: str = "", title: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the Grafana contact points (alerting receivers), Grafana's default one included: uid, title, provenance
        ("none", "api", "file", "converted_prometheus"), in_use (the number of notification policies "routes" and alert
        rules "rules" using it) and the integrations: uid, type, version, disable_resolve_message and allowlisted
        settings (e.g. the Slack channel, the HTTP method, the SNS topic ARN). Filters: name_contains (substring,
        case-insensitive) and title (exact). URLs, tokens, API keys, email addresses and secret values are never
        returned: secure_fields lists only the names of the settings that have a secret stored.
        """
        receivers = grafana_api(configuration_name).get_contact_points(title or None)
        ret = {"contact_points": [summarize_receiver(receiver) for receiver in receivers
                                  if name_contains.lower() in (receiver.title or "").lower()], "truncated": False}
        return fit_to_size(ret, "contact_points")

    @registry.tool(read_only=True)
    def get_contact_point(uid: str = "", title: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get a Grafana contact point (alerting receiver) by uid or by exact title, exactly one of them. Returns the
        list_contact_points item: uid, title, provenance, in_use counts and the integrations with their allowlisted
        settings; secret values, URLs and email addresses are never returned. Alert rules reference contact points by
        title (notification_settings.receiver of get_alert_rule).
        """
        if bool(uid) == bool(title):
            raise ValueError("Pass exactly one of uid and title")
        api = grafana_api(configuration_name)
        if uid:
            dict_src = api.get_receiver_raw(uid)
            if dict_src is not None:
                return summarize_receiver(Receiver(dict_src))
        # Not found by uid, or the receivers API is not served: the provisioning API lists integration uids.
        for receiver in api.get_contact_points(title or None):
            if (title and receiver.title == title) or (uid and (receiver.name == uid or any(
                    isinstance(integration, dict) and integration.get("uid") == uid for integration in receiver.integrations))):
                return summarize_receiver(receiver)
        raise ValueError(f"Contact point not found: {uid or title}")

    @registry.tool(read_only=True)
    def list_alertmanager_alerts(state: str = "", matchers: list[str] | None = None, receiver: str = "", limit: int = 100,
                                 configuration_name: str | None = None) -> dict[str, Any]:
        """
        Was the alert sent and to whom: the alerts in Grafana's Alertmanager with alertname, rule uid, folder, labels,
        state ("active", "suppressed" by a silence or an inhibition, "unprocessed"), silenced_by (silence ids, see
        list_silences), inhibited_by, receivers (contact point names), starts_at, updated_at, ends_at, summary and
        description. Filters: state, matchers (label matchers, e.g. ['alertname="Rule Horey"', 'team=~"horey.*"']),
        receiver (contact point name regex). limit, truncated.
        """
        if state not in ("", *ALERT_STATES):
            raise ValueError(f"state must be one of {ALERT_STATES} or empty, got {state!r}")
        check_limit(limit, 1000)
        alerts = [alert for alert in grafana_api(configuration_name).get_alertmanager_alerts(matchers, receiver or None)
                  if not state or (alert.get("status") or {}).get("state") == state]
        alerts.sort(key=lambda alert: str(alert.get("startsAt") or ""), reverse=True)
        counts: dict[str, int] = {}
        for alert in alerts:
            key = str((alert.get("status") or {}).get("state"))
            counts[key] = counts.get(key, 0) + 1
        ret = {"count": len(alerts), "states": counts, "alerts": [summarize_alertmanager_alert(alert) for alert in alerts[:limit]],
               "truncated": len(alerts) > limit}
        return fit_to_size(ret, "alerts")

    @registry.tool(read_only=True)
    def list_silences(state: str = "active", matchers: list[str] | None = None, limit: int = 100,
                      configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the silences of Grafana's Alertmanager: id, state ("active", "pending", "expired"; empty - all), matchers
        (name, value, is_regex, is_equal), starts_at, ends_at, created_by (login, no email), comment and the titles of
        the rules they silence. Filter: matchers (label matchers, e.g. ['alertname="Rule Horey"']). limit, truncated.
        """
        if state not in ("", *SILENCE_STATES):
            raise ValueError(f"state must be one of {SILENCE_STATES} or empty, got {state!r}")
        check_limit(limit, 1000)
        silences = [silence for silence in grafana_api(configuration_name).get_silences(matchers)
                    if not state or (silence.get("status") or {}).get("state") == state]
        silences.sort(key=lambda silence: str(silence.get("startsAt") or ""), reverse=True)
        ret = {"silences": [summarize_silence(silence) for silence in silences[:limit]], "truncated": len(silences) > limit}
        return fit_to_size(ret, "silences")

    @registry.tool(read_only=True)
    def get_notification_policies(labels: dict[str, str] | None = None, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Where alerts are routed: the notification policy tree (receiver, matchers, group_by, group_wait,
        group_interval, repeat_interval, continue, mute and active time interval names, nested routes) and the time
        intervals it references with their ranges. labels: also matched_routes, the routes an alert with these labels
        would be delivered through, as Alertmanager routes it (depth first, the first matching child wins unless
        continue is true, receiver / group_by / timings inherited), with the effective settings.
        """
        api = grafana_api(configuration_name)
        policies = api.get_notification_policy_tree()
        tree = policies["tree"]
        referenced = NotificationPolicyTree.time_interval_names(tree)
        ret: dict[str, Any] = {"source": policies["source"],
                               "tree": redact_route(NotificationPolicyTree.to_compact(tree, [MAX_ROUTES]))}
        if policies["other_trees"]:
            ret["other_trees"] = policies["other_trees"]
        if referenced:
            ret["time_intervals"] = [summarize_time_interval(interval) for interval in api.get_time_intervals()
                                     if interval.get("name") in referenced]
        if labels is not None:
            ret["matched_routes"] = [{**route, "path": [redact_text(item, 200) for item in route["path"]]} for route in
                                     NotificationPolicyTree.match(tree, {str(key): str(value) for key, value in labels.items()})]
        if count_routes(tree) > MAX_ROUTES:
            ret["truncated"] = True
        return ret
