"""
The finding categories of the OpenSearch AWS provider (sections domain and cloudwatch): comparisons (engine version,
configuration, access policy, metrics) and health checks (changes in progress, upgrade eligibility, dry runs, service
software, domain health, metrics). Location keys: section ("domain" / "cloudwatch"), item (the domain name or the
metric name) and key (a dotted configuration key, or the metric's window and statistic) - the same keys as the REST
provider's, so the composite's findings share one settings.
"""

from typing import Any

from horey.snapshot_contract.findings import FindingCatalog
from horey.snapshot_contract.model import FindingCategory, FindingSettings, ReportProfile

SECTION_DOMAIN = "domain"
SECTION_CLOUDWATCH = "cloudwatch"
SECTION_ORDER = {SECTION_DOMAIN: 1, SECTION_CLOUDWATCH: 11}


def window_path(minutes: int) -> str:
    """
    The file of a metrics window: the AWS/ES metrics of the minutes ending at the anchor.
    """

    return f"{SECTION_CLOUDWATCH}/window_{minutes}m.json"


UPDATE_DURATIONS_STEP = "infrastructure_api_opensearch_get_update_durations(domain_name={domain!r}, region={region!r})"
UPGRADE_HISTORY_STEP = "infrastructure_api_opensearch_get_upgrade_history(domain_name={domain!r}, region={region!r})"
CONFIG_STEP = "infrastructure_api_opensearch_describe_domain_config(domain_name={domain!r}, region={region!r})"
POLICY_STEP = "infrastructure_api_opensearch_describe_domain_config(domain_name={domain!r}, summary=False, region={region!r})"
DOMAIN_STEP = "infrastructure_api_opensearch_describe_domain(domain_name={domain!r}, region={region!r})"
CHANGE_STEP = "infrastructure_api_opensearch_get_change_progress(domain_name={domain!r}, region={region!r})"
HEALTH_STEP = "infrastructure_api_opensearch_describe_domain_health(domain_name={domain!r}, region={region!r})"
VERSIONS_STEP = "infrastructure_api_opensearch_get_compatible_versions(domain_name={domain!r}, region={region!r})"
DRY_RUN_STEP = "infrastructure_api_opensearch_get_dry_run_progress(domain_name={domain!r}, region={region!r})"
SCHEDULED_STEP = "infrastructure_api_opensearch_list_scheduled_actions(domain_name={domain!r}, region={region!r})"
METRICS_STEP = ("infrastructure_api_opensearch_get_domain_metrics(domain_name={domain!r}, metrics=[{metric_spec!r}], "
                "window={window!r}, end_time={end_time!r}, period={period}, include_datapoints=True, region={region!r})")
EVIDENCE_STEP = "snapshot_api_get(snapshot_id={snapshot_id!r}, path={path!r})"

CATEGORIES: dict[str, FindingCategory] = {
    # comparisons
    "domain_engine_version_changed": FindingCategory(
        "info", "expected_upgrade_change", "Domain {item}: engine version {before} -> {after}",
        hint="An engine upgrade changes the version: expected when the upgrade targeted it.",
        next_steps=(UPGRADE_HISTORY_STEP, UPDATE_DURATIONS_STEP),
        conditions=(("unexpected_kind", "major", "unknown"), ("not_target", "major", "unknown"))),
    "domain_config_changed": FindingCategory(
        "major", "unknown", "Domain {item}: {key} changed: {before} -> {after}",
        hint="A domain setting differs between the snapshots: check who changed it and whether the upgrade explains it.",
        next_steps=(CONFIG_STEP, UPDATE_DURATIONS_STEP),
        conditions=(("expected", "info", "expected_upgrade_change"),)),
    "access_policy_changed": FindingCategory(
        "critical", "unknown", "Domain {item}: access policy changed ({message})",
        hint="The access policy decides who reaches the domain: a removed address or principal locks clients out.",
        next_steps=(POLICY_STEP, UPDATE_DURATIONS_STEP)),
    "metrics_regression": FindingCategory(
        "major", "unknown", "CloudWatch {item} ({key}) worse: {before} -> {after}",
        hint="The metric is worse over the same window length: check the load, the nodes and the cluster state.",
        next_steps=(METRICS_STEP,),
        conditions=(("status", None, "regression"), ("cold_cache", "minor", "environment_change"))),
    # health of one snapshot
    "domain_change_in_progress": FindingCategory(
        "major", "current_state", "Domain {item}: a change is in progress ({message})",
        hint="A configuration change or upgrade is being applied: snapshots and upgrades should wait until it ends.",
        next_steps=(CHANGE_STEP, DOMAIN_STEP)),
    "domain_health_not_green": FindingCategory(
        "critical", "current_state", "Domain {item}: cluster health {after}",
        hint="AWS reports the cluster not green: unassigned shards or missing nodes.",
        next_steps=(HEALTH_STEP,), conditions=(("yellow", "major", None),)),
    "domain_upgrade_not_eligible": FindingCategory(
        "critical", "current_state", "Domain {item}: {after} is not a compatible upgrade target of {before}",
        hint="Amazon OpenSearch Service upgrades only along its compatible versions.",
        next_steps=(VERSIONS_STEP,)),
    "domain_upgrade_failed": FindingCategory(
        "major", "current_state", "Domain {item}: {key} {after} ({message})",
        hint="The last upgrade or upgrade eligibility check of the domain did not succeed.",
        next_steps=(UPGRADE_HISTORY_STEP,)),
    "domain_dry_run_validation_failed": FindingCategory(
        "major", "current_state", "Domain {item}: the latest dry run has validation failures ({message})",
        hint="The planned change would be rejected: fix the validation failures before applying it.",
        next_steps=(DRY_RUN_STEP,)),
    "domain_change_needs_blue_green": FindingCategory(
        "info", "current_state", "Domain {item}: the latest dry run needs a blue/green deployment",
        hint="A blue/green deployment copies the shards to new nodes: hours on a large domain, cold caches after it.",
        next_steps=(DRY_RUN_STEP,)),
    "domain_service_software_update": FindingCategory(
        "info", "current_state", "Domain {item}: service software update {after} {message}",
        hint="A pending service software update may be applied automatically, also during the upgrade window.",
        next_steps=(SCHEDULED_STEP,), conditions=(("required", "major", None),)),
    "metrics_problem": FindingCategory(
        "major", "current_state", "CloudWatch {item} ({key}): {after} {message}",
        hint="The metric shows a problem during the snapshot's window.",
        next_steps=(METRICS_STEP,)),
}

UPGRADE_RISK_CATEGORIES = ("domain_upgrade_not_eligible", "domain_upgrade_failed", "domain_dry_run_validation_failed",
                           "domain_change_needs_blue_green", "domain_service_software_update")


def location_sort_key(location: dict[str, Any]) -> tuple[Any, ...]:
    """
    Findings in section order, then by item and key.
    """

    return SECTION_ORDER.get(location.get("section") or "", 99), str(location.get("item") or ""), str(location.get("key") or "")


FINDING_SETTINGS = FindingSettings(location_keys=("section", "item", "key"), location_id_keys=("section", "item", "key"),
                                   location_sort_key=location_sort_key)
CATALOG = FindingCatalog(CATEGORIES, FINDING_SETTINGS)
REPORT_PROFILE = ReportProfile(title="OpenSearch Service domain", upgrade_risk_categories=UPGRADE_RISK_CATEGORIES,
                               always_headline_categories=("domain_engine_version_changed",), occurrence_keys=("item", "key"))
