"""
What a snapshot records about each item, normalized so that two snapshots compare item by item even when they were
taken through different API versions (e.g. Grafana 12's provisioning API before an upgrade, the App Platform API after
it): panels, library panels, data sources, server info, plugins, alert rules, query results.
"""

from typing import Any

from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.snapshot_fingerprint import cap_rows_bytes, fingerprint_frame, frame_rows, is_logs_frame
from horey.snapshot_contract.hashing import json_sha256, sha256_text
from horey.snapshot_contract.sanitize import drop_secret_keys, mask_identity, mask_volatile, sanitize_url

# Grafana's pseudo data sources.
DASHBOARD_DATASOURCE_UID = "-- Dashboard --"
MIXED_DATASOURCE_UID = "-- Mixed --"
GRAFANA_DATASOURCE_UIDS = ("grafana", "-- Grafana --")
# -- Grafana -- query types whose data is random or live: recorded as skipped.
GRAFANA_NON_DETERMINISTIC_QUERY_TYPES = ("", "randomWalk", "live", "measurements")
PANEL_FIELDS = ("id", "type", "title", "pluginVersion", "datasource", "targets", "transformations", "fieldConfig", "options", "gridPos",
                "repeat", "repeatDirection", "maxPerRow", "libraryPanel", "timeFrom", "timeShift", "hideTimeOverride", "interval",
                "maxDataPoints", "links", "collapsed")
# Layout and nesting are not part of a panel's definition hash: moving a panel does not change its data.
DEFINITION_IGNORED_FIELDS = ("panels", "gridPos")
DATASOURCE_FIELDS = ("uid", "name", "type", "access", "url", "database", "isDefault", "readOnly", "version")
SERVER_SETTINGS = ("defaultDatasource", "minRefreshInterval", "unifiedAlertingEnabled", "angularSupportEnabled")
BUILD_INFO_FIELDS = ("version", "commit", "edition", "env")
DASHBOARD_META_FIELDS = ("version", "created", "updated", "provisioned", "provisionedExternalId", "folderUid", "folderTitle", "url",
                         "hasAcl", "isFolder", "slug", "type")
VARIABLE_FIELDS = ("name", "type", "label", "query", "definition", "datasource", "regex", "sort", "refresh", "multi", "includeAll",
                   "allValue", "hide", "skipUrlSync")
# Model keys the alerting server adds with default values.
ALERT_MODEL_DEFAULTS = {"intervalMs": 1000, "maxDataPoints": 43200, "hide": False}
# Query types that cost money or load per run, counted per data source type: (type, predicate, kind).
COSTLY_QUERIES = (("cloudwatch", lambda query: query.get("queryMode") == "Logs", "cloudwatch_logs_insights"),
                  ("grafana-athena-datasource", lambda query: True, "athena"),
                  ("grafana-bigquery-datasource", lambda query: True, "bigquery"),
                  ("doitintl-bigquery-datasource", lambda query: True, "bigquery"),
                  ("grafana-x-ray-datasource", lambda query: True, "xray"))


def datasource_uid_of(reference: Any) -> str | None:
    """
    The uid (or name) a panel / target data source reference points at.

    :param reference: {"uid", "type"}, a uid or name string, or None
    :return:
    """

    if isinstance(reference, dict):
        reference = reference.get("uid")
    return None if reference in (None, "") else str(reference)


def special_datasource(reference: Any) -> str | None:
    """
    Grafana's pseudo data sources.

    :param reference:
    :return: "dashboard", "mixed", "grafana", "expression" or None
    """

    uid = datasource_uid_of(reference)
    if uid == DASHBOARD_DATASOURCE_UID:
        return "dashboard"
    if uid == MIXED_DATASOURCE_UID:
        return "mixed"
    if uid in GRAFANA_DATASOURCE_UIDS:
        return "grafana"
    if uid in AlertRule.EXPRESSION_DATASOURCE_UIDS:
        return "expression"
    return None


def iterate_panels(dashboard: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """
    Every panel of a dashboard, the ones nested in collapsed rows too, with a file key: the panel id (a second
    panel with the same id gets "<id>-<n>", a panel without id "noid-<n>").

    :param dashboard:
    :return: [(key, panel)]
    """

    ret: list[tuple[str, dict[str, Any]]] = []
    seen: dict[str, int] = {}
    for index, panel in enumerate(GrafanaAPI.iterate_panels(dashboard.get("panels"))):
        if not isinstance(panel, dict):
            continue
        panel_id = panel.get("id")
        key = str(panel_id) if isinstance(panel_id, int) and not isinstance(panel_id, bool) else f"noid-{index}"
        seen[key] = seen.get(key, 0) + 1
        ret.append((key if seen[key] == 1 else f"{key}-{seen[key]}", panel))
    return ret


def library_panel_uid(panel: dict[str, Any]) -> str | None:
    """
    The library element a panel references.

    :param panel:
    :return:
    """

    reference = panel.get("libraryPanel")
    return str(reference["uid"]) if isinstance(reference, dict) and reference.get("uid") else None


def effective_panel(panel: dict[str, Any], library_element: dict[str, Any] | None) -> dict[str, Any]:
    """
    The panel Grafana renders: a library panel's model with the dashboard panel's id, position and reference.

    :param panel: the dashboard's panel
    :param library_element: the library_panels/<uid>.json document, None - not a library panel or it failed to load
    :return:
    """

    model = (library_element or {}).get("model")
    if not isinstance(model, dict) or not model:
        return panel
    return {**model, "id": panel.get("id"), "gridPos": panel.get("gridPos"), "libraryPanel": panel.get("libraryPanel")}


def panel_has_queries(panel: dict[str, Any]) -> bool:
    """
    A panel that is not a row and has at least one target that is not hidden.

    :param panel:
    :return:
    """

    return panel.get("type") != "row" and any(isinstance(target, dict) and not target.get("hide") for target in panel.get("targets") or [])


def normalize_panel(panel: dict[str, Any], dashboard_uid: str, library_uid: str | None = None) -> dict[str, Any]:
    """
    The normalized model of a panel (the effective one for library panels) and its definition hash: sha256 of its
    canonical JSON without the layout (gridPos) and the nested panels of rows.

    :param panel:
    :param dashboard_uid:
    :param library_uid: the library element it comes from
    :return:
    """

    model = {key: panel[key] for key in PANEL_FIELDS if key in panel}
    if panel.get("type") == "row":
        model["panel_ids"] = [child.get("id") for child in panel.get("panels") or [] if isinstance(child, dict)]
    definition = {key: value for key, value in panel.items() if key not in DEFINITION_IGNORED_FIELDS}
    return {"dashboard_uid": dashboard_uid, "panel_id": panel.get("id"), "model": model, "definition_hash": json_sha256(definition)[:32],
            "has_queries": panel_has_queries(panel), "library_panel_uid": library_uid}


def dashboard_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """
    The allowlisted meta of a dashboard; createdBy / updatedBy as consistent hashes.

    :param meta: get_dashboard()["meta"]
    :return:
    """

    ret = {key: meta.get(key) for key in DASHBOARD_META_FIELDS if key in meta}
    for key in ("createdBy", "updatedBy"):
        if key in meta:
            ret[key] = mask_identity(meta.get(key))
    return ret


def library_element_document(element: dict[str, Any]) -> dict[str, Any]:
    """
    A library element (GET /api/library-elements/<uid> result) with allowlisted meta.

    :param element:
    :return:
    """

    meta = element.get("meta") if isinstance(element.get("meta"), dict) else {}
    safe_meta: dict[str, Any] = {key: meta.get(key) for key in ("folderUid", "folderName", "connectedDashboards", "created", "updated") if key in meta}
    for key in ("createdBy", "updatedBy"):
        person = meta.get(key)
        if isinstance(person, dict):
            safe_meta[key] = mask_identity(person.get("login") or person.get("name") or person.get("id"))
    return {"uid": element.get("uid"), "name": element.get("name"), "type": element.get("type"), "kind": element.get("kind"),
            "version": element.get("version"), "folder_uid": element.get("folderUid"), "model": element.get("model") or {}, "meta": safe_meta}


def variable_definition(model: dict[str, Any]) -> dict[str, Any]:
    """
    A template variable's definition and saved current value.

    :param model:
    :return:
    """

    ret = {key: model.get(key) for key in VARIABLE_FIELDS if key in model}
    current = model.get("current") if isinstance(model.get("current"), dict) else {}
    ret["current"] = {"text": current.get("text"), "value": current.get("value")}
    return ret


def sanitize_datasource(detail: dict[str, Any]) -> dict[str, Any]:
    """
    A data source without secrets: allowlisted fields, the URL without user info and credential parameters, jsonData
    without secret looking keys, only the names of the secure fields.

    :param detail: GET /api/datasources/uid/<uid> (or a list item)
    :return:
    """

    ret = {key: detail.get(key) for key in DATASOURCE_FIELDS}
    if isinstance(ret.get("url"), str) and ret["url"]:
        ret["url"] = sanitize_url(ret["url"])
    ret["jsonData"] = drop_secret_keys(detail.get("jsonData") if isinstance(detail.get("jsonData"), dict) else {})
    ret["secureJsonFields"] = sorted(str(key) for key, value in (detail.get("secureJsonFields") or {}).items() if value)
    return ret


def server_documents(health: dict[str, Any], settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """
    The server files: health (version, commit, database), build info (version, commit, edition, env) and the
    allowlisted frontend settings.

    :param health: /api/health
    :param settings: /api/frontend/settings
    :return: {"health", "build_info", "settings"}
    """

    build_info = settings.get("buildInfo") if isinstance(settings.get("buildInfo"), dict) else {}
    return {"health": {key: health.get(key) for key in ("version", "commit", "database", "enterpriseCommit") if key in health},
            "build_info": {key: build_info.get(key) for key in BUILD_INFO_FIELDS},
            "settings": {key: settings[key] for key in SERVER_SETTINGS if key in settings}}


def enabled_feature_toggles(settings: dict[str, Any], featuremgmt: dict[str, Any] | None) -> dict[str, Any]:
    """
    The enabled feature toggles: from /api/featuremgmt when it answered, else from the frontend settings.

    :param settings:
    :param featuremgmt:
    :return: {"source", "enabled": [sorted names]}
    """

    toggles = (featuremgmt or {}).get("toggles")
    if isinstance(toggles, list) and toggles:
        return {"source": "featuremgmt", "enabled": sorted({str(toggle.get("name")) for toggle in toggles
                                                            if isinstance(toggle, dict) and toggle.get("enabled")})}
    frontend = settings.get("featureToggles") if isinstance(settings.get("featureToggles"), dict) else {}
    return {"source": "frontend_settings", "enabled": sorted(str(name) for name, enabled in frontend.items() if enabled)}


def summarize_plugin(plugin: dict[str, Any]) -> dict[str, Any]:
    """
    A plugin of /api/plugins: id, type, name, version, signature, enabled, core or external, Angular / deprecation flags
    and the Grafana versions it supports.

    :param plugin:
    :return:
    """

    info = plugin.get("info") if isinstance(plugin.get("info"), dict) else {}
    angular = plugin.get("angular") if isinstance(plugin.get("angular"), dict) else {}
    dependencies = plugin.get("dependencies") if isinstance(plugin.get("dependencies"), dict) else {}
    return {"id": plugin.get("id"), "type": plugin.get("type"), "name": plugin.get("name"), "version": info.get("version"),
            "signature": plugin.get("signature"), "signature_type": plugin.get("signatureType"), "enabled": bool(plugin.get("enabled")),
            "core": plugin.get("signature") == "internal", "angular_detected": bool(angular.get("detected") or plugin.get("angularDetected")),
            "deprecated": plugin.get("state") == "deprecated" or bool(plugin.get("deprecated")), "state": plugin.get("state"),
            "grafana_dependency": dependencies.get("grafanaDependency") or None}


def _seconds(value: Any) -> int | None:
    """
    A duration ("5m", "1h30m", "0s") or a number of seconds as seconds.

    :param value:
    :return: None when missing or unparsable
    """

    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    try:
        return AlertRule.parse_duration(str(value)) // 1000
    except ValueError:
        return None


def _clean_alert_model(model: Any) -> dict[str, Any]:
    """
    An alert query model without what differs between the APIs: refId, datasource, server defaults.

    :param model:
    :return:
    """

    if not isinstance(model, dict):
        return {}
    return {key: value for key, value in model.items()
            if key not in ("refId", "datasource") and not (key in ALERT_MODEL_DEFAULTS and value == ALERT_MODEL_DEFAULTS[key])}


def _expression_uid(uid: Any, model: Any = None) -> Any:
    """
    "-100", the legacy uid of the expressions data source, as "__expr__"; no uid and an expression model (the App
    Platform API may omit the uid of server side expressions) too.

    :param uid:
    :param model:
    :return:
    """

    if uid in AlertRule.EXPRESSION_DATASOURCE_UIDS:
        return AlertRule.EXPRESSION_DATASOURCE_UID
    if uid in (None, "") and isinstance(model, dict) and model.get("type") in GrafanaAPI.EXPRESSION_TYPES:
        return AlertRule.EXPRESSION_DATASOURCE_UID
    return uid


def normalize_alert_rule(raw: dict[str, Any], variant: str, interval_seconds: int | None = None) -> dict[str, Any]:
    """
    An alert rule in one shape for both APIs: uid, title, folder, group, interval, for, keep firing for, no data and
    error states, paused, labels, annotations, notification settings, condition and the queries sorted by refId.

    :param raw: an App Platform AlertRule or a provisioning API rule
    :param variant: "provisioning" for the latter
    :param interval_seconds: the rule group interval (provisioning: from the group)
    :return:
    """

    if variant == "provisioning":
        queries = [{"ref_id": query.get("refId"), "datasource_uid": _expression_uid(query.get("datasourceUid"), query.get("model")),
                    "query_type": query.get("queryType") or "",
                    "relative_time_range": {"from": _seconds((query.get("relativeTimeRange") or {}).get("from")) or 0,
                                            "to": _seconds((query.get("relativeTimeRange") or {}).get("to")) or 0},
                    "model": _clean_alert_model(query.get("model"))} for query in raw.get("data") or [] if isinstance(query, dict)]
        normalized = {"uid": raw.get("uid"), "title": raw.get("title"), "folder_uid": raw.get("folderUID"), "group": raw.get("ruleGroup"),
                      "interval_seconds": interval_seconds, "for_seconds": _seconds(raw.get("for")) or 0,
                      "keep_firing_for_seconds": _seconds(raw.get("keep_firing_for")) or 0, "no_data_state": raw.get("noDataState"),
                      "exec_err_state": raw.get("execErrState"), "paused": bool(raw.get("isPaused")), "labels": raw.get("labels") or {},
                      "annotations": raw.get("annotations") or {},
                      "notification_settings": GrafanaAPI.normalize_notification_settings(raw.get("notification_settings")),
                      "condition": raw.get("condition")}
        updated = raw.get("updated")
    else:
        rule = AlertRule(raw)
        spec = rule.spec or {}
        expressions = spec.get("expressions") if isinstance(spec.get("expressions"), dict) else {}
        queries = [{"ref_id": ref_id, "datasource_uid": _expression_uid(AlertRule._expression_datasource_uid(expression), expression.get("model")),
                    "query_type": expression.get("queryType") or "",
                    "relative_time_range": {"from": _seconds((expression.get("relativeTimeRange") or {}).get("from")) or 0,
                                            "to": _seconds((expression.get("relativeTimeRange") or {}).get("to")) or 0},
                    "model": _clean_alert_model(expression.get("model"))}
                   for ref_id, expression in expressions.items() if isinstance(expression, dict)]
        normalized = {"uid": rule.name, "title": rule.title, "folder_uid": rule.folder_uid, "group": rule.group,
                      "interval_seconds": _seconds((spec.get("trigger") or {}).get("interval")), "for_seconds": _seconds(spec.get("for")) or 0,
                      "keep_firing_for_seconds": _seconds(spec.get("keepFiringFor")) or 0, "no_data_state": spec.get("noDataState"),
                      "exec_err_state": spec.get("execErrState"), "paused": bool(spec.get("paused")), "labels": spec.get("labels") or {},
                      "annotations": spec.get("annotations") or {},
                      "notification_settings": GrafanaAPI.normalize_notification_settings(spec.get("notificationSettings")),
                      "condition": next((ref_id for ref_id, expression in expressions.items() if isinstance(expression, dict) and expression.get("source")), None)}
        updated = ((rule.metadata or {}).get("annotations") or {}).get("grafana.app/updatedTimestamp")
    normalized["queries"] = sorted(queries, key=lambda query: str(query["ref_id"]))
    return {"normalized": normalized, "updated": updated}


def normalize_time_intervals(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Mute / active time intervals of either API as [{"name", "time_intervals"}], sorted by name.

    :param items:
    :return:
    """

    return sorted(({"name": item.get("name"), "time_intervals": item.get("time_intervals") or []} for item in items if isinstance(item, dict)),
                  key=lambda item: str(item["name"]))


def template_documents(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Notification templates as names and content hashes, sorted by name.

    :param items: [{"name", "content"}]
    :return:
    """

    return sorted(({"name": item.get("name"), "content_sha256": sha256_text(str(item.get("content") or ""))} for item in items),
                  key=lambda item: str(item["name"]))


def costly_query_kind(query: dict[str, Any]) -> str | None:
    """
    The kind of a query that costs money or load per run (e.g. CloudWatch Logs Insights).

    :param query: a query sent to /api/ds/query
    :return:
    """

    datasource_type = (query.get("datasource") or {}).get("type")
    for costly_type, predicate, kind in COSTLY_QUERIES:
        if datasource_type == costly_type and predicate(query):
            return kind
    return None


def summarize_results(response: dict[str, Any], ref_ids: list[str], rows_settings: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """
    Per refId of a /api/ds/query response: status (ok, error, no_data), the error (full and masked) and the frame
    fingerprints; and the raw rows to store.

    :param response: sanitized
    :param ref_ids: the refIds sent
    :param rows_settings: {"store_rows", "store_log_rows", "logs_panel", "max_rows_per_frame"}
    :return: (results, rows: frame_rows of the stored frames)
    """

    results: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    for ref_id in ref_ids:
        result = (response.get("results") or {}).get(ref_id)
        if not isinstance(result, dict):
            results[ref_id] = {"status": "no_data", "frame_count": 0, "row_count": 0, "frames": [], "note": "Grafana returned no result for the refId"}
            continue
        frames = [frame for frame in result.get("frames") or [] if isinstance(frame, dict)]
        fingerprints = [fingerprint_frame(frame, ref_id) for frame in frames]
        row_count = sum(fingerprint["row_count"] for fingerprint in fingerprints)
        entry: dict[str, Any] = {"status": "error" if result.get("error") else "ok" if row_count else "no_data",
                                 "frame_count": len(frames), "row_count": row_count, "frames": fingerprints}
        if result.get("error"):
            entry.update({"error": str(result["error"]), "error_masked": mask_volatile(result["error"])})
            for key, target in (("status", "status_code"), ("errorSource", "error_source")):
                if result.get(key) not in (None, ""):
                    entry[target] = result[key]
        results[ref_id] = entry
        for frame in frames:
            logs = is_logs_frame(frame) or rows_settings.get("logs_panel")
            if rows_settings.get("store_rows") and (not logs or rows_settings.get("store_log_rows")):
                rows.append(frame_rows(frame, ref_id, rows_settings.get("max_rows_per_frame", 10000)))
    return results, rows


def cap_rows(rows: list[dict[str, Any]], max_bytes: int) -> dict[str, Any] | None:
    """
    The rows document of a panel, cut to max_bytes.

    :param rows:
    :param max_bytes:
    :return: None when there is nothing to store
    """

    if not rows:
        return None
    cut = cap_rows_bytes(rows, max_bytes)
    return {"frames": rows, "cut_to_max_bytes": cut}
