"""
The health checks of the OpenSearch AWS provider on one snapshot: a domain change in progress, the cluster health AWS
reports, the upgrade eligibility of the target version (GetCompatibleVersions), the last upgrade or eligibility check,
the latest dry run (validation failures, blue/green), a pending service software update, and the metrics whose levels
are a problem in the shortest window.
"""

from typing import Any

from horey.infrastructure_api.opensearch_aws_snapshot.compare import number_text, rule_of
from horey.infrastructure_api.opensearch_aws_snapshot.findings import SECTION_CLOUDWATCH, SECTION_DOMAIN, window_path
from horey.infrastructure_api.opensearch_aws_snapshot.rules import same_engine_version

FAILED_UPGRADE_STATUSES = ("FAILED", "SUCCEEDED_WITH_ISSUES")
RUNNING_CHANGE_STATUSES = ("PENDING", "PROCESSING")


class OpenSearchAWSHealth:
    """
    The health check of one snapshot.
    """

    def __init__(self, ctx: Any) -> None:
        """
        :param ctx: the HealthContext
        """

        self.ctx = ctx
        manifest = ctx.view.manifest
        aws = manifest.get("aws") or {}
        self.domain = aws.get("domain_name")
        self.step_fields = {"domain": self.domain, "region": aws.get("region"), "snapshot_id": ctx.view.id}
        self.target_version = ctx.target_version or (manifest.get("options") or {}).get("target_version")

    def read(self, path: str) -> dict[str, Any] | None:
        """
        A captured file, None when it is missing, not captured or not available.
        """

        document = self.ctx.view.read(path)
        if not isinstance(document, dict) or document.get("capture_error") or document.get("not_available"):
            return None
        return document

    def add(self, category: str, key: str, conditions: list[str] | None = None, section: str = SECTION_DOMAIN, item: str | None = None,
            **fields: Any) -> None:
        """
        Add a finding.
        """

        location = {"section": section, "item": item or self.domain, "key": key}
        step_fields = {**self.step_fields, **fields.pop("step_fields", {})}
        self.ctx.add(self.ctx.new_finding(category, location, conditions or [], step_fields=step_fields, **fields))

    def run(self) -> None:
        """
        Every check.
        """

        status = self.read("domain/status.json")
        if status is not None:
            self.check_change_in_progress(status)
            self.check_eligibility(status)
            self.check_service_software(status)
        self.check_health()
        self.check_upgrade_status()
        self.check_dry_run()
        self.check_metrics()

    def check_change_in_progress(self, status: dict[str, Any]) -> None:
        """
        domain_change_in_progress: processing flags, a processing status other than Active, properties changing, the
        latest change still running.
        """

        reasons = []
        if status.get("DomainProcessingStatus") not in (None, "Active"):
            reasons.append(f"DomainProcessingStatus {status.get('DomainProcessingStatus')}")
        reasons += [flag for flag in ("Processing", "UpgradeProcessing") if status.get(flag) is True]
        if status.get("ModifyingProperties"):
            reasons.append(f"{len(status['ModifyingProperties'])} properties changing")
        progress = self.read("domain/change_progress.json")
        if progress is not None and progress.get("Status") in RUNNING_CHANGE_STATUSES:
            reasons.append(f"change {progress.get('ChangeId')} {progress.get('Status')}")
        if reasons:
            self.add("domain_change_in_progress", "DomainProcessingStatus", message=", ".join(reasons),
                     evidence=[{"snapshot_id": self.ctx.view.id, "path": "domain/status.json", "pointer": "/DomainProcessingStatus"}])

    def check_eligibility(self, status: dict[str, Any]) -> None:
        """
        domain_upgrade_not_eligible: the target version is neither the current one nor a compatible target of it.
        """

        current = status.get("EngineVersion")
        versions = self.read("domain/compatible_versions.json")
        if not self.target_version or versions is None or same_engine_version(current, self.target_version):
            return
        targets = [target for entry in versions.get("CompatibleVersions") or [] if same_engine_version(entry.get("SourceVersion"), current)
                   for target in entry.get("TargetVersions") or []]
        if not any(same_engine_version(target, self.target_version) for target in targets):
            self.add("domain_upgrade_not_eligible", "EngineVersion", before=current, after=self.target_version,
                     message=f"compatible targets: {', '.join(targets) or 'none'}", details={"compatible_targets": targets},
                     evidence=[{"snapshot_id": self.ctx.view.id, "path": "domain/compatible_versions.json", "pointer": "/CompatibleVersions"}])

    def check_service_software(self, status: dict[str, Any]) -> None:
        """
        domain_service_software_update: an update is available (required when its deployment is not optional).
        """

        software = status.get("ServiceSoftwareOptions") or {}
        if software.get("UpdateAvailable") is not True:
            return
        automated = software.get("AutomatedUpdateDate")
        message = f"available ({software.get('UpdateStatus')})" + (f", automated update {automated}" if automated else "")
        self.add("domain_service_software_update", "ServiceSoftwareOptions.NewVersion",
                 ["required"] if software.get("OptionalDeployment") is False else [], before=software.get("CurrentVersion"),
                 after=software.get("NewVersion"), message=message)

    def check_health(self) -> None:
        """
        domain_health_not_green: DescribeDomainHealth's ClusterHealth is not Green.
        """

        health = self.read("domain/health.json")
        cluster_health = None if health is None else health.get("ClusterHealth")
        if cluster_health in (None, "Green"):
            return
        self.add("domain_health_not_green", "ClusterHealth", ["yellow"] if cluster_health == "Yellow" else [], after=cluster_health,
                 message=f"{health.get('TotalUnAssignedShards')} unassigned shards of {health.get('TotalShards')}")

    def check_upgrade_status(self) -> None:
        """
        domain_upgrade_failed: the last upgrade or upgrade eligibility check did not succeed.
        """

        history = self.read("domain/upgrade_history.json")
        status = (history or {}).get("CurrentUpgradeStatus") or {}
        if status.get("StepStatus") in FAILED_UPGRADE_STATUSES:
            self.add("domain_upgrade_failed", str(status.get("UpgradeStep")), after=status.get("StepStatus"), message=str(status.get("UpgradeName")))

    def check_dry_run(self) -> None:
        """
        domain_dry_run_validation_failed and domain_change_needs_blue_green of the latest dry run.
        """

        dry_run = self.read("domain/dry_run.json")
        if dry_run is None:
            return
        failures = (dry_run.get("DryRunProgressStatus") or {}).get("ValidationFailures") or []
        if failures:
            self.add("domain_dry_run_validation_failed", "DryRunProgressStatus.ValidationFailures",
                     message=f"{len(failures)}: {failures[0].get('Message') or failures[0].get('Code')}", details={"validation_failures": failures})
        if dry_run.get("BlueGreen") is True:
            self.add("domain_change_needs_blue_green", "DryRunResults.DeploymentType",
                     message=str((dry_run.get("DryRunResults") or {}).get("Message") or ""))

    def check_metrics(self) -> None:
        """
        metrics_problem: the levels of the shortest window's metrics that are a problem (METRIC_RULES).
        """

        windows = (self.ctx.view.manifest.get("options") or {}).get("metrics_windows_minutes") or []
        document = self.read(window_path(min(windows))) if windows else None
        if document is None:
            return
        window = document.get("Window") or {}
        for row in document.get("Metrics") or []:
            rule = rule_of(None, row.get("MetricName"))
            value = row.get(rule.value) if rule is not None else None
            if rule is None or value is None or not rule.problem(value):
                continue
            limit = f"above {number_text(rule.problem_above)}" if rule.problem_above is not None else f"below {number_text(rule.problem_below)}"
            self.add("metrics_problem", f"{min(windows)}m {row.get('Stat')}", section=SECTION_CLOUDWATCH, item=row.get("MetricName"),
                     severity=rule.severity, after=value, message=f"({rule.value}, {limit})",
                     step_fields={"metric_spec": f"{row.get('MetricName')}:{row.get('Stat')}", "window": f"{min(windows)}m",
                                  "end_time": window.get("EndTime"), "period": window.get("PeriodSeconds")})
