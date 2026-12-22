"""
The finding categories of the OpenSearch REST snapshot provider: comparisons (cluster, indices, ISM, alerting,
notifications, security, Dashboards, data, live check, preflight) and health checks of one snapshot. Location keys:
section, item (the index, monitor, setting, role... the finding is about), key (a field, a setting, a day, a value) and
name (a display name, e.g. a monitor's), the same keys as the AWS provider's, so the composite's findings share one
settings. Next steps name the opensearch_api tool calls that show the evidence live.
"""

from typing import Any

from horey.snapshot_contract.findings import FindingCatalog
from horey.snapshot_contract.model import FindingCategory, FindingSettings, ReportProfile

SECTION_ORDER = {"cluster": 2, "indices": 3, "ism": 4, "alerting": 5, "security": 6, "dashboards": 7, "data": 8, "live": 9, "backups": 10,
                 "preflight": 12}

CLUSTER_HEALTH_STEP = "opensearch_api_get_cluster_health()"
SHARDS_STEP = "opensearch_api_list_shards(index={item!r}, state='UNASSIGNED')"
ALLOCATION_STEP = "opensearch_api_explain_allocation()"
NODES_STEP = "opensearch_api_list_nodes()"
NODES_STATS_STEP = "opensearch_api_get_nodes_stats(metrics=['jvm', 'fs', 'thread_pool'])"
PLUGINS_STEP = "opensearch_api_list_plugins()"
SETTINGS_STEP = "opensearch_api_get_cluster_settings(include_defaults=True, setting_contains={item!r})"
INDICES_STEP = "opensearch_api_list_indices(pattern={item!r})"
INDEX_SETTINGS_STEP = "opensearch_api_get_index_settings(index={item!r})"
MAPPING_STEP = "opensearch_api_get_index_mapping(index={item!r}, raw=True)"
TEMPLATES_STEP = "opensearch_api_get_index_templates(name_contains={item!r})"
ALIASES_STEP = "opensearch_api_list_aliases(index={item!r})"
ISM_POLICY_STEP = "opensearch_api_get_index_management_policy(policy_id={item!r})"
ISM_EXPLAIN_STEP = "opensearch_api_explain_index_management(index={item!r})"
MONITOR_STEP = "opensearch_api_get_monitor(monitor_id={item!r})"
DRY_RUN_STEP = "opensearch_api_execute_monitor_dry_run(monitor_id={item!r}, period_end={period_end})"
COUNT_STEP = "opensearch_api_count(index={item!r}, query=None, time_from={time_from!r}, time_to={time_to!r}, time_field={time_field!r})"
CHANNELS_STEP = "opensearch_api_get_notification_channels()"
ROLES_STEP = "opensearch_api_list_security_roles()"
USERS_STEP = "opensearch_api_list_security_users()"
MAPPINGS_STEP = "opensearch_api_list_security_role_mappings()"
SAVED_OBJECTS_STEP = "opensearch_api_list_saved_objects(object_type={object_type!r}, tenant={tenant!r})"
SNAPSHOTS_STEP = "opensearch_api_list_snapshots(repository={repository!r})"
TASKS_STEP = "opensearch_api_list_tasks()"
EVIDENCE_STEP = "snapshot_api_get(snapshot_id={snapshot_id!r}, path={path!r})"

UPGRADE = ("upgrade", "info", "expected_upgrade_change")
ODDITY = ("known_oddity", None, "pre_existing")


def category(severity: str, classification: str, title: str, hint: str, *next_steps: str, **extra: Any) -> FindingCategory:
    """
    A FindingCategory, positional; extra: conditions, data.
    """

    return FindingCategory(severity, classification, title, hint=hint, next_steps=next_steps, **extra)


CATEGORIES: dict[str, FindingCategory] = {
    # cluster
    "cluster_status_worse": category("critical", "regression", "Cluster status {before} -> {after}", "Shards are unassigned or nodes are missing.",
                                     CLUSTER_HEALTH_STEP, ALLOCATION_STEP),
    "node_count_changed": category("major", "unknown", "Node count {before} -> {after}", "Nodes joined or left the cluster.", NODES_STEP),
    "plugin_removed": category("major", "regression", "Plugin {item} removed", "Features of the plugin (APIs, index types) are gone.", PLUGINS_STEP),
    "plugin_added": category("minor", "unknown", "Plugin {item} added", "A new plugin is installed.", PLUGINS_STEP, conditions=(UPGRADE,)),
    "plugin_version_changed": category("info", "expected_upgrade_change", "Plugin {item} {before} -> {after}",
                                       "Bundled plugins follow the engine version.", PLUGINS_STEP, conditions=(("no_upgrade", "major", "unknown"),)),
    "cluster_setting_changed": category("major", "unknown", "Cluster setting {item}: {before} -> {after}", "A cluster setting differs.",
                                        SETTINGS_STEP, conditions=(UPGRADE,)),
    "cluster_setting_removed": category("major", "unknown", "Cluster setting {item} removed (was {before})", "A cluster setting is gone.",
                                        SETTINGS_STEP, conditions=(UPGRADE,)),
    # indices
    "index_missing": category("critical", "regression", "Index {item} missing", "The index existed before.", INDICES_STEP,
                              conditions=(("retention", "info", "environment_change"),)),
    "index_added": category("info", "environment_change", "Index {item} added", "A new index (e.g. the next period's).", INDICES_STEP),
    "index_closed": category("major", "regression", "Index {item} {before} -> {after}", "A closed index is not searchable.", INDICES_STEP),
    "index_health_worse": category("critical", "regression", "Index {item} health {before} -> {after}", "Shards of the index are unassigned.",
                                   SHARDS_STEP, ALLOCATION_STEP, conditions=(ODDITY,)),
    "shards_unassigned": category("critical", "regression", "{after} unassigned shards (were {before})", "Unassigned shards lose redundancy or data.",
                                  ALLOCATION_STEP, CLUSTER_HEALTH_STEP),
    "doc_count_decreased": category("critical", "regression", "Index {item}: {before} -> {after} documents", "Documents of a closed period are gone.",
                                    INDICES_STEP, data=True),
    "mapping_changed": category("major", "unknown", "Index {item}: mapping changed ({message})", "The index mapping differs (dynamic, analyzers, fields).",
                                MAPPING_STEP),
    "field_type_changed": category("critical", "regression", "Index {item}: field {key} {before} -> {after}", "Queries and aggregations on the field change.",
                                   MAPPING_STEP),
    "settings_changed": category("major", "unknown", "Index {item}: setting {key} {before} -> {after}", "An index setting differs.", INDEX_SETTINGS_STEP,
                                 conditions=(UPGRADE,)),
    "template_changed": category("major", "unknown", "Template {item} changed ({message})", "New indices get another configuration.", TEMPLATES_STEP),
    "template_missing": category("critical", "regression", "Template {item} missing", "New indices no longer get its configuration.", TEMPLATES_STEP),
    "alias_missing": category("critical", "regression", "Alias {key} of index {item} missing", "Clients using the alias fail.", ALIASES_STEP),
    # ISM
    "ism_policy_changed": category("major", "unknown", "ISM policy {item} changed ({message})", "Index lifecycles differ.", ISM_POLICY_STEP,
                                   conditions=(("edited", "minor", "environment_change"),)),
    "ism_policy_missing": category("critical", "regression", "ISM policy {item} missing", "Indices are no longer rolled over or deleted.", ISM_POLICY_STEP),
    "ism_index_failed": category("major", "regression", "ISM failing on index {item}: {message}", "The policy's action failed on the index.",
                                 ISM_EXPLAIN_STEP),
    # alerting and notifications
    "monitor_missing": category("critical", "regression", "Monitor {name} ({item}) missing", "Its alerts are no longer raised.", MONITOR_STEP),
    "monitor_disabled": category("critical", "regression", "Monitor {name} ({item}) disabled", "Its alerts are no longer raised.", MONITOR_STEP),
    "monitor_changed": category("major", "unknown", "Monitor {name} ({item}) changed ({message})", "The monitor's definition differs.", MONITOR_STEP,
                                conditions=(("edited", "minor", "environment_change"),)),
    "monitor_dry_run_error": category("critical", "regression", "Monitor {name} ({item}) fails: {message}", "The monitor errors instead of alerting.",
                                      DRY_RUN_STEP, MONITOR_STEP),
    "monitor_trigger_changed": category("major", "unknown", "Monitor {name} ({item}): trigger {key} {before} -> {after}",
                                        "The same anchored window triggers differently.", DRY_RUN_STEP),
    "monitor_replay_count_changed": category("major", "unknown", "Monitor {name} ({item}): {before} -> {after} hits in the anchored window",
                                             "The monitor's query finds other documents in the same window.", DRY_RUN_STEP,
                                             conditions=(("late_data", "minor", "environment_change"),), data=True),
    "notification_channel_missing": category("critical", "regression", "Notification channel {name} ({item}) missing", "Alerts would not be delivered.",
                                             CHANNELS_STEP),
    "notification_channel_changed": category("critical", "unknown", "Notification channel {name} ({item}) changed ({message})",
                                             "Alerts may not be delivered.", CHANNELS_STEP),
    # security
    "security_role_missing": category("critical", "regression", "Security role {item} missing", "Its users lose their permissions.", ROLES_STEP),
    "security_role_changed": category("critical", "unknown", "Security role {item} changed ({message})", "Permissions differ.", ROLES_STEP),
    "security_user_missing": category("critical", "regression", "Internal user {item} missing", "The user can not sign in.", USERS_STEP),
    "security_user_changed": category("critical", "unknown", "Internal user {item} changed ({message})", "Roles or attributes differ.", USERS_STEP),
    "security_mapping_missing": category("critical", "regression", "Role mapping {item} missing", "Users lose the role.", MAPPINGS_STEP),
    "security_mapping_changed": category("critical", "unknown", "Role mapping {item} changed ({message})", "Users or backend roles differ.", MAPPINGS_STEP),
    # Dashboards
    "saved_object_missing": category("major", "regression", "Dashboards {key} {name} ({item}) missing", "The saved object is gone.", SAVED_OBJECTS_STEP),
    "saved_object_changed": category("minor", "unknown", "Dashboards {key} {name} ({item}) changed ({message})", "The saved object differs.",
                                     SAVED_OBJECTS_STEP, conditions=(("migrated", "info", "expected_upgrade_change"),)),
    # data and live
    "daily_histogram_mismatch": category("critical", "regression", "Index {item}, {key}: {before} -> {after} documents",
                                         "Documents of a day differ in the same anchored window.", COUNT_STEP,
                                         conditions=(("late_data", "minor", "environment_change"),), data=True),
    "fingerprint_changed": category("major", "unknown", "Index {item}, {key}: {message}", "The values of a field differ in the same anchored window.",
                                    COUNT_STEP, conditions=(("late_data", "minor", "environment_change"),), data=True),
    "live_ingestion_stopped": category("critical", "regression", "Index {item}: no documents in the last minutes (were {before})",
                                       "Ingestion stopped.", COUNT_STEP, data=True),
    "query_latency_regression": category("major", "unknown", "Index {item}: query took {before} -> {after} ms", "Searches are slower.", NODES_STATS_STEP,
                                         conditions=(("cold_cache", "minor", "environment_change"),)),
    # preflight
    "api_removed_by_upgrade": category("info", "expected_upgrade_change", "API {item} not available any more ({message})",
                                       "A route that answered before is gone after the upgrade.", EVIDENCE_STEP),
    "preflight_regression_candidate": category("major", "regression", "Preflight check {item} passed before and fails now: {message}",
                                               "An access the capture needs was lost.", EVIDENCE_STEP),
    # health of one snapshot
    "cluster_not_green": category("critical", "current_state", "Cluster status {after}", "Shards are unassigned or nodes are missing.", CLUSTER_HEALTH_STEP,
                                  ALLOCATION_STEP, conditions=(("yellow", "major", None),)),
    "index_not_green": category("major", "current_state", "Index {item} health {after}", "Shards of the index are unassigned.", SHARDS_STEP,
                                conditions=(ODDITY,)),
    "disk_watermark": category("major", "current_state", "Node {item}: disk {after} used (watermark {before})", "Above the low watermark no shard is "
                               "allocated to the node; an upgrade's blue/green copy needs room.", NODES_STATS_STEP),
    "shards_per_node_high": category("minor", "current_state", "{after} shards per node (limit {before})", "Many small shards slow the cluster down.",
                                     NODES_STEP),
    "jvm_pressure_high": category("major", "current_state", "Node {item}: heap {after}% used", "High heap pressure precedes circuit breaker trips.",
                                  NODES_STATS_STEP),
    "ism_index_failing": category("major", "current_state", "ISM failing on index {item}: {message}", "The policy's action fails on the index now.",
                                  ISM_EXPLAIN_STEP, conditions=(ODDITY,)),
    "monitor_in_error": category("major", "current_state", "Monitor {name} ({item}) errors now: {message}", "The monitor does not alert today.",
                                 DRY_RUN_STEP, conditions=(ODDITY,)),
    "backup_stale": category("major", "current_state", "No successful snapshot in repository {item} since {before}", "A failed upgrade would have no "
                             "recent restore point.", SNAPSHOTS_STEP),
    "heavy_task_running": category("minor", "current_state", "Task {item} running for {after} s ({message})", "Long tasks compete with the upgrade.",
                                   TASKS_STEP),
    "index_too_old_for_target": category("critical", "current_state", "Index {item} was created by {before}: {after} can not read it",
                                         "Reindex the index before the upgrade.", INDEX_SETTINGS_STEP, conditions=(ODDITY,)),
    "deprecated_setting": category("major", "current_state", "Setting {item} is removed by {after}", "Remove or replace the setting before the upgrade.",
                                   SETTINGS_STEP),
}

UPGRADE_RISK_CATEGORIES = ("index_too_old_for_target", "deprecated_setting", "disk_watermark", "backup_stale")


def display_fields(location: dict[str, Any]) -> dict[str, Any]:
    """
    A missing name shows the item.
    """

    return {"name": location.get("name") or location.get("item") or "?"}


def location_sort_key(location: dict[str, Any]) -> tuple[Any, ...]:
    """
    Findings in section order, then by item and key.
    """

    return SECTION_ORDER.get(location.get("section") or "", 99), str(location.get("item") or ""), str(location.get("key") or "")


FINDING_SETTINGS = FindingSettings(location_keys=("section", "item", "key", "name"), location_id_keys=("section", "item", "key"),
                                   display_fields=display_fields, location_sort_key=location_sort_key)
CATALOG = FindingCatalog(CATEGORIES, FINDING_SETTINGS)
REPORT_PROFILE = ReportProfile(title="OpenSearch", upgrade_risk_categories=UPGRADE_RISK_CATEGORIES, occurrence_keys=("item", "key"))
