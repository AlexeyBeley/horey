"""
The Grafana finding categories (default severity, classification, title, hint, next steps) and the Grafana finding
settings (location keys, the grafana_url / grafana_urls names, title fields, order). The table drives the engines: a new
category or a changed severity needs no engine change. Conditions name the situations that change a category's severity
or classification (e.g. "used": a removed plugin that panels use is critical).

The finding model and catalog moved to horey.snapshot_contract.findings, grouping, ids, verdict and filters to the
snapshot engine (horey.infrastructure_api.snapshot_engine.findings); their names stay importable from here.

TEMP: imports the engine while the snapshot code moves (allowed by tests/test_snapshot_boundaries.py).
"""

import dataclasses
from typing import Any

from horey.infrastructure_api.snapshot_engine import findings as engine_findings
from horey.infrastructure_api.snapshot_engine.findings import count_findings, finalize_findings, group_findings, sort_key, verdict  # pylint: disable= unused-import
from horey.snapshot_contract.findings import COMPACT_TEXT_LENGTH, Finding, FindingCatalog, short_text  # pylint: disable= unused-import
from horey.snapshot_contract.model import CLASSIFICATIONS, SEVERITIES, FindingCategory, FindingSettings, downgrade  # pylint: disable= unused-import

# Location keys that identify a finding (titles are left out: they can change).
LOCATION_ID_KEYS = ("dashboard_uid", "panel_id", "ref_id", "variable", "datasource_uid", "alert_rule_uid", "plugin_id",
                    "contact_point", "folder_uid", "library_panel_uid", "item")
LOCATION_KEYS = ("dashboard_uid", "dashboard_title", "folder_title", "panel_id", "panel_title", "ref_id", "variable",
                 "datasource_uid", "datasource_name", "datasource_type", "alert_rule_uid", "alert_rule_title", "plugin_id",
                 "contact_point", "folder_uid", "library_panel_uid", "item")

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


# A finding category: defaults and what changes them (horey.snapshot_contract.model.FindingCategory).
Category = FindingCategory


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
CATEGORIES = {name: dataclasses.replace(category, data=True) if name in DATA_CATEGORIES else category for name, category in CATEGORIES.items()}


def display_fields(location: dict[str, Any]) -> dict[str, Any]:
    """
    The title fields of a Grafana location: dashboard, panel, data source and rule, each by its title, else its uid.

    :param location:
    :return:
    """

    return {"dashboard": location.get("dashboard_title") or location.get("dashboard_uid") or "?",
            "panel": location.get("panel_title") or f"panel {location.get('panel_id')}",
            "datasource": location.get("datasource_name") or location.get("datasource_uid") or "?",
            "rule": location.get("alert_rule_title") or location.get("alert_rule_uid") or "?"}


def location_sort_key(location: dict[str, Any]) -> tuple[Any, ...]:
    """
    Grafana findings after severity and classification: by dashboard, panel and refId.

    :param location:
    :return:
    """

    return (str(location.get("dashboard_uid") or ""), int(location["panel_id"]) if isinstance(location.get("panel_id"), int) else -1,
            str(location.get("ref_id") or ""))


GRAFANA_FINDING_SETTINGS = FindingSettings(location_keys=LOCATION_KEYS, location_id_keys=LOCATION_ID_KEYS, url_key="grafana_url",
                                           urls_key="grafana_urls", display_fields=display_fields, location_sort_key=location_sort_key)
CATALOG = FindingCatalog(CATEGORIES, GRAFANA_FINDING_SETTINGS)


def new_finding(category: str, location: dict[str, Any], conditions: tuple[str, ...] | set[str] = (), **fields: Any) -> Finding:
    """
    A finding of a Grafana category, see FindingCatalog.new_finding.

    :param category: a CATEGORIES key
    :param location:
    :param conditions: names of the category's conditions that hold
    :param fields: message, before, after, details, evidence, urls, path, severity / classification, step_fields
    :return:
    """

    return CATALOG.new_finding(category, location, conditions, **fields)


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

    return engine_findings.filter_findings(findings, min_severity, classifications, categories, {"dashboard_uid": dashboard_uid} if dashboard_uid else None,
                                           CATALOG.category_ids)
