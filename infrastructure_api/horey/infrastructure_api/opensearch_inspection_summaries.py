"""
Pure helpers of OpenSearchInspectionAPI, no AWS call: access policy summaries (statement count, principals, IP
allow-list, hashes) and the CloudWatch AWS/ES metrics of a domain (presets, fixed windows, summary rows).
"""

import datetime
import json
import re
from collections.abc import Iterable
from typing import Any

from horey.infrastructure_api.monitoring_inspection_api import MonitoringInspectionAPI
from horey.snapshot_contract.hashing import json_sha256, sha256_text

# CloudWatch metrics of a domain: namespace AWS/ES, dimensions DomainName and ClientId (the account id). Presets of
# (metric name, statistic) from the metrics AWS documents for OpenSearch Service domains.
METRIC_NAMESPACE = "AWS/ES"
METRIC_PRESETS: dict[str, tuple[tuple[str, str], ...]] = {
    "health": (("ClusterStatus.green", "Minimum"), ("ClusterStatus.yellow", "Maximum"), ("ClusterStatus.red", "Maximum"),
               ("Nodes", "Minimum"), ("Shards.unassigned", "Maximum"), ("ClusterIndexWritesBlocked", "Maximum"),
               ("AutomatedSnapshotFailure", "Maximum")),
    "resources": (("CPUUtilization", "Maximum"), ("JVMMemoryPressure", "Maximum"), ("OldGenJVMMemoryPressure", "Maximum"),
                  ("SysMemoryUtilization", "Maximum"), ("FreeStorageSpace", "Minimum")),
    "traffic": (("SearchRate", "Average"), ("IndexingRate", "Average"), ("SearchLatency", "Average"),
                ("IndexingLatency", "Average"), ("ThreadpoolSearchRejected", "Sum"), ("ThreadpoolWriteRejected", "Sum"),
                ("4xx", "Sum"), ("5xx", "Sum")),
    "alerting": (("AlertingDegraded", "Maximum"), ("AlertingNodesNotOnSchedule", "Maximum"),
                 ("AlertingScheduledJobEnabled", "Minimum"), ("AlertingIndexStatus.red", "Maximum")),
}
METRIC_STATISTICS = ("Average", "Sum", "Minimum", "Maximum", "SampleCount")
PERCENTILE_REGEX = re.compile(r"[pP]\d{1,2}(\.\d{1,2})?")
MAX_METRICS = 100
# Statements' IP conditions of an access policy (aws:SourceIp under these operators) form its IP allow-list.
ALLOW_IP_CONDITION_OPERATORS = ("IpAddress", "IpAddressIfExists")


def canonical(value: str, choices: tuple[str, ...], name: str) -> str:
    """
    The choice equal to value, ignoring case.

    :raises ValueError: none is
    """

    for choice in choices:
        if value.strip().lower() == choice.lower():
            return choice
    raise ValueError(f"{name} must be one of {', '.join(choices)}: {value!r}")


# ---- access policies ----

def as_list(value: Any) -> list[Any]:
    """
    A policy element that is a value or a list of values, as a list.
    """

    return value if isinstance(value, list) else [value]


def statement_principals(statement: dict[str, Any]) -> set[str]:
    """
    The principals of a policy statement: "*", or "<type>:<value>" (e.g. "AWS:arn:aws:iam::...").
    """

    principal = statement.get("Principal")
    pairs = principal.items() if isinstance(principal, dict) else [("", principal)]
    return {f"{name}:{value}" if name else str(value) for name, values in pairs for value in as_list(values)
            if value is not None}


def statement_allowed_ips(statement: dict[str, Any]) -> set[str]:
    """
    The aws:SourceIp values of an Allow statement's IP conditions (ALLOW_IP_CONDITION_OPERATORS); none for Deny.
    """

    if statement.get("Effect") != "Allow":
        return set()
    return {str(value) for operator, condition in (statement.get("Condition") or {}).items()
            if operator in ALLOW_IP_CONDITION_OPERATORS and isinstance(condition, dict)
            for key, values in condition.items() if key.lower() == "aws:sourceip" for value in as_list(values)}


def access_policy_summary(policy: Any, max_ips: int | None = None) -> dict[str, Any]:
    """
    An access policy (the JSON policy text of AccessPolicies) summarized: StatementCount, Principals (sorted),
    IpAllowList (the sorted aws:SourceIp values of the Allow statements' IpAddress conditions, the first max_ips),
    IpAllowListCount, IpAllowListTruncated, IpAllowListSha256 (of the whole sorted list), Sha256 (of the canonical
    JSON: equal policies have equal hashes whatever the formatting; of the text when it is not JSON - Error says so).
    An empty policy: zero statements, hashes None.

    :param policy: the policy text (or the parsed document)
    :param max_ips: None - every address
    :return:
    """

    empty = {"StatementCount": 0, "Principals": [], "IpAllowList": [], "IpAllowListCount": 0,
             "IpAllowListTruncated": False, "IpAllowListSha256": None, "Sha256": None}
    if policy in (None, ""):
        return empty
    try:
        document = json.loads(policy) if isinstance(policy, str) else policy
    except ValueError:
        return {**empty, "StatementCount": None, "Sha256": sha256_text(str(policy)), "Error": "the access policy is not JSON"}
    statements = [statement for statement in as_list((document if isinstance(document, dict) else {}).get("Statement") or [])
                  if isinstance(statement, dict)]
    ip_allow_list = sorted(set().union(*(statement_allowed_ips(statement) for statement in statements)))
    return {"StatementCount": len(statements),
            "Principals": sorted(set().union(*(statement_principals(statement) for statement in statements))),
            "IpAllowList": ip_allow_list[:max_ips] if max_ips is not None else ip_allow_list,
            "IpAllowListCount": len(ip_allow_list), "IpAllowListTruncated": max_ips is not None and len(ip_allow_list) > max_ips,
            "IpAllowListSha256": json_sha256(ip_allow_list), "Sha256": json_sha256(document)}


def summarize_domain_config(config: dict[str, Any], max_ips: int | None = None) -> dict[str, Any]:
    """
    A DomainConfig with the access policy texts summarized (access_policy_summary): AccessPolicies Options, and the
    ActiveValue / PendingValue of an AccessPolicies change in ModifyingProperties.

    :param config:
    :param max_ips:
    :return:
    """

    ret = dict(config)
    if isinstance(config.get("AccessPolicies"), dict):
        ret["AccessPolicies"] = {**config["AccessPolicies"],
                                 "Options": access_policy_summary(config["AccessPolicies"].get("Options"), max_ips=max_ips)}
    if isinstance(config.get("ModifyingProperties"), list):
        ret["ModifyingProperties"] = [
            {**modifying, **{key: access_policy_summary(modifying[key], max_ips=max_ips) for key in ("ActiveValue", "PendingValue")
                             if key in modifying}} if modifying.get("Name") == "AccessPolicies" else modifying
            for modifying in config["ModifyingProperties"]]
    return ret


# ---- metrics ----

def metric_statistic(stat: str) -> str:
    """
    A CloudWatch statistic: METRIC_STATISTICS ignoring case, or a percentile (p99, p99.9); empty - Average.

    :raises ValueError: neither
    """

    if PERCENTILE_REGEX.fullmatch(stat.strip()):
        return stat.strip().lower()
    return canonical(stat or "Average", METRIC_STATISTICS, "statistic (or a percentile: p99)")


def metric_specs(presets: Iterable[str] = ("health",), metrics: Iterable[str] = ()) -> list[tuple[str, str, str]]:
    """
    The metrics to read: those of the presets, then the extra metrics ("MetricName" - Average, or
    "MetricName:Statistic"), without duplicates.

    :return: [(preset or "custom", metric name, statistic)]
    :raises ValueError: an unknown preset or statistic, or not 1 to MAX_METRICS metrics
    """

    specs: list[tuple[str, str, str]] = []
    for preset in presets:
        name = canonical(preset, tuple(METRIC_PRESETS), "preset")
        specs += [(name, metric_name, stat) for metric_name, stat in METRIC_PRESETS[name]]
    for metric in metrics:
        metric_name, _, stat = metric.partition(":")
        if not metric_name.strip():
            raise ValueError(f"A metric name expected: {metric!r}")
        specs.append(("custom", metric_name.strip(), metric_statistic(stat)))
    unique: list[tuple[str, str, str]] = []
    for spec in specs:
        if spec[1:] not in {known[1:] for known in unique}:
            unique.append(spec)
    if not unique or len(unique) > MAX_METRICS:
        raise ValueError(f"Between 1 and {MAX_METRICS} metrics expected, received {len(unique)}")
    return unique


def align_window(start_time: datetime.datetime, end_time: datetime.datetime,
                 period: int) -> tuple[datetime.datetime, datetime.datetime]:
    """
    A fixed window of whole periods: the end aligned down to the period, the start the window's whole periods before
    it, so two windows of the same length (e.g. "1h" before and after an upgrade) cover the same number of periods,
    aligned the same way.

    :raises ValueError: period not a positive multiple of 60, or a window shorter than one period
    """

    if period <= 0 or period % 60:
        raise ValueError(f"period must be a positive multiple of 60 seconds: {period}")
    periods = int((end_time - start_time).total_seconds()) // period
    if periods < 1:
        raise ValueError(f"The window must hold at least one period of {period} seconds: {start_time} - {end_time}")
    end = datetime.datetime.fromtimestamp(int(end_time.timestamp()) // period * period, datetime.timezone.utc)
    return end - datetime.timedelta(seconds=periods * period), end


def metric_queries(specs: list[tuple[str, str, str]], dimensions: dict[str, str], period: int) -> list[dict[str, Any]]:
    """
    MonitoringInspectionAPI.get_metrics_data queries of the specs, ids m0, m1...
    """

    return [{"Id": f"m{index}", "Namespace": METRIC_NAMESPACE, "MetricName": metric_name, "Dimensions": dimensions,
             "Stat": stat, "Period": period} for index, (_, metric_name, stat) in enumerate(specs)]


def metric_rows(specs: list[tuple[str, str, str]], results: dict[str, dict[str, Any]],
                include_datapoints: bool = False) -> list[dict[str, Any]]:
    """
    One row per spec: {"Preset", "MetricName", "Stat", "StatusCode", **MonitoringInspectionAPI.datapoints_summary}
    (+ "Timestamps", "Values").

    :param specs: metric_specs
    :param results: get_metrics_data "Results" by query id
    :param include_datapoints:
    :return:
    """

    rows = []
    for index, (preset, metric_name, stat) in enumerate(specs):
        result = results.get(f"m{index}") or {}
        timestamps, values = result.get("Timestamps") or [], result.get("Values") or []
        row = {"Preset": preset, "MetricName": metric_name, "Stat": stat, "StatusCode": result.get("StatusCode"),
               **MonitoringInspectionAPI.datapoints_summary(timestamps, values)}
        if include_datapoints:
            row["Timestamps"], row["Values"] = timestamps, values
        rows.append(row)
    return rows
