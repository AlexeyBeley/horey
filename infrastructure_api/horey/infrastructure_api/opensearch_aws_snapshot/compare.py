"""
The comparison areas of the OpenSearch AWS provider:

    aws_domain   engine version (expected on an engine upgrade to the target version), the configuration per key, the
                 access policy (by its canonical hash, then the address and principal sets), packages, node counts
    aws_metrics  the CloudWatch windows of equal length: each metric's summary statistic against METRIC_RULES
"""

import dataclasses
from collections import Counter
from typing import Any

from horey.infrastructure_api.opensearch_aws_snapshot.findings import SECTION_CLOUDWATCH, SECTION_DOMAIN
from horey.infrastructure_api.opensearch_aws_snapshot.rules import (CONFIG_SKIPPED_OPTIONS, METRIC_RULES, MetricRule, expected_changes,
                                                                     is_expected, same_engine_version)
from horey.snapshot_contract.diff import json_diff, values_equal
from horey.snapshot_contract.model import Area, CompareOptionsBase
from horey.snapshot_contract.timeutil import iso_to_milliseconds

MAX_LISTED = 20


@dataclasses.dataclass
class OpenSearchAWSCompareOptions(CompareOptionsBase):
    """
    cold_cache_hours: a latency / CPU / JVM worsening within this many hours after a finished domain change (nodes
    replaced, caches cold) is environment_change. metric_thresholds: per metric name {"relative", "absolute"} replacing
    the METRIC_RULES thresholds (e.g. from the target's profile).
    """

    cold_cache_hours: float = 6
    metric_thresholds: dict[str, dict[str, float]] = dataclasses.field(default_factory=dict)


def rule_of(options: Any, metric_name: str) -> MetricRule | None:
    """
    The metric's rule with the options' thresholds, None for a metric without a rule (not judged).
    """

    rule = METRIC_RULES.get(metric_name)
    overrides = (getattr(options, "metric_thresholds", None) or {}).get(metric_name) or {}
    if rule is None or not overrides:
        return rule
    return dataclasses.replace(rule, **{key: float(value) for key, value in overrides.items() if key in ("relative", "absolute")})


def number_text(value: Any) -> str:
    """
    A metric value for a title: integers without decimals, others with up to 4 significant digits.
    """

    return f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


class OpenSearchAWSComparison:
    """
    One comparison's AWS areas.
    """

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        aws = ctx.after.manifest.get("aws") or ctx.before.manifest.get("aws") or {}
        self.domain = aws.get("domain_name")
        self.step_fields = {"domain": self.domain, "region": aws.get("region")}
        options = ctx.after.manifest.get("options") or {}
        self.kind, self.target_version = options.get("kind"), options.get("target_version")
        # The key prefixes the operation changes by itself (expected_changes), set by compare_domain.
        self.expected: tuple[str, ...] = ()

    def areas(self) -> list[Area]:
        """
        The areas, in order.
        """

        return [Area("aws_domain", lambda _ctx: self.compare_domain()), Area("aws_metrics", lambda _ctx: self.compare_metrics())]

    def documents(self, path: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """
        A file of both snapshots, None unless both captured it.
        """

        if not self.ctx.both_have(path):
            return None
        return self.ctx.before.read(path), self.ctx.after.read(path)

    def add(self, category: str, key: str, conditions: list[str] | None = None, section: str = SECTION_DOMAIN, item: str | None = None,
            **fields: Any) -> None:
        """
        Add a finding of the domain (or of a metric: section and item).
        """

        location = {"section": section, "item": item or self.domain, "key": key}
        step_fields = {**self.step_fields, **fields.pop("step_fields", {})}
        self.ctx.add(self.ctx.new_finding(category, location, conditions or [], step_fields=step_fields, **fields))

    # ---- domain ----

    def compare_domain(self) -> None:
        """
        Area aws_domain.
        """

        statuses = self.documents("domain/status.json")
        before_version = after_version = None
        if statuses is not None:
            before_version, after_version = statuses[0].get("EngineVersion"), statuses[1].get("EngineVersion")
            self.compare_engine_version(before_version, after_version)
        self.expected = expected_changes(self.kind, before_version, after_version)
        if statuses is not None:
            before, after = ((status.get("ServiceSoftwareOptions") or {}).get("CurrentVersion") for status in statuses)
            self.config_change("ServiceSoftwareOptions.CurrentVersion", before, after, "domain/status.json")
        configs = self.documents("domain/config.json")
        if configs is not None:
            self.compare_config(configs[0].get("DomainConfig") or {}, configs[1].get("DomainConfig") or {})
        packages = self.documents("domain/packages.json")
        if packages is not None:
            self.compare_packages(packages[0].get("Packages") or [], packages[1].get("Packages") or [])
        nodes = self.documents("domain/nodes.json")
        if nodes is not None:
            self.compare_nodes(nodes[0], nodes[1])

    def compare_engine_version(self, before: Any, after: Any) -> None:
        """
        domain_engine_version_changed: expected on an engine upgrade to the target version.
        """

        if before == after:
            return
        conditions = [] if self.kind == "engine_upgrade" else ["unexpected_kind"]
        if self.target_version and not same_engine_version(after, self.target_version):
            conditions.append("not_target")
        message = f"engine version {before} -> {after}" + (f", target {self.target_version}" if self.target_version else "")
        self.add("domain_engine_version_changed", "EngineVersion", conditions, before=before, after=after, message=message,
                 evidence=self.ctx.evidence("domain/status.json", "domain/status.json", "/EngineVersion"))

    def config_change(self, key: str, before: Any, after: Any, path: str, change: str = "changed") -> None:
        """
        domain_config_changed of one key, expected when the operation changes it by itself.
        """

        if change == "changed" and values_equal(before, after):
            return
        conditions = ["expected"] if is_expected(key, self.expected) else []
        pointer = "/" + key.replace(".", "/")
        self.add("domain_config_changed", key, conditions, before=before, after=after, message=f"{key} {change}",
                 evidence=self.ctx.evidence(path, path, pointer))

    def compare_config(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """
        The DescribeDomainConfig options per key (their Status left out), then the access policy.
        """

        for option in sorted((set(before) | set(after)) - set(CONFIG_SKIPPED_OPTIONS)):
            before_options, after_options = ((config.get(option) or {}).get("Options") for config in (before, after))
            for change in json_diff(before_options, after_options, path=option):
                self.config_change(str(change["path"]), change.get("before"), change.get("after"), "domain/config.json",
                                   change=change.get("change") or "changed")
        before_policy, after_policy = ((config.get("AccessPolicies") or {}).get("Options") or {} for config in (before, after))
        self.compare_access_policy(before_policy, after_policy)

    def compare_access_policy(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """
        access_policy_changed when the canonical hashes differ: the added and removed addresses and principals.
        """

        if before.get("Sha256") == after.get("Sha256"):
            return
        details: dict[str, Any] = {}
        parts = []
        for key, label in (("IpAllowList", "addresses"), ("Principals", "principals")):
            added = sorted(set(after.get(key) or []) - set(before.get(key) or []))
            removed = sorted(set(before.get(key) or []) - set(after.get(key) or []))
            details[f"{label}_added"], details[f"{label}_removed"] = added[:MAX_LISTED], removed[:MAX_LISTED]
            if added or removed:
                parts.append(f"{label} +{len(added)} -{len(removed)}")
        if before.get("StatementCount") != after.get("StatementCount"):
            parts.append(f"statements {before.get('StatementCount')} -> {after.get('StatementCount')}")
        message = ", ".join(parts) or "conditions or actions changed"
        self.add("access_policy_changed", "AccessPolicies", before=before.get("Sha256"), after=after.get("Sha256"), message=message,
                 details=details, evidence=self.ctx.evidence("domain/config.json", "domain/config.json", "/DomainConfig/AccessPolicies/Options"))

    def compare_packages(self, before: list[dict[str, Any]], after: list[dict[str, Any]]) -> None:
        """
        Packages by name: removed, added, version or association status changed.
        """

        before_by_name = {package.get("PackageName"): package for package in before}
        after_by_name = {package.get("PackageName"): package for package in after}
        for name in sorted(set(before_by_name) | set(after_by_name), key=str):
            old, new = before_by_name.get(name), after_by_name.get(name)
            if old is None or new is None:
                self.config_change(f"Packages.{name}", None if old is None else old.get("PackageVersion"),
                                   None if new is None else new.get("PackageVersion"), "domain/packages.json",
                                   change="added" if old is None else "removed")
                continue
            for field in ("PackageVersion", "DomainPackageStatus", "PackageType"):
                self.config_change(f"Packages.{name}.{field}", old.get(field), new.get(field), "domain/packages.json")

    def compare_nodes(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """
        The node count, the counts per node type and per instance type (node ids change with every blue/green change:
        not compared).
        """

        self.config_change("Nodes.Total", (before.get("Counts") or {}).get("Total"), (after.get("Counts") or {}).get("Total"), "domain/nodes.json")
        for field in ("NodeType", "InstanceType"):
            old, new = (Counter(str(node.get(field)) for node in document.get("Nodes") or []) for document in (before, after))
            for name in sorted(set(old) | set(new)):
                self.config_change(f"Nodes.{field}.{name}", old.get(name, 0), new.get(name, 0), "domain/nodes.json")

    # ---- metrics ----

    def recent_change_end(self) -> int | None:
        """
        When the after snapshot's latest finished domain change (or upgrade) ended, epoch milliseconds.
        """

        times = []
        progress = self.ctx.after.read("domain/change_progress.json") or {}
        if progress.get("Status") == "COMPLETED" and progress.get("LastUpdatedTime"):
            times.append(iso_to_milliseconds(progress["LastUpdatedTime"]))
        for upgrade in (self.ctx.after.read("domain/upgrade_history.json") or {}).get("UpgradeHistories") or []:
            if str(upgrade.get("UpgradeStatus", "")).startswith("SUCCEEDED") and upgrade.get("StartTimestamp"):
                times.append(iso_to_milliseconds(upgrade["StartTimestamp"]))
        times = [value for value in times if value is not None]
        return max(times) if times else None

    def cold_cache(self) -> bool:
        """
        The after snapshot's anchor is within cold_cache_hours after a finished domain change.
        """

        end, anchor = self.recent_change_end(), self.ctx.after.manifest.get("anchor_ms")
        hours = float(getattr(self.ctx.options, "cold_cache_hours", 6) or 0)
        return end is not None and anchor is not None and 0 <= anchor - end <= hours * 3600 * 1000

    def compare_metrics(self) -> None:
        """
        Area aws_metrics: the windows both snapshots captured with the same length and period.
        """

        cold_cache = self.cold_cache()
        for name in sorted(set(self.ctx.before.files(SECTION_CLOUDWATCH)) & set(self.ctx.after.files(SECTION_CLOUDWATCH))):
            documents = self.documents(f"{SECTION_CLOUDWATCH}/{name}")
            if documents is None:
                continue
            windows = [document.get("Window") or {} for document in documents]
            lengths = [iso_to_milliseconds(window.get("EndTime")) - iso_to_milliseconds(window.get("StartTime"))
                       if window.get("EndTime") and window.get("StartTime") else None for window in windows]
            if lengths[0] != lengths[1] or windows[0].get("PeriodSeconds") != windows[1].get("PeriodSeconds"):
                self.ctx.warnings.append(f"CloudWatch {name}: the windows differ in length or period: not compared")
                continue
            self.compare_window(name, documents, windows[1], cold_cache)

    def compare_window(self, name: str, documents: tuple[dict[str, Any], dict[str, Any]], window: dict[str, Any], cold_cache: bool) -> None:
        """
        The metrics of one window: metrics_regression where a metric is worse than its rule allows.
        """

        before, after = ({(row.get("MetricName"), row.get("Stat")): row for row in document.get("Metrics") or []} for document in documents)
        minutes = round((iso_to_milliseconds(window["EndTime"]) - iso_to_milliseconds(window["StartTime"])) / 60000)
        no_data = []
        for metric_name, stat in sorted(set(before) & set(after), key=str):
            rule = rule_of(self.ctx.options, metric_name)
            if rule is None:
                continue
            old, new = before[(metric_name, stat)].get(rule.value), after[(metric_name, stat)].get(rule.value)
            if old is None and new is None:
                continue  # not published: each capture's warnings say so
            if old is None or new is None:
                no_data.append(metric_name)
                continue
            if not rule.worsening(old, new):
                continue
            conditions = (["status"] if rule.status else []) + (["cold_cache"] if rule.cold_cache and cold_cache else [])
            self.add("metrics_regression", f"{minutes}m {stat}", conditions, section=SECTION_CLOUDWATCH, item=metric_name,
                     severity="minor" if "cold_cache" in conditions else rule.severity, before=old, after=new,
                     message=f"{rule.value} of the {stat} per {window.get('PeriodSeconds')} s: {number_text(old)} -> {number_text(new)}",
                     evidence=self.ctx.evidence(f"{SECTION_CLOUDWATCH}/{name}", f"{SECTION_CLOUDWATCH}/{name}", "/Metrics"),
                     step_fields={"metric_spec": f"{metric_name}:{stat}", "window": f"{minutes}m", "end_time": window.get("EndTime"),
                                  "period": window.get("PeriodSeconds")})
        if no_data:
            self.ctx.warnings.append(f"CloudWatch {name}: no datapoints on one side for {', '.join(no_data)}: not compared")
