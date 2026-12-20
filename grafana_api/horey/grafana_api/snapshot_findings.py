"""
The finding model shared by the snapshot comparison and the single-snapshot health check, and the table of finding
categories (default severity, classification, title, hint, next steps). The table drives the engines: a new category
or a changed severity needs no engine change. Conditions name the situations that change a category's severity or
classification (e.g. "used": a removed plugin that panels use is critical).
"""

import dataclasses
import json
from typing import Any

from horey.grafana_api.snapshot_fingerprint import json_sha256

SEVERITIES = ("critical", "major", "minor", "info")
CLASSIFICATIONS = ("regression", "unknown", "environment_change", "expected_upgrade_change", "pre_existing", "improvement",
                   "current_state")
# Location keys that identify a finding (titles are left out: they can change).
LOCATION_ID_KEYS = ("dashboard_uid", "panel_id", "ref_id", "variable", "datasource_uid", "alert_rule_uid", "plugin_id",
                    "contact_point", "folder_uid", "library_panel_uid", "item")
LOCATION_KEYS = ("dashboard_uid", "dashboard_title", "folder_title", "panel_id", "panel_title", "ref_id", "variable",
                 "datasource_uid", "datasource_name", "datasource_type", "alert_rule_uid", "alert_rule_title", "plugin_id",
                 "contact_point", "folder_uid", "library_panel_uid", "item")
COMPACT_TEXT_LENGTH = 500

# Next step templates; a step is offered only when all its fields are known.
PANEL_DATA_STEP = ("grafana_api_get_panel_data(dashboard_uid={dashboard_uid!r}, panel_id={panel_id}, time_from={time_from!r}, "
                   "time_to={time_to!r}, variables={variables}, max_data_points={max_data_points}, interval_ms={interval_ms})")
PANEL_STEP = "grafana_api_get_dashboard(uid={dashboard_uid!r}, panel_id={panel_id})"
DASHBOARD_STEP = "grafana_api_get_dashboard(uid={dashboard_uid!r})"
DATASOURCE_HEALTH_STEP = "grafana_api_check_datasource_health(uid={datasource_uid!r})"
QUERY_STEP = ("grafana_api_query_datasources(queries=<the queries in {after_evidence} of the after snapshot>, time_from={time_from!r}, "
              "time_to={time_to!r})")
VARIABLE_STEP = "grafana_api_get_variable_options(dashboard_uid={dashboard_uid!r}, name={variable!r})"
RULE_STEP = "grafana_api_get_alert_rule(uid={alert_rule_uid!r})"
EVALUATE_STEP = "grafana_api_evaluate_alert_rule(uid={alert_rule_uid!r}, now={anchor!r})"
POLICIES_STEP = "grafana_api_get_notification_policies()"
CONTACT_POINT_STEP = "grafana_api_get_contact_point(title={contact_point!r})"
SERVER_STEP = "grafana_api_get_server_info()"
DATASOURCES_STEP = "grafana_api_list_datasources()"
EVIDENCE_STEP = "grafana_api_snapshot_get(snapshot_id={after_snapshot_id!r}, path={after_path!r})"


@dataclasses.dataclass(frozen=True)
class Category:
    """
    A finding category: defaults and what changes them.
    """

    severity: str
    classification: str
    title: str
    hint: str = ""
    next_steps: tuple[str, ...] = ()
    # condition name -> (severity or None, classification or None), applied in this order.
    conditions: tuple[tuple[str, str | None, str | None], ...] = ()


PANEL_STEPS = (PANEL_DATA_STEP, DATASOURCE_HEALTH_STEP, QUERY_STEP)
DATA_STEPS = (PANEL_DATA_STEP, QUERY_STEP)
EDITED = ("edited", "minor", "environment_change")

CATEGORIES: dict[str, Category] = {
    # Server.
    "server_version_changed": Category("info", "expected_upgrade_change", "Grafana changed from {before} to {after}", next_steps=(SERVER_STEP,)),
    "server_edition_changed": Category("major", "unknown", "Grafana edition changed from {before} to {after}", "check licensing and features",
                                       conditions=(("intended", None, "expected_upgrade_change"),)),
    "server_database_unhealthy": Category("critical", "regression", "Grafana's database is not healthy: {after}", "Grafana logs, database connectivity",
                                          (SERVER_STEP,), (("already_unhealthy", None, "pre_existing"),)),
    "server_setting_changed": Category("minor", "expected_upgrade_change", "Grafana setting {item} changed from {before} to {after}"),
    "feature_toggle_changed": Category("minor", "expected_upgrade_change", "Feature toggles changed: {message}", "release notes for the toggle"),
    # Plugins.
    "plugin_added": Category("info", "expected_upgrade_change", "Plugin {plugin_id} was added"),
    "plugin_removed": Category("minor", "regression", "Plugin {plugin_id} is missing", "reinstall the plugin or migrate the panels",
                               conditions=(("used", "critical", None),)),
    "plugin_disabled": Category("minor", "regression", "Plugin {plugin_id} is disabled", "enable the plugin or check its signature",
                                conditions=(("used", "critical", None),)),
    "plugin_version_changed": Category("info", "expected_upgrade_change", "Plugin {plugin_id} changed from {before} to {after}", "plugin changelog",
                                       conditions=(("used_by_panels_with_findings", "minor", None),)),
    "plugin_signature_changed": Category("major", "unknown", "Plugin {plugin_id} signature changed from {before} to {after}",
                                         "an invalid signature disables the plugin"),
    "plugin_angular_or_deprecated": Category("major", "current_state", "Plugin {plugin_id} is Angular based or deprecated",
                                             "migrate the panels before upgrading: Grafana 12 no longer runs Angular plugins"),
    # Data sources.
    "datasource_missing": Category("critical", "regression", "Data source {datasource} is missing", "provisioning, permissions", (DATASOURCES_STEP,)),
    "datasource_added": Category("info", "environment_change", "Data source {datasource} was added"),
    "datasource_renamed": Category("minor", "environment_change", "Data source {datasource_uid} was renamed from {before} to {after}"),
    "datasource_settings_changed": Category("minor", "environment_change", "Data source {datasource} settings changed: {message}", "who changed it",
                                            (DATASOURCES_STEP,), (("version_unchanged", None, "unknown"),)),
    "datasource_health_degraded": Category("critical", "regression", "Data source {datasource} is unhealthy: {after}",
                                           "network, credentials, plugin version", (DATASOURCE_HEALTH_STEP,), (("already_failing", None, "pre_existing"),)),
    "datasource_health_restored": Category("info", "improvement", "Data source {datasource} is healthy again"),
    # Folders.
    "folder_missing": Category("major", "regression", "Folder {item} is missing", "provisioning, permissions"),
    "folder_renamed": Category("minor", "environment_change", "Folder {folder_uid} was renamed from {before} to {after}"),
    "folder_added": Category("info", "environment_change", "Folder {item} was added"),
    # Dashboards.
    "dashboard_missing": Category("critical", "regression", "Dashboard {dashboard} is missing", "provisioning, permissions, API variant", (DASHBOARD_STEP,)),
    "dashboard_added": Category("info", "environment_change", "Dashboard {dashboard} was added"),
    "dashboard_renamed": Category("minor", "environment_change", "Dashboard {dashboard_uid} was renamed from {before} to {after}"),
    "dashboard_edited_between_snapshots": Category("info", "environment_change", "Dashboard {dashboard} was edited between the snapshots (version {before} -> {after})",
                                                   "meta.updatedBy / updated"),
    "dashboard_changed_during_snapshot": Category("minor", "environment_change", "Dashboard {dashboard} was edited while a snapshot ran (version {before} -> {after})",
                                                  "take the snapshot again"),
    "dashboard_schema_migrated": Category("info", "expected_upgrade_change", "Dashboard {dashboard} schemaVersion changed from {before} to {after}",
                                          conditions=(("edited", None, "environment_change"),)),
    "dashboard_capture_error_new": Category("critical", "regression", "Dashboard {dashboard} can no longer be captured: {message}",
                                            "permissions, the dashboard API, a dashboard stored in a newer schema", (DASHBOARD_STEP,)),
    "dashboard_capture_error_persists": Category("major", "pre_existing", "Dashboard {dashboard} could not be captured before and after: {message}",
                                                 next_steps=(DASHBOARD_STEP,)),
    "dashboard_definition_changed": Category("major", "unknown", "Dashboard {dashboard} definition changed: {message}",
                                             "inspect the diff; the version did not change: a server-side migration?", (DASHBOARD_STEP,),
                                             (EDITED, ("migration", "minor", "expected_upgrade_change"))),
    # Panels.
    "panel_missing": Category("critical", "regression", "Panel '{panel}' ({dashboard}) is missing", next_steps=(DASHBOARD_STEP,),
                              conditions=(("edited", None, "environment_change"),)),
    "panel_added": Category("minor", "unknown", "Panel '{panel}' ({dashboard}) was added", conditions=(("edited", "info", "environment_change"),)),
    "panel_type_changed": Category("major", "expected_upgrade_change", "Panel '{panel}' ({dashboard}) type changed from {before} to {after}",
                                   "Grafana migrated the panel: check it visually", (PANEL_STEP,), (("edited", None, "environment_change"),)),
    "panel_plugin_missing": Category("critical", "regression", "Panel '{panel}' ({dashboard}) uses the missing panel plugin {plugin_id}",
                                     "install the plugin or migrate the panel", (PANEL_STEP,), (("already_missing", None, "pre_existing"),)),
    "panel_definition_changed": Category("major", "unknown", "Panel '{panel}' ({dashboard}) definition changed: {message}",
                                         "inspect the diff", (PANEL_STEP,), (EDITED, ("migration", "minor", "expected_upgrade_change"))),
    "library_panel_missing": Category("critical", "regression", "Library panel {item} is missing or fails to load"),
    "library_panel_changed": Category("major", "unknown", "Library panel {item} changed: {message}", conditions=(("edited", "minor", "environment_change"),)),
    "library_panel_added": Category("info", "environment_change", "Library panel {item} was added"),
    # Variables.
    "variable_definition_changed": Category("minor", "unknown", "Variable {variable} of {dashboard} definition changed: {message}",
                                            next_steps=(VARIABLE_STEP,), conditions=(("edited", None, "environment_change"),)),
    "variable_options_changed": Category("minor", "unknown", "Variable {variable} of {dashboard} options changed ({before} -> {after} options)",
                                         next_steps=(VARIABLE_STEP,), conditions=(("current_now_invalid", "major", None),)),
    "variable_now_invalid": Category("major", "regression", "Variable {variable} of {dashboard}: the saved value is no longer valid",
                                     "the options changed: data source content or permissions", (VARIABLE_STEP,)),
    "variable_invalid_persists": Category("minor", "pre_existing", "Variable {variable} of {dashboard}: the saved value is invalid", next_steps=(VARIABLE_STEP,)),
    "variable_valid_again": Category("info", "improvement", "Variable {variable} of {dashboard}: the saved value is valid again"),
    "variable_resolution_error_new": Category("critical", "regression", "Variable {variable} of {dashboard} can no longer be resolved: {message}",
                                              "data source permissions, plugin version", (VARIABLE_STEP,)),
    "variable_resolution_error_persists": Category("major", "pre_existing", "Variable {variable} of {dashboard} can not be resolved: {message}",
                                                   next_steps=(VARIABLE_STEP,)),
    "variable_resolution_error_changed": Category("minor", "unknown", "Variable {variable} of {dashboard} fails differently: {message}",
                                                  next_steps=(VARIABLE_STEP,)),
    "variable_resolution_error_resolved": Category("info", "improvement", "Variable {variable} of {dashboard} resolves again"),
    "variable_resolution_changed": Category("minor", "unknown", "Variable {variable} of {dashboard} resolves to {after} now, the baseline used {before}",
                                            "the panels used the baseline's value; the default value changed", (VARIABLE_STEP,)),
    # Panel data.
    "query_error_new": Category("critical", "regression", "Query error after the upgrade: refId {ref_id} of '{panel}' ({dashboard})",
                                "reproduce it with grafana_api_get_panel_data over the window; check the data source health and plugin version",
                                PANEL_STEPS, (("no_data_before", "major", None),)),
    "query_error_changed": Category("minor", "unknown", "Query error changed: refId {ref_id} of '{panel}' ({dashboard})", "compare the masked messages", DATA_STEPS),
    "query_error_persists": Category("major", "pre_existing", "Query error before and after: refId {ref_id} of '{panel}' ({dashboard})", next_steps=DATA_STEPS),
    "query_error_resolved": Category("info", "improvement", "Query error fixed: refId {ref_id} of '{panel}' ({dashboard})"),
    "capture_error_new": Category("critical", "regression", "Panel '{panel}' ({dashboard}) can no longer be captured: {message}", "see the error type", PANEL_STEPS),
    "capture_error_changed": Category("minor", "unknown", "Panel '{panel}' ({dashboard}) capture error changed: {message}", next_steps=PANEL_STEPS),
    "capture_error_persists": Category("major", "pre_existing", "Panel '{panel}' ({dashboard}) could not be captured before and after: {message}",
                                       next_steps=PANEL_STEPS),
    "capture_error_resolved": Category("info", "improvement", "Panel '{panel}' ({dashboard}) can be captured again"),
    "no_data_new": Category("critical", "regression", "No data after the upgrade: refId {ref_id} of '{panel}' ({dashboard})",
                            "the window, the pinned variables, the data source", PANEL_STEPS, (("other_ref_ids_have_data", "major", None),)),
    "no_data_persists": Category("minor", "pre_existing", "No data before and after: refId {ref_id} of '{panel}' ({dashboard})", next_steps=DATA_STEPS),
    "data_returned_again": Category("info", "improvement", "Data again: refId {ref_id} of '{panel}' ({dashboard})"),
    "series_set_changed": Category("major", "unknown", "Series changed: refId {ref_id} of '{panel}' ({dashboard})",
                                   "labels / frame names changed by a plugin?", DATA_STEPS),
    "frame_schema_changed": Category("major", "unknown", "Fields changed: refId {ref_id} of '{panel}' ({dashboard})",
                                     "overrides and transformations may break", DATA_STEPS, (("datasource_plugin_changed", None, "expected_upgrade_change"),)),
    "row_count_changed": Category("major", "unknown", "Row count changed ({before} -> {after}): refId {ref_id} of '{panel}' ({dashboard})",
                                  next_steps=DATA_STEPS, conditions=(("late_data", None, "environment_change"),)),
    "values_changed": Category("major", "unknown", "Values changed: refId {ref_id} of '{panel}' ({dashboard})", next_steps=DATA_STEPS,
                               conditions=(("late_data", None, "environment_change"),)),
    "tiny_numeric_differences": Category("info", "expected_upgrade_change", "Tiny numeric differences: refId {ref_id} of '{panel}' ({dashboard})"),
    "live_data_stopped": Category("major", "regression", "Live data stopped: refId {ref_id} of '{panel}' ({dashboard})",
                                  "is data flowing after the upgrade?", PANEL_STEPS),
    "query_duration_regressed": Category("minor", "unknown", "Query of '{panel}' ({dashboard}) is slower: {before} ms -> {after} ms",
                                         "at least 3x slower and at least 2 s", DATA_STEPS),
    # Alerting.
    "alert_rule_missing": Category("critical", "regression", "Alert rule {rule} is missing", next_steps=(RULE_STEP,)),
    "alert_rule_added": Category("info", "environment_change", "Alert rule {rule} was added"),
    "alert_rule_changed": Category("major", "unknown", "Alert rule {rule} changed: {message}", next_steps=(RULE_STEP,),
                                   conditions=(("edited", None, "environment_change"),)),
    "alert_rule_evaluation_changed": Category("major", "unknown", "Alert rule {rule} evaluates differently: {message}", next_steps=(EVALUATE_STEP,),
                                              conditions=(("now_error", "critical", "regression"),)),
    "alert_rule_evaluation_error_persists": Category("major", "pre_existing", "Alert rule {rule} evaluation fails before and after: {message}",
                                                     next_steps=(EVALUATE_STEP,)),
    "alert_rule_evaluation_recovered": Category("info", "improvement", "Alert rule {rule} evaluates again"),
    "contact_point_missing": Category("critical", "regression", "Contact point {contact_point} is missing", next_steps=(CONTACT_POINT_STEP,)),
    "contact_point_changed": Category("major", "unknown", "Contact point {contact_point} changed: {message}", next_steps=(CONTACT_POINT_STEP,)),
    "contact_point_added": Category("info", "environment_change", "Contact point {contact_point} was added"),
    "notification_policy_changed": Category("major", "unknown", "Notification policies changed: {message}", next_steps=(POLICIES_STEP,)),
    "time_interval_changed": Category("minor", "unknown", "Time interval {item} changed: {message}"),
    "template_changed": Category("minor", "unknown", "Notification template {item} changed: {message}"),
    # How the snapshots were taken.
    "tool_query_build_changed": Category("minor", "environment_change", "Queries of '{panel}' ({dashboard}) built differently: {message}",
                                         "the horey versions differ; the panel, its variables and data source did not change"),
    "retention_rollup": Category("info", "environment_change", "Data of refId {ref_id} of '{panel}' ({dashboard}) changed after a metrics rollup: {message}",
                                 "compare sooner after the baseline"),
    # Health check: problems that exist now.
    "datasource_unhealthy": Category("critical", "current_state", "Data source {datasource} is unhealthy: {message}",
                                     "network, credentials, plugin version", (DATASOURCE_HEALTH_STEP,)),
    "datasource_health_not_checked": Category("info", "current_state", "Data source {datasource} health could not be checked: {message}",
                                              "the identity may lack data source read permission"),
    "panel_capture_error": Category("major", "current_state", "Panel '{panel}' ({dashboard}) could not be captured: {message}", next_steps=(PANEL_STEP, PANEL_DATA_STEP)),
    "panel_query_error": Category("major", "current_state", "Query error on refId {ref_id} of '{panel}' ({dashboard}): {message}", next_steps=PANEL_STEPS),
    "panel_no_data": Category("minor", "current_state", "No data on any refId of '{panel}' ({dashboard})", next_steps=PANEL_STEPS),
    "variable_invalid": Category("minor", "current_state", "Variable {variable} of {dashboard}: the saved value {before} is not an option, Grafana uses {after}",
                                 next_steps=(VARIABLE_STEP,)),
    "variable_options_error": Category("major", "current_state", "Variable {variable} of {dashboard}: its options fail to load: {message}", next_steps=(VARIABLE_STEP,)),
    "variable_resolution_error": Category("major", "current_state", "Variable {variable} of {dashboard} can not be resolved: {message}", next_steps=(VARIABLE_STEP,)),
    "dashboard_missing_datasource": Category("major", "current_state", "Panel '{panel}' ({dashboard}) references the missing data source {datasource}",
                                             next_steps=(PANEL_STEP, DATASOURCES_STEP)),
    "dashboard_missing_plugin": Category("major", "current_state", "Panel '{panel}' ({dashboard}) uses the missing panel plugin {plugin_id}", next_steps=(PANEL_STEP,)),
    "dashboard_capture_error": Category("major", "current_state", "Dashboard {dashboard} could not be captured: {message}", next_steps=(DASHBOARD_STEP,)),
    "library_panel_load_error": Category("major", "current_state", "Library panel {item} fails to load: {message}"),
    "alert_rule_error_state": Category("major", "current_state", "Alert rule {rule} is in state Error: {message}", next_steps=(EVALUATE_STEP,)),
    "alert_rule_nodata_state": Category("minor", "current_state", "Alert rule {rule} is in state NoData", next_steps=(EVALUATE_STEP,)),
    "alert_rule_evaluation_error": Category("major", "current_state", "Alert rule {rule} evaluation fails: {message}", next_steps=(EVALUATE_STEP,)),
    "alerting_capture_error": Category("major", "current_state", "Alerting item {item} could not be captured: {message}"),
    "contact_point_reference_missing": Category("major", "current_state", "Contact point {contact_point} is referenced by {item} but does not exist",
                                                next_steps=(POLICIES_STEP,)),
    "panel_type_auto_migrated": Category("minor", "current_state", "Panel '{panel}' ({dashboard}) uses {plugin_id}, which Grafana migrates automatically",
                                         "check the panel after the upgrade", (PANEL_STEP,)),
    "plugin_unsigned": Category("minor", "current_state", "Plugin {plugin_id} is unsigned ({message})", "unsigned plugins may be refused after an upgrade"),
    "dashboard_old_schema": Category("minor", "current_state", "Dashboard {dashboard} has the old schemaVersion {before}", "Grafana migrates it when it loads"),
    "plugin_incompatible": Category("major", "current_state", "Plugin {plugin_id} requires Grafana {before}, not {after}", "update the plugin with the upgrade"),
    "snapshot_incomplete": Category("major", "current_state", "The snapshot is {message}: some items were not captured"),
}

DATA_CATEGORIES = frozenset({"query_error_new", "query_error_changed", "query_error_persists", "query_error_resolved", "capture_error_new",
                             "capture_error_changed", "capture_error_persists", "capture_error_resolved", "no_data_new", "no_data_persists",
                             "data_returned_again", "series_set_changed", "frame_schema_changed", "row_count_changed", "values_changed",
                             "tiny_numeric_differences", "live_data_stopped", "query_duration_regressed"})
PROBLEM_CLASSIFICATIONS = frozenset({"regression", "unknown"})


class _Display(dict):
    """
    Title fields: missing ones show as "?".
    """

    def __missing__(self, key: str) -> str:
        return "?"


def short_text(value: Any, length: int = COMPACT_TEXT_LENGTH) -> Any:
    """
    A value cut for the outputs: strings to length characters, other values to their JSON.

    :param value:
    :param length:
    :return:
    """

    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    return text if len(text) <= length else text[:length] + "...[truncated]"


def downgrade(severity: str) -> str:
    """
    One severity level lower: critical -> major -> minor -> info.

    :param severity:
    :return:
    """

    index = SEVERITIES.index(severity) if severity in SEVERITIES else len(SEVERITIES) - 1
    return SEVERITIES[min(index + 1, len(SEVERITIES) - 1)]


@dataclasses.dataclass
class Finding:  # pylint: disable= too-many-instance-attributes
    """
    One problem or difference. location: whichever of LOCATION_KEYS apply. message: the masked key text (grouping and
    ids). evidence: [{"side": "before"/"after", "snapshot_id", "path", "pointer"}]. occurrences: grouped findings only.
    """

    category: str
    severity: str
    classification: str
    title: str
    location: dict[str, Any]
    message: str = ""
    before: Any = None
    after: Any = None
    details: dict[str, Any] = dataclasses.field(default_factory=dict)
    evidence: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    grafana_urls: dict[str, str] = dataclasses.field(default_factory=dict)
    hint: str = ""
    next_steps: list[str] = dataclasses.field(default_factory=list)
    path: str = ""
    occurrences: dict[str, Any] | None = None
    id: str = ""

    @property
    def grafana_url(self) -> str | None:
        """
        The link to the item on the current (after) server, else the before one.

        :return:
        """

        return self.grafana_urls.get("after") or self.grafana_urls.get("before")

    def compute_id(self) -> str:
        """
        Stable hash of the category, the identifying location keys and the masked message: the same problem gets the
        same id in later comparisons. Grouped findings: the category and the message.

        :return:
        """

        if self.occurrences:
            key: list[Any] = [self.category, "group", self.message]
        else:
            key = [self.category, {name: self.location[name] for name in LOCATION_ID_KEYS if self.location.get(name) is not None}, self.message]
        self.id = "f-" + json_sha256(key)[:12]
        return self.id

    def to_full(self) -> dict[str, Any]:
        """
        Everything, for the files and get_finding.

        :return:
        """

        ret = {"id": self.id, "severity": self.severity, "classification": self.classification, "category": self.category,
               "title": self.title, "location": self.location, "message": self.message, "before": self.before, "after": self.after,
               "details": self.details, "evidence": self.evidence, "grafana_url": self.grafana_url, "grafana_urls": self.grafana_urls,
               "hint": self.hint, "next_steps": self.next_steps, "path": self.path}
        if self.occurrences:
            ret["occurrences"] = self.occurrences
        return ret

    def to_compact(self, max_locations: int = 10) -> dict[str, Any]:
        """
        The compact form of the MCP lists: values cut to COMPACT_TEXT_LENGTH, the first max_locations occurrences.

        :param max_locations:
        :return:
        """

        ret: dict[str, Any] = {"id": self.id, "severity": self.severity, "classification": self.classification, "category": self.category,
                               "title": short_text(self.title, 300), "location": self.location}
        for key in ("before", "after"):
            value = getattr(self, key)
            if value not in (None, "", [], {}):
                ret[key] = short_text(value)
        if self.grafana_url:
            ret["grafana_url"] = self.grafana_url
        if self.next_steps:
            ret["next_steps"] = [short_text(step, 600) for step in self.next_steps[:3]]
        if self.occurrences:
            locations = self.occurrences.get("locations") or []
            ret["occurrences"] = {"count": self.occurrences.get("count", len(locations)),
                                  "locations": [location.get("location", location) for location in locations[:max_locations]],
                                  "truncated": len(locations) > max_locations}
        return ret

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> "Finding":
        """
        A finding from to_full.

        :param values:
        :return:
        """

        fields = {field.name for field in dataclasses.fields(cls)}
        return cls(**{key: value for key, value in values.items() if key in fields})


def new_finding(category: str, location: dict[str, Any], conditions: tuple[str, ...] | set[str] = (), **fields: Any) -> Finding:
    """
    A finding of a category: severity and classification from the table, changed by the conditions that hold (in
    table order), the title filled from the location and fields, the next steps whose fields are known.

    :param category: a CATEGORIES key
    :param location:
    :param conditions: names of the category's conditions that hold
    :param fields: message, before, after, details, evidence, grafana_urls, path, severity / classification
        (explicit overrides), step_fields (more fields for the next step templates)
    :return:
    """

    spec = CATEGORIES[category]
    severity, classification = spec.severity, spec.classification
    for condition, condition_severity, condition_classification in spec.conditions:
        if condition in conditions:
            severity = condition_severity or severity
            classification = condition_classification or classification
    severity = fields.pop("severity", None) or severity
    classification = fields.pop("classification", None) or classification
    step_fields = fields.pop("step_fields", None) or {}
    location = {key: value for key, value in location.items() if key in LOCATION_KEYS and value not in (None, "")}
    display = _Display({**step_fields, **location, "message": short_text(fields.get("message") or "", 200),
                        "before": short_text(fields.get("before"), 120), "after": short_text(fields.get("after"), 120),
                        "dashboard": location.get("dashboard_title") or location.get("dashboard_uid") or "?",
                        "panel": location.get("panel_title") or f"panel {location.get('panel_id')}",
                        "datasource": location.get("datasource_name") or location.get("datasource_uid") or "?",
                        "rule": location.get("alert_rule_title") or location.get("alert_rule_uid") or "?"})
    next_steps = []
    for template in spec.next_steps:
        try:
            next_steps.append(template.format_map(_StrictDisplay(display)))
        except KeyError:
            continue
    return Finding(category=category, severity=severity, classification=classification, title=spec.title.format_map(display),
                   location=location, hint=spec.hint, next_steps=next_steps, **fields)


class _StrictDisplay(dict):
    """
    Next step fields: a missing or empty field drops the step (KeyError).
    """

    def __missing__(self, key: str) -> Any:
        raise KeyError(key)

    def __getitem__(self, key: str) -> Any:
        value = dict.__getitem__(self, key) if key in self else self.__missing__(key)
        if value in (None, "", "?"):
            raise KeyError(key)
        return value


def sort_key(finding: Finding) -> tuple[Any, ...]:
    """
    Severity, then classification (regression, unknown, environment_change, expected_upgrade_change, pre_existing,
    improvement), then dashboard and panel.

    :param finding:
    :return:
    """

    location = finding.location
    return (SEVERITIES.index(finding.severity) if finding.severity in SEVERITIES else 9,
            CLASSIFICATIONS.index(finding.classification) if finding.classification in CLASSIFICATIONS else 9,
            str(location.get("dashboard_uid") or ""), int(location["panel_id"]) if isinstance(location.get("panel_id"), int) else -1,
            str(location.get("ref_id") or ""), finding.category, finding.id)


def group_findings(findings: list[Finding]) -> list[Finding]:
    """
    Identical findings (same category, masked message and classification) at several locations collapse into one,
    with every location in occurrences and the highest severity of its members.

    :param findings:
    :return:
    """

    groups: dict[tuple[str, str, str], list[Finding]] = {}
    for finding in findings:
        groups.setdefault((finding.category, finding.classification, finding.message), []).append(finding)
    ret = []
    for members in groups.values():
        if len(members) == 1:
            ret.append(members[0])
            continue
        members.sort(key=sort_key)
        first = members[0]
        common = {key: value for key, value in first.location.items() if all(member.location.get(key) == value for member in members)}
        severity = min((member.severity for member in members), key=SEVERITIES.index)
        grouped = dataclasses.replace(first, severity=severity, location=common, title=f"{first.title} (and {len(members) - 1} more)",
                                      occurrences={"count": len(members), "locations": [
                                          {"location": member.location, "before": member.before, "after": member.after,
                                           "details": member.details, "evidence": member.evidence, "grafana_url": member.grafana_url,
                                           "severity": member.severity} for member in members]})
        ret.append(grouped)
    return ret


def finalize_findings(findings: list[Finding]) -> list[Finding]:
    """
    Group, compute the ids, sort.

    :param findings:
    :return:
    """

    grouped = group_findings(findings)
    for finding in grouped:
        finding.compute_id()
    return sorted(grouped, key=sort_key)


def count_findings(findings: list[Finding]) -> dict[str, Any]:
    """
    Counts by severity, by classification and by both.

    :param findings:
    :return:
    """

    by_severity = {severity: 0 for severity in SEVERITIES}
    by_classification: dict[str, int] = {}
    matrix: dict[str, dict[str, int]] = {}
    for finding in findings:
        by_severity[finding.severity] = by_severity.get(finding.severity, 0) + 1
        by_classification[finding.classification] = by_classification.get(finding.classification, 0) + 1
        row = matrix.setdefault(finding.classification, {})
        row[finding.severity] = row.get(finding.severity, 0) + 1
    return {"total": len(findings), "by_severity": by_severity, "by_classification": by_classification, "by_classification_and_severity": matrix}


def verdict(findings: list[Finding], partial: bool) -> str:
    """
    FAIL: any critical regression or critical unknown. WARN: any major regression or major unknown, or a partial
    comparison. PASS otherwise.

    :param findings:
    :param partial:
    :return:
    """

    problems = [finding for finding in findings if finding.classification in PROBLEM_CLASSIFICATIONS]
    if any(finding.severity == "critical" for finding in problems):
        return "FAIL"
    if partial or any(finding.severity == "major" for finding in problems):
        return "WARN"
    return "PASS"


def filter_findings(findings: list[Finding], min_severity: str = "info", classifications: list[str] | None = None,
                    categories: list[str] | None = None, dashboard_uid: str = "") -> list[Finding]:
    """
    The findings at or above min_severity, of the classifications and categories (None - all), of a dashboard.

    :param findings:
    :param min_severity:
    :param classifications:
    :param categories:
    :param dashboard_uid:
    :return:
    """

    if min_severity not in SEVERITIES:
        raise ValueError(f"min_severity must be one of {SEVERITIES}, got {min_severity!r}")
    for name, values, allowed in (("classifications", classifications, CLASSIFICATIONS), ("categories", categories, tuple(CATEGORIES))):
        unknown = [value for value in values or [] if value not in allowed]
        if unknown:
            raise ValueError(f"Unknown {name} {unknown}: expected some of {list(allowed)}")
    limit = SEVERITIES.index(min_severity)
    ret = []
    for finding in findings:
        if SEVERITIES.index(finding.severity) > limit:
            continue
        if classifications is not None and finding.classification not in classifications:
            continue
        if categories is not None and finding.category not in categories:
            continue
        if dashboard_uid and finding.location.get("dashboard_uid") != dashboard_uid and not any(
                (occurrence.get("location") or {}).get("dashboard_uid") == dashboard_uid
                for occurrence in (finding.occurrences or {}).get("locations") or []):
            continue
        ret.append(finding)
    return ret
