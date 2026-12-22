"""
The single-snapshot health check: the problems that exist now (unhealthy data sources, panels with errors or no data,
invalid variables, missing data sources and plugins, failing alert rules, missing contact points) and the upgrade risks
(Angular or deprecated plugins, panel types Grafana migrates, unsigned plugins, old dashboard schemas, plugins that do
not support the target version). Findings use the comparison's finding model, classification current_state.
"""

import functools
import re
from typing import Any
from urllib.parse import quote, urlencode

from horey.grafana_api.snapshot_capture import special_datasource
from horey.grafana_api.snapshot_findings import Finding, finalize_findings, new_finding
from horey.grafana_api.snapshot_fingerprint import mask_volatile
from horey.grafana_api.snapshot_storage import SnapshotStorage, safe_name

# Panel types Grafana replaces when the dashboard loads.
AUTO_MIGRATED_PANEL_TYPES = {"graph": "timeseries", "table-old": "table", "singlestat": "stat", "grafana-singlestat-panel": "stat",
                             "grafana-piechart-panel": "piechart", "grafana-worldmap-panel": "geomap"}
# Dashboards below this schemaVersion (Grafana 9) are reported as old.
OLD_SCHEMA_VERSION = 36
UNSIGNED_SIGNATURES = ("unsigned", "invalid", "modified")
VERSION_REGEX = re.compile(r"^(\d+|x|\*)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?")


class SnapshotView:
    """
    Read access to one snapshot's files, with the lookups the health check and the comparison share.
    """

    def __init__(self, storage: SnapshotStorage, snapshot_id: str, manifest: dict[str, Any] | None = None) -> None:
        self.storage = storage
        self.id = snapshot_id
        self.manifest = manifest if manifest is not None else storage.load_manifest(snapshot_id)
        self.server_url = str(self.manifest.get("server_url") or "")

    def read(self, relative_path: str, default: Any = None) -> Any:
        """
        A file of the snapshot, default when missing or unreadable.

        :param relative_path:
        :param default:
        :return:
        """

        try:
            value = self.storage.read_json(self.id, relative_path, default)
        except ValueError:
            return default
        return default if value is None else value

    @functools.cached_property
    def datasources(self) -> dict[str, dict[str, Any]]:
        """
        The data sources by uid.

        :return:
        """

        return {str(item.get("uid")): item for item in (self.read("datasources/list.json", {}) or {}).get("datasources") or []}

    @functools.cached_property
    def plugins(self) -> dict[str, dict[str, Any]]:
        """
        The plugins by id.

        :return:
        """

        return {str(item.get("id")): item for item in (self.read("server/plugins.json", {}) or {}).get("plugins") or []}

    @functools.cached_property
    def folders(self) -> dict[str, dict[str, Any]]:
        """
        The folders by uid.

        :return:
        """

        return {str(item.get("uid")): item for item in (self.read("folders.json", {}) or {}).get("folders") or []}

    @functools.cached_property
    def dashboards(self) -> dict[str, dict[str, Any]]:
        """
        The plan's dashboards by uid.

        :return:
        """

        return {str(entry.get("uid")): entry for entry in (self.manifest.get("plan") or {}).get("dashboards") or []}

    def base(self, dashboard_uid: str) -> str:
        """
        dashboards/<uid>.

        :param dashboard_uid:
        :return:
        """

        return f"dashboards/{safe_name(dashboard_uid)}"

    def files(self, relative_dir: str) -> list[str]:
        """
        The file names of a directory.

        :param relative_dir:
        :return:
        """

        return self.storage.list_files(self.id, relative_dir)

    def panels(self, dashboard_uid: str) -> dict[str, dict[str, Any]]:
        """
        The normalized panels of a dashboard by file key.

        :param dashboard_uid:
        :return:
        """

        base = self.base(dashboard_uid)
        return {name[:-5]: self.read(f"{base}/panels/{name}", {}) for name in self.files(f"{base}/panels") if name.endswith(".json")}

    def variables(self, dashboard_uid: str) -> dict[str, dict[str, Any]]:
        """
        The variable files of a dashboard by variable name.

        :param dashboard_uid:
        :return:
        """

        base = self.base(dashboard_uid)
        documents = [self.read(f"{base}/variables/{name}", {}) for name in self.files(f"{base}/variables")]
        return {str(document.get("name")): document for document in documents if document}

    def data_keys(self, dashboard_uid: str) -> list[str]:
        """
        The panel keys that have a data file.

        :param dashboard_uid:
        :return:
        """

        return [name[:-5] for name in self.files(f"{self.base(dashboard_uid)}/data") if name.endswith(".json") and not name.endswith(".rows.json.gz")]

    def location(self, dashboard_uid: str | None = None, panel: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
        """
        A finding location: dashboard uid and title, folder title, panel id and title, plus extra keys.

        :param dashboard_uid:
        :param panel: a data file or a normalized panel
        :param extra:
        :return:
        """

        ret: dict[str, Any] = {}
        if dashboard_uid:
            entry = self.dashboards.get(dashboard_uid) or {}
            folder = self.folders.get(str(entry.get("folder_uid"))) or {}
            ret.update({"dashboard_uid": dashboard_uid, "dashboard_title": entry.get("title"), "folder_title": folder.get("title")})
        if panel:
            model = panel.get("model") or {}
            ret.update({"panel_id": panel.get("panel_id", model.get("id")), "panel_title": panel.get("panel_title") or model.get("title")})
        if extra.get("datasource_uid") and "datasource_name" not in extra:
            datasource = self.datasources.get(str(extra["datasource_uid"])) or {}
            extra = {**extra, "datasource_name": datasource.get("name"), "datasource_type": extra.get("datasource_type") or datasource.get("type")}
        ret.update(extra)
        return ret

    def panel_link(self, dashboard_uid: str, data: dict[str, Any]) -> str | None:
        """
        A link to the panel at the captured window, with the variable values the data used.

        :param dashboard_uid:
        :param data: the panel's data file
        :return:
        """

        window = data.get("window") or {}
        if not self.server_url or data.get("panel_id") is None or "from" not in window:
            return None
        params: list[tuple[str, Any]] = [("viewPanel", data["panel_id"]), ("from", window["from"]), ("to", window["to"])]
        for name, value in sorted(((data.get("variables") or {}).get("used") or {}).items()):
            for item in value if isinstance(value, list) else [value]:
                params.append((f"var-{name}", item))
        return f"{self.server_url}/d/{quote(str(dashboard_uid), safe='')}?{urlencode(params)}"

    def step_fields(self, dashboard_uid: str, data: dict[str, Any], key: str) -> dict[str, Any]:
        """
        The fields of the next step templates for a panel: its window, variables and query parameters, and where its
        data file is.

        :param dashboard_uid:
        :param data:
        :param key:
        :return:
        """

        window, params = data.get("window") or {}, data.get("query_parameters") or {}
        path = f"{self.base(dashboard_uid)}/data/{safe_name(key)}.json"
        return {"time_from": str(window.get("from")) if window.get("from") is not None else None,
                "time_to": str(window.get("to")) if window.get("to") is not None else None,
                "variables": repr((data.get("variables") or {}).get("used") or {}), "max_data_points": params.get("max_data_points"),
                "interval_ms": params.get("interval_ms"), "after_evidence": path, "after_snapshot_id": self.id, "after_path": path,
                "anchor": self.manifest.get("anchor")}


def _version_tuple(text: str) -> tuple[int, int, int] | None:
    """
    A version with x / * wildcards as -1.

    :param text:
    :return:
    """

    match = VERSION_REGEX.match(text.strip().lstrip("v"))
    if match is None:
        return None
    return tuple(-1 if part in (None, "x", "*") else int(part) for part in match.groups())  # type: ignore[return-value]


def _comparator_ok(comparator: str, version: tuple[int, int, int]) -> bool | None:
    """
    One semver comparator: >=, <=, >, <, =, ^, ~ or a bare (wildcard) version.

    :param comparator:
    :param version:
    :return: None when it does not parse
    """

    match = re.match(r"^(>=|<=|>|<|=|\^|~)?\s*(.+)$", comparator.strip())
    bound = _version_tuple(match.group(2)) if match else None
    if match is None or bound is None:
        return None
    operator = match.group(1) or "="
    floor = tuple(max(part, 0) for part in bound)
    if operator == "^":
        upper = (floor[0] + 1, 0, 0) if floor[0] > 0 else (0, floor[1] + 1, 0)
        return floor <= version < upper
    if operator == "~":
        return floor <= version < (floor[0], floor[1] + 1, 0)
    if operator == "=" and -1 in bound:
        return all(part in (-1, actual) for part, actual in zip(bound, version))
    return {">=": version >= floor, "<=": version <= floor, ">": version > floor, "<": version < floor, "=": version == floor}[operator]


def version_satisfies(version: str, requirement: str) -> bool | None:
    """
    Whether a Grafana version meets a plugin's grafanaDependency, e.g. ">=10.4.0", ">=10.0.0 <12.0.0", "^11.0.0".

    :param version:
    :param requirement:
    :return: None when either does not parse
    """

    actual = _version_tuple(version)
    if actual is None or -1 in actual:
        return None
    any_result = None
    for alternative in requirement.split("||"):
        results = [_comparator_ok(comparator, actual) for comparator in re.findall(r"(?:>=|<=|>|<|=|\^|~)?\s*[\dx*.]+", alternative)]
        if not results or None in results:
            continue
        any_result = bool(any_result) or all(results)
    return any_result


def health_check(storage: SnapshotStorage, snapshot_id: str, target_version: str | None = None) -> list[Finding]:
    """
    The problems a snapshot shows by itself, and the upgrade risks; target_version adds the plugins that do not
    support it. Identical problems are grouped.

    :param storage:
    :param snapshot_id:
    :param target_version: e.g. "13.4.0"
    :return: findings, classification current_state, most severe first
    """

    return health_check_files(storage, snapshot_id, None, target_version)


def health_check_files(storage: SnapshotStorage, snapshot_id: str, manifest: dict[str, Any] | None, target_version: str | None = None) -> list[Finding]:
    """
    health_check with the manifest already in memory (while the snapshot is finalized).

    :param storage:
    :param snapshot_id:
    :param manifest:
    :param target_version:
    :return:
    """

    return finalize_findings(collect_health_findings(SnapshotView(storage, snapshot_id, manifest), target_version))


def collect_health_findings(view: SnapshotView, target_version: str | None = None) -> list[Finding]:
    """
    Every health finding of a snapshot, not grouped yet.

    :param view:
    :param target_version:
    :return:
    """

    findings: list[Finding] = []
    findings += _server_findings(view)
    findings += _datasource_findings(view)
    for uid, entry in sorted(view.dashboards.items()):
        findings += _dashboard_findings(view, uid, entry)
    findings += _library_panel_findings(view)
    findings += _alerting_findings(view)
    findings += _plugin_findings(view, target_version)
    return findings


def _server_findings(view: SnapshotView) -> list[Finding]:
    """
    An incomplete snapshot, an unhealthy database.

    :param view:
    :return:
    """

    findings = []
    if view.manifest.get("status") != "complete":
        findings.append(new_finding("snapshot_incomplete", {"item": view.id}, message=str(view.manifest.get("status"))))
    database = (view.read("server/health.json", {}) or {}).get("database")
    if database not in (None, "ok"):
        findings.append(new_finding("server_database_unhealthy", {"item": "server"}, classification="current_state", after=database,
                                    message=f"database {database}", path="server/health.json"))
    for name in ("server/health.json", "server/build_info.json", "server/plugins.json", "folders.json", "datasources/list.json"):
        error = (view.read(name, {}) or {}).get("capture_error")
        if error:
            findings.append(new_finding("alerting_capture_error" if name.startswith("alerting") else "dashboard_capture_error", {"item": name},
                                        message=error.get("message_masked") or "", path=name,
                                        evidence=[{"side": "snapshot", "snapshot_id": view.id, "path": name, "pointer": "/capture_error"}]))
    return findings


def _datasource_findings(view: SnapshotView) -> list[Finding]:
    """
    Unhealthy data sources and health checks that could not run.

    :param view:
    :return:
    """

    findings = []
    for uid, datasource in sorted(view.datasources.items()):
        path = f"datasources/{safe_name(uid)}/health.json"
        health = view.read(path, {}) or {}
        location = view.location(datasource_uid=uid, datasource_name=datasource.get("name"), datasource_type=datasource.get("type"))
        evidence = [{"side": "snapshot", "snapshot_id": view.id, "path": path, "pointer": ""}]
        if health.get("capture_error"):
            findings.append(new_finding("datasource_health_not_checked", location, message=health["capture_error"].get("message_masked") or "",
                                        evidence=evidence, path=path))
        elif health.get("status") not in (None, "OK", "NOT_SUPPORTED"):
            findings.append(new_finding("datasource_unhealthy", location, message=health.get("message_masked") or mask_volatile(health.get("message")),
                                        after=health.get("status"), evidence=evidence, path=path))
    return findings


def _dashboard_findings(view: SnapshotView, uid: str, entry: dict[str, Any]) -> list[Finding]:
    """
    One dashboard: capture errors, panels (missing data sources and plugins, migrations, Angular plugins), data
    (capture and query errors, no data), variables, an old schema.

    :param view:
    :param uid:
    :param entry:
    :return:
    """

    findings: list[Finding] = []
    base = view.base(uid)
    if entry.get("state") == "error":
        error = (view.read(f"{base}/meta.json", {}) or {}).get("capture_error") or {}
        return [new_finding("dashboard_capture_error", view.location(uid), message=error.get("message_masked") or "", path=f"{base}/meta.json")]
    if entry.get("state") == "missing":
        return []
    meta = view.read(f"{base}/meta.json", {}) or {}
    schema = meta.get("schema_version")
    if isinstance(schema, int) and schema < OLD_SCHEMA_VERSION:
        findings.append(new_finding("dashboard_old_schema", view.location(uid), before=schema, path=f"{base}/meta.json"))
    for key, panel in sorted(view.panels(uid).items()):
        findings += _panel_findings(view, uid, key, panel)
    for key in view.data_keys(uid):
        findings += _data_findings(view, uid, key, view.read(f"{base}/data/{key}.json", {}) or {})
    for name, variable in sorted(view.variables(uid).items()):
        location = view.location(uid, variable=name)
        path = f"{base}/variables/{safe_name(name)}.json"
        evidence = [{"side": "snapshot", "snapshot_id": view.id, "path": path, "pointer": ""}]
        if variable.get("options_error"):
            findings.append(new_finding("variable_options_error", location, message=variable["options_error"].get("message_masked") or "", evidence=evidence, path=path))
        elif variable.get("resolution_error"):
            findings.append(new_finding("variable_resolution_error", location, message=variable["resolution_error"].get("message_masked") or "",
                                        evidence=evidence, path=path))
        if variable.get("current_is_valid") is False:
            findings.append(new_finding("variable_invalid", location, before=(variable.get("definition") or {}).get("current", {}).get("value"),
                                        after=variable.get("fallback_value"), evidence=evidence, path=path))
    return findings


def _panel_findings(view: SnapshotView, uid: str, key: str, panel: dict[str, Any]) -> list[Finding]:
    """
    A panel's definition: missing data sources and plugins, panel types Grafana migrates, Angular or deprecated plugins.

    :param view:
    :param uid:
    :param key:
    :param panel:
    :return:
    """

    findings = []
    model = panel.get("model") or {}
    panel_type = str(model.get("type") or "")
    path = f"{view.base(uid)}/panels/{safe_name(key)}.json"
    location = view.location(uid, panel)
    if panel_type and panel_type != "row":
        plugin = view.plugins.get(panel_type)
        if view.plugins and plugin is None and panel_type not in AUTO_MIGRATED_PANEL_TYPES:
            findings.append(new_finding("dashboard_missing_plugin", {**location, "plugin_id": panel_type}, message=panel_type, path=path))
        if panel_type in AUTO_MIGRATED_PANEL_TYPES:
            findings.append(new_finding("panel_type_auto_migrated", {**location, "plugin_id": panel_type}, message=panel_type, path=path,
                                        details={"migrates_to": AUTO_MIGRATED_PANEL_TYPES[panel_type]}))
        if plugin and (plugin.get("angular_detected") or plugin.get("deprecated")):
            findings.append(new_finding("plugin_angular_or_deprecated", {**location, "plugin_id": panel_type}, message=panel_type, path=path))
    if not panel.get("has_queries"):
        return findings
    references = {model.get("datasource")} if isinstance(model.get("datasource"), str) else set()
    references |= {str((reference or {}).get("uid")) for reference in [model.get("datasource")] if isinstance(reference, dict)}
    references |= {str((target.get("datasource") or {}).get("uid")) if isinstance(target.get("datasource"), dict) else str(target.get("datasource"))
                   for target in model.get("targets") or [] if isinstance(target, dict) and target.get("datasource") and not target.get("hide")}
    names = {str(datasource.get("name")) for datasource in view.datasources.values()}
    for reference in sorted(reference for reference in references if reference and reference != "None"):
        if "$" in reference or special_datasource(reference) or reference in view.datasources or reference in names or not view.datasources:
            continue
        findings.append(new_finding("dashboard_missing_datasource", {**location, "datasource_uid": reference}, message=reference, path=path))
    return findings


def _data_findings(view: SnapshotView, uid: str, key: str, data: dict[str, Any]) -> list[Finding]:
    """
    A panel's data: capture errors, query errors, no data on every refId.

    :param view:
    :param uid:
    :param key:
    :param data:
    :return:
    """

    path = f"{view.base(uid)}/data/{safe_name(key)}.json"
    location = view.location(uid, data)
    common = {"urls": {"after": view.panel_link(uid, data)} if view.panel_link(uid, data) else {},
              "step_fields": view.step_fields(uid, data, key), "path": path}
    if data.get("status") == "capture_error":
        error = data.get("error") or {}
        return [new_finding("panel_capture_error", location, message=error.get("message_masked") or "", after=error.get("type"),
                            evidence=[{"side": "snapshot", "snapshot_id": view.id, "path": path, "pointer": "/error"}], **common)]
    findings = []
    results = data.get("results") or {}
    for ref_id, result in sorted(results.items()):
        evidence = [{"side": "snapshot", "snapshot_id": view.id, "path": path, "pointer": f"/results/{ref_id}"}]
        datasource = _ref_datasource(data, ref_id)
        if result.get("status") == "error":
            findings.append(new_finding("panel_query_error", {**location, "ref_id": ref_id, **datasource}, message=result.get("error_masked") or "",
                                        evidence=evidence, **common))
        elif result.get("status") == "capture_error":
            findings.append(new_finding("panel_capture_error", {**location, "ref_id": ref_id}, message=result.get("error_masked") or "",
                                        after=result.get("error_type"), evidence=evidence, **common))
    statuses = [result.get("status") for result in results.values()]
    if statuses and all(status == "no_data" for status in statuses):
        datasource = _ref_datasource(data, next(iter(results)))
        findings.append(new_finding("panel_no_data", {**location, **datasource},
                                    message=f"no data from {datasource.get('datasource_type') or '?'} {datasource.get('datasource_uid') or '?'}",
                                    evidence=[{"side": "snapshot", "snapshot_id": view.id, "path": path, "pointer": "/results"}], **common))
    return findings


def _ref_datasource(data: dict[str, Any], ref_id: str) -> dict[str, Any]:
    """
    The data source of a refId's query.

    :param data:
    :param ref_id:
    :return: {"datasource_uid", "datasource_type"} or {}
    """

    for query in data.get("queries") or []:
        if query.get("refId") == ref_id:
            datasource = query.get("datasource") or {}
            return {"datasource_uid": datasource.get("uid"), "datasource_type": datasource.get("type")}
    return {}


def _library_panel_findings(view: SnapshotView) -> list[Finding]:
    """
    Library panels that failed to load.

    :param view:
    :return:
    """

    findings = []
    for name in view.files("library_panels"):
        document = view.read(f"library_panels/{name}", {}) or {}
        if document.get("capture_error"):
            findings.append(new_finding("library_panel_load_error", {"library_panel_uid": document.get("uid"), "item": document.get("uid")},
                                        message=document["capture_error"].get("message_masked") or "", path=f"library_panels/{name}"))
    return findings


def _alerting_findings(view: SnapshotView) -> list[Finding]:
    """
    Rules in Error or NoData, failing evaluations, contact points referenced but missing, alerting capture errors.

    :param view:
    :return:
    """

    findings = []
    plan = view.manifest.get("plan") or {}
    if plan.get("alert_rules_error"):
        findings.append(new_finding("alerting_capture_error", {"item": "alerting/rules"}, message=plan["alert_rules_error"].get("message_masked") or ""))
    rules = {uid: (view.read(f"alerting/rules/{safe_name(uid)}.json", {}) or {}).get("normalized") or {} for uid in plan.get("alert_rules") or []}
    states = (view.read("alerting/states.json", {}) or {}).get("states") or {}
    for uid, state in sorted(states.items()):
        location = {"alert_rule_uid": uid, "alert_rule_title": (rules.get(uid) or {}).get("title") or state.get("name")}
        health = str(state.get("health") or "").lower()
        if health == "error" or str(state.get("state") or "").lower() == "error":
            findings.append(new_finding("alert_rule_error_state", location, message=mask_volatile(state.get("last_error") or ""), path="alerting/states.json"))
        elif health == "nodata":
            findings.append(new_finding("alert_rule_nodata_state", location, path="alerting/states.json"))
    for uid, rule in sorted(rules.items()):
        path = f"alerting/evaluations/{safe_name(uid)}.json"
        evaluation = view.read(path, {}) or {}
        if evaluation.get("status") in ("error", "capture_error"):
            findings.append(new_finding("alert_rule_evaluation_error", {"alert_rule_uid": uid, "alert_rule_title": rule.get("title")},
                                        message=(evaluation.get("error") or {}).get("message_masked") or "", path=path,
                                        step_fields={"anchor": view.manifest.get("anchor")},
                                        evidence=[{"side": "snapshot", "snapshot_id": view.id, "path": path, "pointer": "/error"}]))
    for name in ("alerting/states.json", "alerting/contact_points.json", "alerting/policies.json", "alerting/time_intervals.json", "alerting/templates.json"):
        error = (view.read(name, {}) or {}).get("capture_error")
        if error:
            findings.append(new_finding("alerting_capture_error", {"item": name}, message=error.get("message_masked") or "", path=name))
    findings += _contact_point_reference_findings(view, rules)
    return findings


def _contact_point_reference_findings(view: SnapshotView, rules: dict[str, dict[str, Any]]) -> list[Finding]:
    """
    Contact points that rules or notification policies reference but that do not exist.

    :param view:
    :param rules: normalized rules by uid
    :return:
    """

    contact_points = view.read("alerting/contact_points.json", {}) or {}
    if contact_points.get("capture_error") or "contact_points" not in contact_points:
        return []
    titles = {str(item.get("title")) for item in contact_points.get("contact_points") or []}
    references: list[tuple[str, str]] = []
    for uid, rule in sorted(rules.items()):
        receiver = (rule.get("notification_settings") or {}).get("receiver")
        if receiver:
            references.append((str(receiver), f"alert rule {uid}"))

    def walk(route: dict[str, Any], tree: str) -> None:
        if route.get("receiver"):
            references.append((str(route["receiver"]), f"notification policy tree {tree}"))
        for child in route.get("routes") or []:
            walk(child, tree)

    for tree_name, tree in sorted(((view.read("alerting/policies.json", {}) or {}).get("trees") or {}).items()):
        if isinstance(tree, dict):
            walk(tree, tree_name)
    return [new_finding("contact_point_reference_missing", {"contact_point": receiver, "item": referrer}, message=receiver, path="alerting/contact_points.json")
            for receiver, referrer in references if receiver not in titles]


def _plugin_findings(view: SnapshotView, target_version: str | None) -> list[Finding]:
    """
    Unused Angular / deprecated plugins, data sources of such plugins, unsigned plugins, plugins that do not support
    target_version.

    :param view:
    :param target_version:
    :return:
    """

    findings = []
    used_panel_types = {str((panel.get("model") or {}).get("type")) for uid in view.dashboards for panel in view.panels(uid).values()}
    for datasource in view.datasources.values():
        plugin = view.plugins.get(str(datasource.get("type"))) or {}
        if plugin.get("angular_detected") or plugin.get("deprecated"):
            findings.append(new_finding("plugin_angular_or_deprecated", view.location(datasource_uid=datasource.get("uid"), plugin_id=plugin.get("id")),
                                        message=str(plugin.get("id")), path="server/plugins.json"))
    for plugin_id, plugin in sorted(view.plugins.items()):
        if (plugin.get("angular_detected") or plugin.get("deprecated")) and plugin.get("type") == "panel" and plugin_id not in used_panel_types:
            findings.append(new_finding("plugin_angular_or_deprecated", {"plugin_id": plugin_id}, message=plugin_id, severity="minor", path="server/plugins.json"))
        if not plugin.get("core") and str(plugin.get("signature") or "").lower() in UNSIGNED_SIGNATURES:
            findings.append(new_finding("plugin_unsigned", {"plugin_id": plugin_id}, message=str(plugin.get("signature")), path="server/plugins.json"))
        requirement = plugin.get("grafana_dependency")
        if target_version and requirement and not plugin.get("core") and version_satisfies(target_version, str(requirement)) is False:
            findings.append(new_finding("plugin_incompatible", {"plugin_id": plugin_id}, before=requirement, after=target_version,
                                        message=f"{plugin_id} {requirement}", path="server/plugins.json"))
    return findings
