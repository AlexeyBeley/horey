"""
The capture of the OpenSearch AWS provider, one file per item (each one or two AWS requests; a resumed call skips the
written files):

    domain/status.json               DescribeDomain, the access policy summarized (every address kept)
    domain/config.json               DescribeDomainConfig, the access policy summarized
    domain/health.json               DescribeDomainHealth
    domain/nodes.json                DescribeDomainNodes with the counts
    domain/upgrade_history.json      GetUpgradeHistory and GetUpgradeStatus
    domain/change_progress.json      DescribeDomainChangeProgress of the latest change
    domain/scheduled_actions.json    ListScheduledActions
    domain/compatible_versions.json  GetCompatibleVersions
    domain/packages.json             ListPackagesForDomain
    domain/dry_run.json              DescribeDryRunProgress of the latest dry run (not_available without one)
    cloudwatch/window_<N>m.json      the AWS/ES metrics of the N minutes ending at the anchor (one GetMetricData)
"""

import datetime
from typing import Any, Callable

from horey.infrastructure_api.opensearch_aws_snapshot.client import OpenSearchAWSClient
from horey.infrastructure_api.opensearch_aws_snapshot.findings import window_path
from horey.infrastructure_api.opensearch_inspection_summaries import access_policy_summary, summarize_domain_config
from horey.snapshot_contract.model import Phase

DOMAIN_ITEMS = ("status", "config", "health", "nodes", "upgrade_history", "change_progress", "scheduled_actions",
                "compatible_versions", "packages", "dry_run")
# AWS error categories of an optional item that mean "there is none" (e.g. no dry run was ever made).
NOT_AVAILABLE_CATEGORIES = ("not_found", "invalid_request")


def jsonable(value: Any) -> Any:
    """
    A document with its datetimes as ISO 8601 UTC texts ("2026-12-20T02:05:00Z").
    """

    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, datetime.datetime):
        aware = value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)
        return aware.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    return value


def status_document(status: dict[str, Any]) -> dict[str, Any]:
    """
    A DomainStatus as stored: the access policy text (also in ModifyingProperties) summarized with every address.
    """

    ret = dict(status)
    if "AccessPolicies" in ret:
        ret["AccessPolicies"] = access_policy_summary(ret["AccessPolicies"])
    if isinstance(ret.get("ModifyingProperties"), list):
        ret["ModifyingProperties"] = summarize_domain_config({"ModifyingProperties": ret["ModifyingProperties"]})["ModifyingProperties"]
    return ret


def optional(produce: Callable[[], Any]) -> Any:
    """
    produce(); {"not_available": True, "message"} when AWS has none (not found or refused as invalid).
    """

    try:
        return produce()
    except Exception as error_inst:  # pylint: disable= broad-exception-caught
        if getattr(error_inst, "category", None) in NOT_AVAILABLE_CATEGORIES:
            return {"not_available": True, "message": str(error_inst)}
        raise


def client_id_of(status: Any) -> str:
    """
    The account id (the CloudWatch ClientId dimension) of a stored DomainStatus' ARN, "" when unknown.
    """

    arn = status.get("ARN") if isinstance(status, dict) and not status.get("capture_error") else None
    parts = str(arn or "").split(":")
    return parts[4] if len(parts) > 5 else ""


class OpenSearchAWSCapture:
    """
    The phases of one create call: domain, then cloudwatch.
    """

    def __init__(self, ctx: Any) -> None:
        """
        :param ctx: the CaptureContext; ctx.client is an OpenSearchAWSClient
        """

        self.ctx = ctx

    @property
    def client(self) -> OpenSearchAWSClient:
        """
        The run's client.
        """

        return self.ctx.client

    def phases(self) -> list[Phase]:
        """
        The phases, in order.
        """

        return [Phase("domain", lambda _ctx: self.phase_domain()), Phase("cloudwatch", lambda _ctx: self.phase_cloudwatch())]

    def producers(self) -> dict[str, Callable[[], Any]]:
        """
        The domain items' producers, by DOMAIN_ITEMS name.
        """

        client = self.client
        return {"status": lambda: status_document(client.describe_domain()),
                "config": lambda: {"DomainConfig": summarize_domain_config(client.get_domain_config())},
                "health": client.get_domain_health,
                "nodes": client.list_domain_nodes,
                "upgrade_history": client.get_upgrade_history,
                "change_progress": client.get_change_progress,
                "scheduled_actions": client.list_scheduled_actions,
                "compatible_versions": client.get_compatible_versions,
                "packages": client.list_domain_packages,
                "dry_run": lambda: optional(client.get_dry_run_progress)}

    def phase_domain(self) -> bool:
        """
        Section domain.

        :return: False when the budget stopped it
        """

        producers = self.producers()
        for name in DOMAIN_ITEMS:
            if not self.ctx.file_item(f"domain/{name}.json", "domain", lambda produce=producers[name]: jsonable(produce())):
                return False
        return True

    def phase_cloudwatch(self) -> bool:
        """
        Section cloudwatch: one window per options.metrics_windows_minutes, ending at the anchor.

        :return: False when the budget stopped it
        """

        options = self.ctx.options
        anchor = datetime.datetime.fromtimestamp(self.ctx.anchor_ms / 1000, datetime.timezone.utc)
        client_id = client_id_of(self.ctx.read("domain/status.json"))
        for minutes in options.metrics_windows_minutes:
            def produce(minutes: int = minutes) -> Any:
                return jsonable(self.client.get_domain_metrics(
                    anchor - datetime.timedelta(minutes=minutes), anchor, presets=options.metrics_presets,
                    metrics=options.metrics_extra, period=options.metrics_period_seconds, client_id=client_id))

            if not self.ctx.file_item(window_path(minutes), "cloudwatch", produce):
                return False
        return True

    def progress(self) -> None:
        """
        The totals per item type.
        """

        progress = self.ctx.manifest.setdefault("progress", {})
        progress.setdefault("domain", {"done": 0, "total": 0, "errors": 0})["total"] = len(DOMAIN_ITEMS)
        progress.setdefault("cloudwatch", {"done": 0, "total": 0, "errors": 0})["total"] = len(self.ctx.options.metrics_windows_minutes)

    def finish(self) -> None:
        """
        The captured engine and service software versions in the manifest's aws block, the items not captured, and a
        warning per window with metrics without datapoints (they are not compared).
        """

        manifest = self.ctx.manifest
        aws = manifest.setdefault("aws", {})
        status = self.ctx.read("domain/status.json")
        if isinstance(status, dict) and not status.get("capture_error"):
            aws["engine_version"] = status.get("EngineVersion")
            aws["service_software_version"] = (status.get("ServiceSoftwareOptions") or {}).get("CurrentVersion")
        paths = [f"domain/{name}.json" for name in DOMAIN_ITEMS] + [window_path(minutes) for minutes in self.ctx.options.metrics_windows_minutes]
        aws["capture_errors"] = [path for path in paths if isinstance(self.ctx.read(path), dict) and self.ctx.read(path).get("capture_error")]
        warnings = manifest.setdefault("warnings", [])
        for minutes in self.ctx.options.metrics_windows_minutes:
            document = self.ctx.read(window_path(minutes))
            no_data = document.get("NoData") if isinstance(document, dict) else None
            warning = f"CloudWatch: no datapoints for {', '.join(no_data)} in the {minutes}-minute window: not compared" if no_data else None
            if warning and warning not in warnings:
                warnings.append(warning)
