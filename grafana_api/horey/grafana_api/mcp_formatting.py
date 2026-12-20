"""
Formatting of the horey.grafana_api MCP tool results: compact summaries that stay under MAX_OUTPUT_CHARACTERS, and
redaction. Secrets and personal data are never returned: contact point settings are allowlisted per integration type,
email addresses and URLs in free text are replaced.
"""
# pylint: disable= too-many-lines

import json
import re
from typing import Any

from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.receiver import Receiver
from horey.grafana_api.template_variables import VARIABLE_REGEX
from horey.grafana_api.time_utils import to_iso

MAX_OUTPUT_CHARACTERS = 20000
TEXT_LENGTH = 300
SCAN_DASHBOARDS = 100
# Notification policy routes rendered at most.
MAX_ROUTES = 200
# A multi value variable with more values is shown as {"count", "values": the first ones, "truncated": true}.
RESOLVED_VALUES_SHOWN = 10
# Grafana stores this alertUID on alert annotations whose rule no longer exists (pkg/services/annotations/models.go).
ORPHANED_ALERT_RULE = "!orphaned_alert_rule"
EMAIL_REGEX = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
URL_REGEX = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
URL_CREDENTIALS_REGEX = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")
SECRET_PARAMETER_REGEX = re.compile(r"(?i)\b((?:access_?)?token|api_?key|key|secret|password|passwd|signature|sig|auth)=[^&\s\"']+")
EMAIL_REDACTED = "[email redacted]"
URL_REDACTED = "[url redacted]"
REDACTED = "[redacted]"
# Target fields holding the query text, by data source type.
TEXT_KEYS = ("query", "rawSql", "expr", "expression", "sqlExpression")
LABEL_KEYS = ("alias", "legendFormat", "label")
CLOUDWATCH_KEYS = ("queryMode", "namespace", "metricName", "dimensions", "statistic", "region", "period", "matchExact",
                   "metricQueryType", "metricEditorMode", "id", "logGroups", "logGroupNames")
INFLUX_BUILDER_KEYS = ("measurement", "select", "tags", "groupBy", "policy", "orderByTime", "resultFormat")
NOISE_KEYS = {"refId", "hide", "datasource", "key", "rawQuery", "maxDataPoints", "intervalMs", "datasourceId",
              *INFLUX_BUILDER_KEYS}
# Contact point settings that are never secret nor personal, per integration type. Everything else is dropped.
CONTACT_POINT_SETTINGS = {
    "sns": ("topic_arn", "sigv4.region", "sigv4.role_arn", "subject", "message"),
    "slack": ("recipient", "username", "icon_emoji", "mentionChannel", "title", "text"),
    "webhook": ("httpMethod", "maxAlerts", "title", "message"),
    "email": ("singleEmail", "subject", "message"),
    "pagerduty": ("severity", "class", "component", "group", "source", "summary"),
    "opsgenie": ("autoClose", "overridePriority", "sendTagsAs", "message", "description"),
    "teams": ("title", "sectiontitle", "message"),
    "discord": ("title", "message", "use_discord_username"),
    "googlechat": ("title", "message"),
    "telegram": ("parse_mode", "disable_web_page_preview", "protect_content", "disable_notifications", "message"),
    "victorops": ("messageType", "title", "description"),
    "pushover": ("priority", "okPriority", "retry", "expire", "sound", "okSound", "title", "message", "uploadImage"),
    "kafka": ("topic", "description", "details"),
    "oncall": ("httpMethod", "maxAlerts", "title", "message"),
}
GENERIC_CONTACT_POINT_SETTINGS = ("httpMethod", "maxAlerts", "title", "message", "subject", "severity", "priority")
TEMPLATE_SETTINGS = ("title", "text", "message", "subject", "description", "summary", "details", "sectiontitle")
ALERT_STATES = ("active", "suppressed", "unprocessed")
SILENCE_STATES = ("active", "pending", "expired")
ANNOTATION_TEXT_REGEX = re.compile(r"^(?P<title>.*?) \{(?P<labels>.*)\} - (?P<values>.*)$", re.DOTALL)
LABEL_PAIR_REGEX = re.compile(r"([^\s=,{}]+)=(.*?)(?:, (?=[^\s=,{}]+=)|$)", re.DOTALL)


def truncate(text: str, length: int) -> str:
    """
    Cut a text, marking the cut.

    :param text:
    :param length:
    :return:
    """

    return text if len(text) <= length else text[:length] + "...[truncated]"


def redact_text(value: Any, length: int = TEXT_LENGTH) -> str:
    """
    Free text written by people (annotations, comments, alert summaries, templates, label values): email addresses
    and URLs replaced, cut.

    :param value:
    :param length:
    :return:
    """

    # URLs first: the credentials of "https://user-horey:password-horey@horey.com" would otherwise look like an email address.
    text = EMAIL_REGEX.sub(EMAIL_REDACTED, URL_REGEX.sub(URL_REDACTED, "" if value is None else str(value)))
    return truncate(text, length)


def redact_message(value: Any, length: int = 1000) -> str:
    """
    Messages written by systems (query and health errors): email addresses, credentials in URLs and secret URL
    parameters replaced, cut.

    :param value:
    :param length:
    :return:
    """

    # URL credentials first: "https://user-horey:password-horey@horey.com" would otherwise look like an email address.
    text = URL_CREDENTIALS_REGEX.sub(rf"\1{REDACTED}@", "" if value is None else str(value))
    text = SECRET_PARAMETER_REGEX.sub(lambda match: f"{match.group(1)}={REDACTED}", EMAIL_REGEX.sub(EMAIL_REDACTED, text))
    return truncate(text, length)


def safe_labels(labels: Any) -> dict[str, str]:
    """
    Labels without Grafana's internal "__" ones, the values redacted.

    :param labels:
    :return:
    """

    return {str(key): redact_text(value, 200) for key, value in (labels if isinstance(labels, dict) else {}).items()
            if not str(key).startswith("__")}


def fit_to_size(result: dict[str, Any], key: str, max_characters: int = MAX_OUTPUT_CHARACTERS) -> dict[str, Any]:
    """
    Drop items from the end of result[key] until the JSON of result fits, setting "truncated".

    :param result:
    :param key:
    :param max_characters:
    :return: result
    """

    items = result.get(key)
    while isinstance(items, list) and items and len(json.dumps(result, default=str)) > max_characters:
        del items[len(items) * 3 // 4:]
        result["truncated"] = True
    return result


def check_limit(limit: int, maximum: int) -> None:
    """
    A limit argument.

    :param limit:
    :param maximum:
    :return: None, raises ValueError
    """

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= maximum:
        raise ValueError(f"limit must be between 1 and {maximum}, got {limit!r}")


def title_and_uid(dict_src: dict[str, Any]) -> dict[str, Any]:
    """
    Dashboards and folders come from the Kubernetes style API: uid in metadata.name, title in spec.title.
    """

    metadata = dict_src.get("metadata") or {}
    spec = dict_src.get("spec") or {}
    annotations = metadata.get("annotations") or {}
    return {"uid": metadata.get("name"), "title": spec.get("title"),
            "folder_uid": annotations.get("grafana.app/folder")}


def _short_cell(value: Any) -> Any:
    """
    A frame cell, long strings (e.g. log lines) cut.

    :param value:
    :return:
    """

    return truncate(value, TEXT_LENGTH) if isinstance(value, str) else value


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
            rows = [[_short_cell(cell) for cell in row] for row in zip(*values)] if values else []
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
            ret[ref_id]["error"] = redact_message(result["error"])
    return ret


def is_no_data(result: dict[str, Any]) -> bool:
    """
    A summarized refId result without an error whose frames, if any, all have no rows.

    :param result: a summarize_query_response value
    :return:
    """

    return not result.get("error") and all(frame.get("row_count") == 0 for frame in result.get("frames") or [])


def empty_series(result: dict[str, Any], limit: int = 20) -> list[str]:
    """
    What the empty frames of a refId were for: their labels ("ServiceName=service-horey"), else their name.

    :param result: a summarize_query_response value
    :param limit:
    :return:
    """

    series = []
    for frame in result.get("frames") or []:
        if frame.get("row_count"):
            continue
        labels = {key: value for field_labels in frame.get("labels") or [] for key, value in safe_labels(field_labels).items()}
        description = ", ".join(f"{key}={value}" for key, value in labels.items()) or redact_text(frame.get("name"), 200)
        if description and description not in series:
            series.append(description)
    return series[:limit]


def split_results(summary: dict[str, Any], ref_ids: list[Any]) -> tuple[dict[str, Any], list[Any], dict[str, list[str]]]:
    """
    The refIds with data or an error, the refIds without data (no frames, or only frames without rows) and what their
    empty frames were for.

    :param summary: summarize_query_response
    :param ref_ids: the refIds sent, in order
    :return: (results, no_data_ref_ids, empty_series by refId)
    """

    results: dict[str, Any] = {}
    no_data: list[Any] = []
    empty: dict[str, list[str]] = {}
    for ref_id in ref_ids:
        result = summary.get(ref_id) or {}
        if is_no_data(result):
            no_data.append(ref_id)
            if empty_series(result):
                empty[ref_id] = empty_series(result)
        else:
            results[ref_id] = result
    return results, no_data, empty


def _log_groups_hint(query: dict[str, Any], target: dict[str, Any] | None) -> str:
    """
    A CloudWatch Logs log group limit or constraint error: how many log groups were sent, from which variable.

    :param query: the query sent
    :param target: the panel target it was built from, None for query_datasource
    :return:
    """

    count = len(query.get("logGroups") or query.get("logGroupNames") or [])
    source = json.dumps([(target or {}).get("logGroups"), (target or {}).get("logGroupNames")], default=str)
    names = [match.group(1) or match.group(2) or match.group(4) for match in VARIABLE_REGEX.finditer(source)]
    names = [name for name in names if not name.startswith("__")]
    if names:
        return (f"{count} log groups were sent, from the variable ${names[0]}: pass fewer, variables={{'{names[0]}': [...]}}, "
                f"see get_variable_options")
    return f"{count} log groups were sent: pass fewer log groups (logGroups)"


# Known errors: (regex on the error message, hint(query sent, panel target or None)). Add more here.
ERROR_HINTS = [
    (re.compile(r"(?i)more than \d+ log groups|logGroupNames|logGroupIdentifiers"), _log_groups_hint),
]


def add_error_hints(summary: dict[str, Any], queries: list[dict[str, Any]], targets: dict[Any, dict[str, Any]] | None = None) -> None:
    """
    A "hint" next to the "error" of the refIds whose error is a known one, see ERROR_HINTS.

    :param summary: summarize_query_response, changed in place
    :param queries: the queries sent
    :param targets: the panel targets by refId
    :return:
    """

    for query in queries:
        result = summary.get(query.get("refId")) or {}
        error = result.get("error")
        if not error:
            continue
        for regex, hint in ERROR_HINTS:
            if regex.search(error):
                result["hint"] = hint(query, (targets or {}).get(query.get("refId")))
                break


def compact_resolved_variables(variables: dict[str, Any], max_values: int = RESOLVED_VALUES_SHOWN) -> dict[str, Any]:
    """
    The variables used, a list with more than max_values values as {"count", "values": the first ones, "truncated"}.

    :param variables:
    :param max_values:
    :return:
    """

    return {name: {"count": len(value), "values": value[:max_values], "truncated": True}
            if isinstance(value, list) and len(value) > max_values else value for name, value in variables.items()}


def shrink_lists(value: Any, max_items: int) -> Any:
    """
    Every list longer than max_items cut, with a last "... <n> more" item.

    :param value:
    :param max_items:
    :return: a new value
    """

    if isinstance(value, dict):
        return {key: shrink_lists(item, max_items) for key, item in value.items()}
    if isinstance(value, list):
        items = [shrink_lists(item, max_items) for item in value[:max_items]]
        return items + [f"... {len(value) - max_items} more"] if len(value) > max_items else items
    return value


def summarize_query_response_within_size(response: dict[str, Any], max_rows: int) -> tuple[dict[str, Any], bool]:
    """
    summarize_query_response with fewer rows when the result is too large.

    :param response:
    :param max_rows:
    :return: (summary, whether rows were cut to fit)
    """

    summary: dict[str, Any] = {}
    for rows in sorted({max_rows, min(max_rows, 20), min(max_rows, 5), 0}, reverse=True):
        summary = summarize_query_response(response, rows)
        if len(json.dumps(summary, default=str)) <= MAX_OUTPUT_CHARACTERS:
            return summary, rows < max_rows
    return summary, True


def summarize_dashboard(dashboard: dict[str, Any], meta: dict[str, Any], url: str, panel_id: int | None = None) -> dict[str, Any]:
    """
    Dashboard JSON model to the parts needed to understand it: variables and panels with their compact targets and
    thresholds. panel_id: only that panel. Too large: the panels without targets and a note.

    :param dashboard:
    :param meta:
    :param url:
    :param panel_id:
    :return:
    """

    variables = [{"name": variable.get("name"), "type": variable.get("type"),
                  "query": truncate(variable["query"], 500) if isinstance(variable.get("query"), str) else variable.get("query"),
                  "datasource": variable.get("datasource"),
                  "current": (variable.get("current") or {}).get("value"),
                  "multi": variable.get("multi"), "include_all": variable.get("includeAll")}
                 for variable in (dashboard.get("templating") or {}).get("list", [])]
    panels = list(GrafanaAPI.iterate_panels(dashboard.get("panels")))
    if panel_id is not None:
        selected = [panel for panel in panels if panel.get("id") == panel_id]
        if not selected:
            raise ValueError(f"Panel {panel_id} not found in dashboard {dashboard.get('uid')}, its panel ids: "
                             f"{[panel.get('id') for panel in panels]}")
        panels = selected
    ret = {"uid": dashboard.get("uid"), "title": dashboard.get("title"), "url": url,
           "folder": meta.get("folderTitle"), "folder_uid": meta.get("folderUid"),
           "tags": dashboard.get("tags"), "time": dashboard.get("time"), "refresh": dashboard.get("refresh"),
           "updated": meta.get("updated"), "version": dashboard.get("version"),
           "variables": variables, "panels": [summarize_panel(panel) for panel in panels]}
    if panel_id is None and len(json.dumps(ret, default=str)) > MAX_OUTPUT_CHARACTERS:
        ret["panels"] = [{"id": panel.get("id"), "title": panel.get("title"), "type": panel.get("type"),
                          "datasource": panel.get("datasource"), "target_count": len(panel.get("targets") or [])}
                         for panel in panels]
        ret["note"] = ("The dashboard is too large for a full summary: its panels are listed without their targets. "
                       "Call get_dashboard with panel_id for one panel's targets.")
        fit_to_size(ret, "panels")
    return ret


def summarize_panel(panel: dict[str, Any]) -> dict[str, Any]:
    """
    A panel: id, title, type, data source, unit, thresholds and the compact targets.

    :param panel:
    :return:
    """

    field_defaults = (panel.get("fieldConfig") or {}).get("defaults") or {}
    return {"id": panel.get("id"), "title": panel.get("title"), "type": panel.get("type"),
            "datasource": panel.get("datasource"), "unit": field_defaults.get("unit"),
            "thresholds": field_defaults.get("thresholds"),
            "targets": [compact_target(target, panel.get("datasource")) for target in panel.get("targets") or []
                        if isinstance(target, dict)]}


def _datasource_uid(datasource: Any) -> Any:
    """
    The uid of a data source reference: a dict or a uid / name string.

    :param datasource:
    :return:
    """

    return datasource.get("uid") if isinstance(datasource, dict) else datasource


def _datasource_type(datasource: Any) -> str:
    """
    The type of a data source reference, "" when unknown.

    :param datasource:
    :return:
    """

    return str(datasource.get("type") or "") if isinstance(datasource, dict) else ""


def compact_target(target: dict[str, Any], panel_datasource: Any = None) -> dict[str, Any]:
    """
    A target reduced to what tells the query apart: refId, hide, its data source when it differs from the panel's, the
    query text (query, rawSql, expr, expression, sqlExpression). InfluxDB: raw queries without the builder fields,
    builder targets as condensed measurement, select, tags and groupBy. CloudWatch: the metric and logs fields.
    Others: the short scalar fields.

    :param target:
    :param panel_datasource:
    :return:
    """

    ret: dict[str, Any] = {"refId": target.get("refId")}
    if target.get("hide"):
        ret["hide"] = True
    datasource = target.get("datasource")
    if datasource and _datasource_uid(datasource) != _datasource_uid(panel_datasource):
        ret["datasource"] = datasource
    datasource_type = _datasource_type(datasource) or _datasource_type(panel_datasource)
    labels = {key: target[key] for key in LABEL_KEYS if isinstance(target.get(key), str) and target[key]}
    if datasource_type == "influxdb" or (not datasource_type and any(key in target for key in ("select", "groupBy", "policy"))):
        if target.get("rawQuery") or not (target.get("select") or target.get("measurement")):
            if target.get("query"):
                ret["query"] = target["query"]
        else:
            ret.update({"measurement": target.get("measurement"), "select": condense_influx_select(target.get("select")),
                        "tags": condense_influx_tags(target.get("tags")), "groupBy": condense_influx_group_by(target.get("groupBy"))})
        return {**ret, **labels}
    ret.update({key: target[key] for key in TEXT_KEYS if isinstance(target.get(key), str) and target[key]})
    ret.update(labels)
    if datasource_type == "cloudwatch" or "metricName" in target or "logGroups" in target:
        return {**ret, **_cloudwatch_fields(target)}
    for key, value in target.items():
        if key in ret or key in NOISE_KEYS or key in TEXT_KEYS:
            continue
        if isinstance(value, (bool, int, float)) or (isinstance(value, str) and value and len(value) <= 200):
            ret[key] = value
    return ret


def _cloudwatch_fields(target: dict[str, Any]) -> dict[str, Any]:
    """
    The CloudWatch metric and logs fields of a target, the log group lists cut to 10 with their count.

    :param target:
    :return:
    """

    ret: dict[str, Any] = {}
    for key in CLOUDWATCH_KEYS:
        value = target.get(key)
        if value in (None, "", [], {}):
            continue
        if key in ("logGroups", "logGroupNames") and isinstance(value, list) and len(value) > 10:
            ret.update({key: value[:10], f"{key}_count": len(value)})
        else:
            ret[key] = value
    return ret


def condense_influx_select(select: Any) -> list[str]:
    """
    InfluxQL builder select parts as expressions: [[field(value), mean()]] -> ["mean(value)"].

    :param select:
    :return:
    """

    ret = []
    for parts in select if isinstance(select, list) else []:
        expression = ""
        for part in parts if isinstance(parts, list) else []:
            part_type, params = part.get("type"), [str(param) for param in part.get("params") or []]
            if part_type == "field":
                expression = params[0] if params else ""
            elif part_type == "alias":
                expression += f" AS {params[0]}" if params else ""
            elif part_type == "math":
                expression += f" {params[0]}" if params else ""
            else:
                expression = f"{part_type}({', '.join(([expression] if expression else []) + params)})"
        ret.append(expression)
    return ret


def condense_influx_tags(tags: Any) -> str:
    """
    InfluxQL builder tag filters as a WHERE clause: "host = a AND region =~ /^$region$/".

    :param tags:
    :return:
    """

    parts = []
    for index, tag in enumerate(tags if isinstance(tags, list) else []):
        condition = f"{tag.get('condition')} " if index and tag.get("condition") else ""
        parts.append(f"{condition}{tag.get('key')} {tag.get('operator') or '='} {tag.get('value')}")
    return " ".join(parts)


def condense_influx_group_by(group_by: Any) -> list[str]:
    """
    InfluxQL builder group by parts: ["time($__interval)", "tag(host)", "fill(null)"].

    :param group_by:
    :return:
    """

    return [f"{part.get('type')}({', '.join(str(param) for param in part.get('params') or [])})"
            for part in group_by if isinstance(part, dict)] if isinstance(group_by, list) else []


def describe_target(target: dict[str, Any]) -> str:
    """
    What a target shows: its alias / legend / label, else the measurement or the metric, else the query text start.

    :param target:
    :return:
    """

    for key in LABEL_KEYS:
        if isinstance(target.get(key), str) and target[key].strip():
            return target[key]
    if target.get("measurement"):
        return str(target["measurement"])
    if target.get("metricName"):
        return f"{target['namespace']} {target['metricName']}" if target.get("namespace") else str(target["metricName"])
    for key in TEXT_KEYS:
        if isinstance(target.get(key), str) and target[key].strip():
            return truncate(" ".join(target[key].split()), 80)
    return str(target.get("refId"))


def _describe_ref_id(ref_id: Any, targets: dict[Any, dict[str, Any]], queries: list[dict[str, Any]]) -> str:
    """
    describe_target of the panel target of a refId, else of the query sent.

    :param ref_id:
    :param targets: the panel targets by refId
    :param queries: the queries sent
    :return:
    """

    return describe_target(targets.get(ref_id) or next((query for query in queries if query.get("refId") == ref_id), {"refId": ref_id}))


def summarize_query_results(response: dict[str, Any], queries: list[dict[str, Any]], max_rows: int) -> dict[str, Any]:
    """
    The /api/ds/query response of query_datasource and query_datasources: the compact results of the refIds with data or
    an error (a hint for known errors), no_data_ref_ids, empty_series, truncated when rows were cut to fit.

    :param response:
    :param queries: the queries sent
    :param max_rows:
    :return: {"results", "no_data_ref_ids", "empty_series" (when any), "truncated" (when cut)}
    """

    summary, truncated = summarize_query_response_within_size(response, max_rows)
    add_error_hints(summary, queries)
    results, no_data, empty = split_results(summary, [query.get("refId") for query in queries])
    ret: dict[str, Any] = {"results": results, "no_data_ref_ids": no_data}
    if empty:
        ret["empty_series"] = empty
    if truncated:
        ret["truncated"] = True
    return ret


def summarize_panel_data(details: dict[str, Any], max_rows: int, include_queries: bool) -> dict[str, Any]:
    """
    get_panel_data_details to the panel, the variables used (long lists shortened), the labelled results of the refIds
    with data or an error (with a hint for known errors), the refIds without data (no frames, or frames without rows)
    with what their empty frames were for, and the compact queries of the refIds with a problem (all queries in full
    with include_queries). To fit, the rows are cut first, then the lists in the variables and the queries.

    :param details:
    :param max_rows:
    :param include_queries:
    :return:
    """

    panel, queries = details["panel"], details["queries"]
    targets = {target.get("refId"): target for target in panel.get("targets") or [] if isinstance(target, dict)}
    ret: dict[str, Any] = {}
    # Fewer rows first, then the lists in the variables and the queries cut.
    for rows, list_cap in [(rows, None) for rows in sorted({max_rows, min(max_rows, 20), min(max_rows, 5), 0}, reverse=True)] + [(0, 10), (0, 3)]:
        summary = summarize_query_response(details["response"], rows)
        add_error_hints(summary, queries, targets)
        results, no_data, empty = split_results(summary, [query.get("refId") for query in queries])
        results = {ref_id: {"label": _describe_ref_id(ref_id, targets, queries), **result} for ref_id, result in results.items()}
        problems = set(no_data) | {ref_id for ref_id, result in results.items() if result.get("error")}
        ret = {"panel": {"id": panel.get("id"), "title": panel.get("title"), "type": panel.get("type")},
               "resolved_variables": compact_resolved_variables(details["resolved_variables"], min(list_cap or RESOLVED_VALUES_SHOWN, RESOLVED_VALUES_SHOWN)),
               "results": results, "no_data_ref_ids": no_data}
        if empty:
            ret["empty_series"] = empty
        if include_queries:
            ret["queries"] = [{key: value for key, value in query.items() if key != "maxDataPoints"} for query in queries]
        elif problems:
            ret["queries"] = {query.get("refId"): compact_target(query, panel.get("datasource")) for query in queries
                              if query.get("refId") in problems}
        if list_cap and "queries" in ret:
            ret["queries"] = shrink_lists(ret["queries"], list_cap)
        if details["warnings"]:
            # The snapshot layer keeps the full texts, the tool output cuts them.
            ret["warnings"] = [truncate(str(warning), TEXT_LENGTH) for warning in details["warnings"]]
        if rows < max_rows or list_cap:
            ret["truncated"] = True
        if len(json.dumps(ret, default=str)) <= MAX_OUTPUT_CHARACTERS:
            return ret
    for result in ret["results"].values():
        result["frames"] = result.get("frames", [])[:3]
    return ret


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


def safe_settings(integration_type: Any, settings: Any) -> dict[str, Any]:
    """
    The allowlisted settings of an integration (CONTACT_POINT_SETTINGS), nested again. Values looking like URLs or
    email addresses are redacted, templates cut, secure ("[REDACTED]") and structured values dropped.

    :param integration_type:
    :param settings:
    :return:
    """

    allowed = set(CONTACT_POINT_SETTINGS.get(str(integration_type), ())) | set(GENERIC_CONTACT_POINT_SETTINGS)
    ret: dict[str, Any] = {}
    for path, value in Receiver.flatten_settings(settings if isinstance(settings, dict) else {}).items():
        if path not in allowed:
            continue
        if isinstance(value, list):
            value = [_safe_setting_value(path, item) for item in value[:20]]
            value = [item for item in value if item is not None]
        else:
            value = _safe_setting_value(path, value)
        if value is None:
            continue
        parent = ret
        *keys, last = path.split(".")
        for key in keys:
            parent = parent.setdefault(key, {})
        parent[last] = value
    return ret


def _safe_setting_value(path: str, value: Any) -> Any:
    """
    One allowlisted setting value.

    :param path:
    :param value:
    :return: None - dropped
    """

    if isinstance(value, (bool, int, float)):
        return value
    if not isinstance(value, str) or value == GrafanaAPI.PROVISIONING_SECRET_VALUE:
        return None
    if path.split(".")[-1] in TEMPLATE_SETTINGS:
        return redact_text(value)
    if EMAIL_REGEX.search(value) or URL_REGEX.search(value):
        return REDACTED
    return truncate(value, 200)


def summarize_receiver(receiver: Receiver) -> dict[str, Any]:
    """
    Contact point to a compact view: identity, provenance, usage and the integrations with their allowlisted settings.
    Secret values are never returned: secure_fields lists only the setting paths that have one stored.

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
                              "settings": safe_settings(integration.get("type"), integration.get("settings"))}
                             for integration in receiver.integrations if isinstance(integration, dict)]}


def _frame_columns(frame: dict[str, Any]) -> tuple[dict[str, list[Any]], dict[str, str]]:
    """
    A data frame's columns by field name, and the labels of its fields.

    :param frame:
    :return:
    """

    fields = (frame.get("schema") or {}).get("fields") or []
    values = (frame.get("data") or {}).get("values") or []
    labels: dict[str, str] = {}
    for field in fields:
        labels.update(field.get("labels") or {})
    return {str(field.get("name")): values[index] if index < len(values) else [] for index, field in enumerate(fields)}, labels


def _json_value(value: Any) -> dict[str, Any]:
    """
    A frame cell holding JSON, as a dict.

    :param value:
    :return:
    """

    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def state_history_transitions(frame: dict[str, Any]) -> list[dict[str, Any]]:
    """
    The transitions of a state history frame: Loki ("line" entries) or annotations (text, prev, next, data).

    :param frame:
    :return: [{"time", "rule_uid", "rule_title", "labels", "previous", "current", "values", "error"}]
    """

    columns, frame_labels = _frame_columns(frame)
    times = columns.get("time") or []
    transitions = []
    for index, time_value in enumerate(times):
        if "line" in columns:
            entry = _json_value(columns["line"][index] if index < len(columns["line"]) else None)
            transitions.append({"time": time_value, "rule_uid": entry.get("ruleUID"), "rule_title": entry.get("ruleTitle"),
                                "labels": entry.get("labels") or {}, "previous": entry.get("previous"),
                                "current": entry.get("current"), "values": entry.get("values"), "error": entry.get("error")})
            continue

        def cell(name: str, row: int = index) -> Any:
            column = columns.get(name) or []
            return column[row] if row < len(column) else None

        data = _json_value(cell("data"))
        match = ANNOTATION_TEXT_REGEX.match(str(cell("text") or ""))
        transitions.append({"time": time_value, "rule_uid": frame_labels.get("ruleUID"),
                            "rule_title": match.group("title") if match else None,
                            "labels": dict(LABEL_PAIR_REGEX.findall(match.group("labels"))) if match else {},
                            "previous": cell("prev"), "current": cell("next"),
                            "values": data.get("values"), "error": data.get("error") or ("No data" if data.get("noData") else None)})
    return transitions


def summarize_state_history(frame: dict[str, Any], limit: int) -> dict[str, Any]:
    """
    State history frame to transitions (newest first) and a summary: count per transition and the firing times, so
    flapping shows.

    :param frame:
    :param limit:
    :return:
    """

    transitions = sorted(state_history_transitions(frame), key=lambda item: item["time"] or 0, reverse=True)
    counts: dict[str, int] = {}
    firing_times = []
    for transition in transitions:
        key = f"{transition['previous']} -> {transition['current']}"
        counts[key] = counts.get(key, 0) + 1
        if str(transition["current"] or "").startswith("Alerting"):
            firing_times.append(transition["time"])
    ret: dict[str, Any] = {
        "summary": {"count": len(transitions), "transitions": counts, "firing_count": len(firing_times),
                    "first_firing": to_iso(min(firing_times)) if firing_times else None,
                    "last_firing": to_iso(max(firing_times)) if firing_times else None},
        "transitions": [{"time": to_iso(transition["time"]), "rule_uid": transition["rule_uid"], "rule_title": transition["rule_title"],
                         "labels": safe_labels(transition["labels"]), "previous": transition["previous"],
                         "current": transition["current"], "values": transition["values"],
                         **({"error": redact_message(transition["error"], 300)} if transition["error"] else {})}
                        for transition in transitions[:limit]],
        "truncated": len(transitions) >= limit}
    if not (frame.get("schema") or {}).get("fields"):
        ret["note"] = ("No state history fields returned: the state history may be disabled on this Grafana "
                       "([unified_alerting.state_history] enabled)")
    return fit_to_size(ret, "transitions")


def summarize_alertmanager_alert(alert: dict[str, Any]) -> dict[str, Any]:
    """
    An Alertmanager alert: name, rule, folder, labels, state, what silences or inhibits it, the receivers it was
    sent to, times, summary and description.

    :param alert:
    :return:
    """

    labels, annotations, status = alert.get("labels") or {}, alert.get("annotations") or {}, alert.get("status") or {}
    ret = {"alertname": labels.get("alertname"), "rule_uid": labels.get("__alert_rule_uid__"), "folder": labels.get("grafana_folder"),
           "labels": safe_labels({key: value for key, value in labels.items() if key not in ("alertname", "grafana_folder")}),
           "state": status.get("state"), "silenced_by": status.get("silencedBy") or [],
           "inhibited_by": status.get("inhibitedBy") or [],
           "receivers": [receiver.get("name") for receiver in alert.get("receivers") or [] if isinstance(receiver, dict)],
           "starts_at": to_iso(alert.get("startsAt")), "updated_at": to_iso(alert.get("updatedAt")),
           "ends_at": to_iso(alert.get("endsAt"))}
    if status.get("mutedBy"):
        ret["muted_by"] = status["mutedBy"]
    for key in ["summary", "description"]:
        if annotations.get(key):
            ret[key] = redact_text(annotations[key])
    return ret


def summarize_silence(silence: dict[str, Any]) -> dict[str, Any]:
    """
    A silence: id, state, matchers, times, creator (no email), comment and the rule it silences.

    :param silence:
    :return:
    """

    metadata = silence.get("metadata") or {}
    return {"id": silence.get("id"), "state": (silence.get("status") or {}).get("state"),
            "matchers": [{"name": matcher.get("name"), "value": redact_text(matcher.get("value"), 200),
                          "is_regex": bool(matcher.get("isRegex")), "is_equal": matcher.get("isEqual", True) is not False}
                         for matcher in silence.get("matchers") or [] if isinstance(matcher, dict)],
            "starts_at": to_iso(silence.get("startsAt")), "ends_at": to_iso(silence.get("endsAt")),
            "created_by": redact_text(silence.get("createdBy"), 100), "comment": redact_text(silence.get("comment"), 200),
            "rule_titles": [metadata["rule_title"]] if metadata.get("rule_title") else []}


def summarize_annotation(annotation: dict[str, Any], rules_by_id: dict[int, dict[str, Any]] | None = None) -> dict[str, Any]:
    """
    An annotation: time, end, text, tags, dashboard, panel, login (no email), alert state fields. Alert annotations:
    alert_id, rule_uid (alertUID, else looked up by alertId in rules_by_id) and rule_deleted when the rule no longer
    exists; the alert name only when Grafana set one (it does not for Grafana managed rules).

    :param annotation:
    :param rules_by_id: GrafanaAPI.get_alert_rule_ids, None when not looked up
    :return:
    """

    ret: dict[str, Any] = {"time": to_iso(annotation.get("time")), "text": redact_text(annotation.get("text")),
                           "tags": [redact_text(tag, 100) for tag in annotation.get("tags") or []],
                           "dashboard_uid": annotation.get("dashboardUID"), "panel_id": annotation.get("panelId"),
                           "login": redact_text(annotation.get("login"), 100) or None,
                           "type": "alert" if annotation.get("alertId") or annotation.get("alertUID") else "annotation"}
    if annotation.get("timeEnd") and annotation.get("timeEnd") != annotation.get("time"):
        ret["time_end"] = to_iso(annotation["timeEnd"])
    if annotation.get("alertId") or annotation.get("alertUID") or annotation.get("newState"):
        alert: dict[str, Any] = {"new_state": annotation.get("newState"), "prev_state": annotation.get("prevState")}
        if annotation.get("alertName"):
            alert["name"] = redact_text(annotation["alertName"], 200)
        alert_id, alert_uid = annotation.get("alertId"), annotation.get("alertUID")
        if alert_id:
            alert["alert_id"] = alert_id
        if alert_uid == ORPHANED_ALERT_RULE:
            alert.update({"rule_uid": None, "rule_deleted": True})
        elif alert_uid:
            alert["rule_uid"] = alert_uid
        elif alert_id and rules_by_id is not None:
            rule = rules_by_id.get(alert_id)
            alert.update({"rule_uid": rule["uid"]} if rule else {"rule_uid": None, "rule_deleted": True})
        ret["alert"] = alert
    return ret


def summarize_time_interval(interval: dict[str, Any]) -> dict[str, Any]:
    """
    A mute / active time interval: name and the ranges, times as "start-end".

    :param interval:
    :return:
    """

    ranges = []
    for item in interval.get("time_intervals") or []:
        if not isinstance(item, dict):
            continue
        times = [f"{time.get('start_time')}-{time.get('end_time')}" for time in item.get("times") or [] if isinstance(time, dict)]
        ranges.append({key: value for key, value in [("times", times), ("weekdays", item.get("weekdays")),
                                                     ("days_of_month", item.get("days_of_month")), ("months", item.get("months")),
                                                     ("years", item.get("years")), ("location", item.get("location"))] if value})
    return {"name": interval.get("name"), "time_intervals": ranges}


def condition_instances(result: dict[str, Any]) -> list[dict[str, Any]]:
    """
    The alert condition per series: labels, the last value, firing (non-zero) or normal.

    :param result: the condition refId's result
    :return:
    """

    instances = []
    for frame in result.get("frames") or []:
        fields = (frame.get("schema") or {}).get("fields") or []
        columns = (frame.get("data") or {}).get("values") or []
        for field, column in zip(fields, columns):
            if field.get("type") != "number":
                continue
            values = [value for value in column or [] if isinstance(value, (int, float)) and not isinstance(value, bool)]
            value = values[-1] if values else None
            state = "no value" if value is None or value != value else "firing" if value != 0 else "normal"  # pylint: disable= comparison-with-itself
            instances.append({"labels": safe_labels(field.get("labels")), "value": value, "state": state})
    return instances


def summarize_evaluation(evaluation: dict[str, Any], max_rows: int = 5) -> dict[str, Any]:
    """
    GrafanaAPI.evaluate_alert_rule to the rule, the compact results per refId, the condition per series and notes on
    the no data and error states.

    :param evaluation:
    :param max_rows:
    :return:
    """

    definition, response = evaluation["definition"], evaluation["response"]
    condition = definition.get("condition") or (definition["data"][-1].get("refId") if definition.get("data") else None)
    results = summarize_query_response(response, max_rows)
    condition_result = (response.get("results") or {}).get(condition) or {}
    instances = condition_instances(condition_result)
    notes = []
    if condition_result.get("error"):
        notes.append(f"The condition {condition} failed: the rule's error state {definition.get('exec_err_state')!r} applies")
    elif not instances:
        notes.append(f"The condition {condition} returned no series: the rule's no data state {definition.get('no_data_state')!r} applies")
    for query in definition.get("data") or []:
        ref_id = query.get("refId")
        if ref_id == condition or query.get("datasourceUid") in AlertRule.EXPRESSION_DATASOURCE_UIDS:
            continue
        if ref_id in results and is_no_data(results[ref_id]):
            notes.append(f"The query {ref_id} returned no rows: when the condition gets no data the rule's no data state "
                         f"{definition.get('no_data_state')!r} applies")
    if definition.get("paused"):
        notes.append("The rule is paused: Grafana does not evaluate it")
    ret = {"uid": definition.get("uid"), "title": definition.get("title"), "condition": condition,
           "no_data_state": definition.get("no_data_state"), "exec_err_state": definition.get("exec_err_state"),
           "evaluated_at": evaluation.get("evaluated_at"), "endpoint": evaluation.get("endpoint"),
           "summary": {state: len([item for item in instances if item["state"] == state]) for state in ("firing", "normal", "no value")},
           "condition_result": instances, "results": results, "notes": notes}
    return fit_to_size(ret, "condition_result")


def summarize_search(hits: list[dict[str, Any]], scan: dict[str, Any] | None, text: str, tag: str, limit: int) -> dict[str, Any]:
    """
    /api/search hits and panel scan matches merged per dashboard.

    :param hits:
    :param scan:
    :param text:
    :param tag:
    :param limit:
    :return:
    """

    dashboards: dict[str, dict[str, Any]] = {}

    def entry(hit: dict[str, Any]) -> dict[str, Any]:
        return dashboards.setdefault(hit.get("uid"), {"uid": hit.get("uid"), "title": hit.get("title"),
                                                      "folder": hit.get("folderTitle"), "tags": hit.get("tags") or [],
                                                      "matched_by": [], "panels": []})

    for hit in hits:
        entry(hit)["matched_by"].append("title" if text else "tag")
    for match in (scan or {}).get("matches") or []:
        item = entry(match["dashboard"])
        item["matched_by"].append("panel")
        item["panels"] = match["panels"][:20]
    ret: dict[str, Any] = {"dashboards": list(dashboards.values())[:limit], "truncated": len(dashboards) > limit}
    if scan is not None:
        ret["scanned_dashboards"] = scan["scanned"]
        ret["scan_truncated"] = scan["truncated"]
        if scan["truncated"]:
            ret["note"] = (f"The panel scan stopped after {scan['scanned']} dashboards: narrow it with tag, or search the "
                           f"titles only")
    if tag and not text:
        ret["note"] = ret.get("note") or f"Dashboards tagged {tag!r}"
    return fit_to_size(ret, "dashboards")


def redact_route(route: dict[str, Any]) -> dict[str, Any]:
    """
    A compact route with its matcher values redacted, recursively.

    :param route:
    :return: route
    """

    if route.get("matchers"):
        route["matchers"] = [redact_text(matcher, 200) for matcher in route["matchers"]]
    for child in route.get("routes") or []:
        redact_route(child)
    return route


def count_routes(route: dict[str, Any]) -> int:
    """
    The number of routes of a normalized tree.

    :param route:
    :return:
    """

    return 1 + sum(count_routes(child) for child in route["routes"])
