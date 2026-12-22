"""
Read-only inspection of Amazon OpenSearch Service domains through the AWS control plane (boto3 "opensearch"): domain
status and configuration, configuration changes with their progress and durations, engine upgrades, health, nodes,
maintenance actions, scheduled actions, Auto-Tune, versions. Who started a change comes from CloudTrail (CloudtrailAPI).

Never the data plane (no es:ESHttp* call: indices, documents and search are the opensearch_api package) and never a
write operation.
"""

import datetime
import json
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.aws_clients.cloudtrail_client import CloudTrailClient
from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.cloudtrail_api import CloudtrailAPI
from horey.infrastructure_api.cloudtrail_api_configuration_policy import CloudtrailAPIConfigurationPolicy
from horey.infrastructure_api import opensearch_inspection_summaries as summaries
from horey.infrastructure_api.inspection_api import InspectionAPI
from horey.infrastructure_api.monitoring_inspection_api import MonitoringInspectionAPI

OLDEST = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)


class OpenSearchInspectionAPI(InspectionAPI):
    """
    OpenSearch Service domains. Every method takes a region, default the environment region: a domain often lives in
    another region than the environment (e.g. one domain shared by several environments).
    Durations are measured from AWS timestamps: StartTime, EndTime (now when still running - InProgress),
    DurationSeconds, DurationHuman, and Reason when AWS gives no end time.
    """

    # CloudTrail LookupEvents (get_update_durations) is declared by CloudtrailAPI.
    AWS_OPERATIONS = {
        "opensearch": {"list_domain_names": "es:ListDomainNames",
                       "describe_domains": "es:DescribeDomains",
                       "describe_domain": "es:DescribeDomain",
                       "describe_domain_change_progress": "es:DescribeDomainChangeProgress",
                       "get_upgrade_history": "es:GetUpgradeHistory",
                       "get_upgrade_status": "es:GetUpgradeStatus",
                       "describe_domain_config": "es:DescribeDomainConfig",
                       "describe_domain_health": "es:DescribeDomainHealth",
                       "describe_domain_nodes": "es:DescribeDomainNodes",
                       "list_scheduled_actions": "es:ListScheduledActions",
                       "list_domain_maintenances": "es:ListDomainMaintenances",
                       "get_domain_maintenance_status": "es:GetDomainMaintenanceStatus",
                       "describe_dry_run_progress": "es:DescribeDryRunProgress",
                       "list_versions": "es:ListVersions",
                       "get_compatible_versions": "es:GetCompatibleVersions",
                       "describe_domain_auto_tunes": "es:DescribeDomainAutoTunes",
                       "list_packages_for_domain": "es:ListPackagesForDomain"},
    }
    # CloudWatch GetMetricData (get_domain_metrics) is declared by MonitoringInspectionAPI.

    ENGINE_TYPES = ("OpenSearch", "Elasticsearch")
    MAINTENANCE_ACTIONS = ("REBOOT_NODE", "RESTART_SEARCH_PROCESS", "RESTART_DASHBOARD")
    MAINTENANCE_STATUSES = ("PENDING", "IN_PROGRESS", "COMPLETED", "FAILED", "TIMED_OUT")
    # Running statuses are measured until now, finished ones until their last update time.
    CHANGE_RUNNING_STATUSES = ("PENDING", "PROCESSING")
    CHANGE_FINISHED_STATUSES = ("COMPLETED", "FAILED")
    UPGRADE_RUNNING_STATUSES = ("IN_PROGRESS",)
    MAINTENANCE_RUNNING_STATUSES = ("PENDING", "IN_PROGRESS")
    MAINTENANCE_FINISHED_STATUSES = ("COMPLETED", "FAILED", "TIMED_OUT")
    # DescribeDryRunProgress DryRunResults.DeploymentType: blue/green or not; "Undetermined" - unknown.
    DEPLOYMENT_TYPE_BLUE_GREEN = {"Blue/Green": True, "DynamicUpdate": False, "None": False}

    # Words of the DescribeDomainChangeProgress stage names showing a blue/green deployment (a new set of nodes, the
    # shards copied to it, the old nodes removed), matched in the lowercase names with "_" and "-" as spaces.
    # From the stages AWS documents for configuration changes: "Creating a new environment", "Provisioning new
    # nodes", "Traffic routing on new nodes", "Traffic routing on old nodes", "Preparing nodes for removal", "Copying
    # shards to new nodes", "Terminating nodes", "Deleting older resources". A dynamic update has none of them.
    BLUE_GREEN_STAGE_KEYWORDS = ("new environment", "new nodes", "old nodes", "nodes for removal", "copying shards",
                                 "terminating nodes", "older resources")

    # CloudTrail events of the calls updating a domain, current and legacy (Elasticsearch) API: one LookupEvents
    # lookup each. Not UpdatePackage: its request names a package, not a domain (AssociatePackage applies it).
    CLOUDTRAIL_EVENT_SOURCE = "es.amazonaws.com"
    UPDATE_EVENT_NAMES = ("UpdateDomainConfig", "UpgradeDomain", "StartServiceSoftwareUpdate", "AssociatePackage",
                          "AssociatePackages", "UpdateElasticsearchDomainConfig", "UpgradeElasticsearchDomain",
                          "StartElasticsearchServiceSoftwareUpdate")
    UPGRADE_EVENT_NAMES = ("UpgradeDomain", "UpgradeElasticsearchDomain")
    # Max distance between the start times of two records of one update merged without a common change id.
    MATCH_TOLERANCE = datetime.timedelta(minutes=5)
    NO_CHANGE_ID_REASON = "no change id in CloudTrail event"
    NO_UPGRADE_END_REASON = ("GetUpgradeHistory has only the upgrade start time (its steps have no timestamps): the end "
                             "time is unknown")
    DEFAULT_UPDATES_LIMIT = 20
    MAX_REASON_CHARS = 300

    CLUSTER_CONFIG_SUMMARY_KEYS = ("InstanceType", "InstanceCount", "DedicatedMasterEnabled", "DedicatedMasterType",
                                   "DedicatedMasterCount", "ZoneAwarenessEnabled", "ZoneAwarenessConfig",
                                   "MultiAZWithStandbyEnabled", "WarmEnabled", "WarmType", "WarmCount",
                                   "ColdStorageOptions")
    DOMAIN_SUMMARY_KEYS = ("DomainName", "ARN", "EngineVersion", "Created", "Deleted", "Processing",
                           "UpgradeProcessing", "DomainProcessingStatus", "Endpoint", "Endpoints", "EndpointV2",
                           "ServiceSoftwareOptions", "ChangeProgressDetails")
    TIMING_KEYS = ("StartTime", "EndTime", "DurationSeconds", "DurationHuman", "InProgress", "Reason")

    # IP addresses listed per access policy summary of get_domain_config(summary=True); the count and hash cover all.
    SUMMARY_MAX_IPS = 50

    @staticmethod
    def now() -> datetime.datetime:
        """
        The current UTC time: the end of the durations of what is still running.
        """

        return datetime.datetime.now(datetime.timezone.utc)

    # ---- helpers ----

    canonical = staticmethod(summaries.canonical)

    @staticmethod
    def get_key(obj: Any, name: str) -> Any:
        """
        The value of a top-level key of a dict, ignoring case ("domainName" in CloudTrail, "DomainName" in boto3).
        """

        if isinstance(obj, dict):
            for key, value in obj.items():
                if isinstance(key, str) and key.lower() == name.lower():
                    return value
        return None

    @staticmethod
    def is_true(value: Any) -> bool:
        """
        A JSON boolean or "true".
        """

        return value is True or (isinstance(value, str) and value.lower() == "true")

    def take_sorted(self, items: Iterable[Any], limit: int,
                    key: Callable[[Any], Any]) -> tuple[list[Any], bool]:
        """
        Up to limit items, newest (highest key) first, of a short list: all the items (up to MAX_LIMIT) are read to
        sort them.

        :return: items, truncated
        """

        all_items, more = self.take(items, self.MAX_LIMIT)
        all_items.sort(key=key, reverse=True)
        return all_items[:limit], more or len(all_items) > limit

    @staticmethod
    def epoch_to_datetime(value: Any) -> datetime.datetime | None:
        """
        Epoch milliseconds (or seconds, for values too small to be milliseconds) as a UTC datetime.
        """

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return datetime.datetime.fromtimestamp(value / 1000 if value > 10 ** 11 else value, datetime.timezone.utc)

    # ---- durations ----

    @staticmethod
    def seconds_between(start: datetime.datetime | None, end: datetime.datetime | None) -> int | None:
        """
        Whole seconds from start to end, at least 0; None when a time is unknown.
        """

        if start is None or end is None:
            return None
        return max(0, int((end - start).total_seconds()))

    @staticmethod
    def human_duration(seconds: int) -> str:
        """
        5025 -> "1h 23m 45s", 65 -> "1m 05s", 90061 -> "1d 01h 01m 01s".
        """

        days, rest = divmod(seconds, 24 * 3600)
        hours, rest = divmod(rest, 3600)
        minutes, rest = divmod(rest, 60)
        if days:
            return f"{days}d {hours:02d}h {minutes:02d}m {rest:02d}s"
        if hours:
            return f"{hours}h {minutes:02d}m {rest:02d}s"
        if minutes:
            return f"{minutes}m {rest:02d}s"
        return f"{rest}s"

    def measure(self, start_time: datetime.datetime | None, end_time: datetime.datetime | None = None,
                running: bool | None = False, reason: str | None = None) -> dict[str, Any]:
        """
        A duration and the times it was computed from.

        :param start_time:
        :param end_time: ignored when running
        :param running: True - measured until now, None - unknown
        :param reason: why there is no duration when a time is unknown
        :return: StartTime, EndTime (now when running), DurationSeconds, DurationHuman, InProgress (running),
            Reason (None when measured)
        """

        if running and start_time is not None:
            end_time = self.now()
        seconds = self.seconds_between(start_time, end_time)
        if seconds is None:
            reason = reason or ("AWS returned no start time" if start_time is None else "AWS returned no end time")
            return {"StartTime": start_time, "EndTime": end_time, "DurationSeconds": None, "DurationHuman": None,
                    "InProgress": running, "Reason": reason}
        return {"StartTime": start_time, "EndTime": end_time, "DurationSeconds": seconds,
                "DurationHuman": self.human_duration(seconds), "InProgress": running, "Reason": None}

    def change_measure(self, progress: dict[str, Any]) -> dict[str, Any]:
        """
        The duration of a configuration change (DescribeDomainChangeProgress ChangeProgressStatus): until
        LastUpdatedTime when COMPLETED or FAILED, until now when PENDING or PROCESSING.
        """

        status = progress.get("Status")
        if status in self.CHANGE_RUNNING_STATUSES:
            return self.measure(progress.get("StartTime"), running=True)
        if status in self.CHANGE_FINISHED_STATUSES:
            return self.measure(progress.get("StartTime"), progress.get("LastUpdatedTime"))
        return self.measure(progress.get("StartTime"), running=None,
                            reason=f"Unknown change status {status!r}: no end time")

    def upgrade_measure(self, history: dict[str, Any]) -> dict[str, Any]:
        """
        The duration of an engine upgrade (GetUpgradeHistory item): known only while it runs (until now), AWS gives no
        end time.
        """

        running = history.get("UpgradeStatus") in self.UPGRADE_RUNNING_STATUSES
        return self.measure(history.get("StartTimestamp"), running=running, reason=self.NO_UPGRADE_END_REASON)

    def maintenance_measure(self, maintenance: dict[str, Any]) -> dict[str, Any]:
        """
        The duration of a maintenance action (ListDomainMaintenances item): CreatedAt until UpdatedAt when finished,
        until now when PENDING or IN_PROGRESS.
        """

        status = maintenance.get("Status")
        if status in self.MAINTENANCE_RUNNING_STATUSES:
            return self.measure(maintenance.get("CreatedAt"), running=True)
        if status in self.MAINTENANCE_FINISHED_STATUSES:
            return self.measure(maintenance.get("CreatedAt"), maintenance.get("UpdatedAt"))
        return self.measure(maintenance.get("CreatedAt"), running=None,
                            reason=f"Unknown maintenance status {status!r}: no end time")

    @classmethod
    def stage_timeline(cls, start_time: datetime.datetime | None,
                       stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        Change progress stages ordered by LastUpdated (those without one last) with ElapsedFromStartSeconds and
        SecondsSincePreviousStage (the first stage: since start_time). Approximate: AWS gives only the last update
        time of a stage, not its start.
        """

        ret = []
        previous = start_time
        for stage in sorted((stage for stage in stages if stage.get("LastUpdated")),
                            key=lambda stage: stage["LastUpdated"]):
            ret.append({**stage, "ElapsedFromStartSeconds": cls.seconds_between(start_time, stage["LastUpdated"]),
                        "SecondsSincePreviousStage": cls.seconds_between(previous, stage["LastUpdated"]),
                        "Approximate": True})
            previous = stage["LastUpdated"]
        return ret + [{**stage, "ElapsedFromStartSeconds": None, "SecondsSincePreviousStage": None,
                       "Approximate": True} for stage in stages if not stage.get("LastUpdated")]

    @classmethod
    def is_blue_green(cls, stages: list[dict[str, Any]] | None) -> bool | None:
        """
        The stage names show a blue/green deployment (BLUE_GREEN_STAGE_KEYWORDS). None - no stages to tell.
        """

        names = [" ".join(str(stage.get("Name") or "").lower().replace("_", " ").replace("-", " ").split())
                 for stage in stages or []]
        if not names:
            return None
        return any(keyword in name for name in names for keyword in cls.BLUE_GREEN_STAGE_KEYWORDS)

    # ---- redaction ----

    @classmethod
    def redact_json_text(cls, value: Any) -> Any:
        """
        A JSON text with the secret-named values redacted, unchanged when there are none; other text scrubbed.
        """

        if not isinstance(value, str):
            return cls.redact(value)
        try:
            parsed = json.loads(value)
        except ValueError:
            return cls.scrub_text(value)
        redacted = cls.redact(parsed)
        return value if redacted == parsed else json.dumps(redacted)

    @classmethod
    def redact_domain(cls, domain: dict[str, Any]) -> dict[str, Any]:
        """
        A DomainStatus or DomainConfig with secrets redacted (InspectionAPI.redact), the STRINGIFIED_JSON values of
        ModifyingProperties key by key. Describe responses carry no master user password; AccessPolicies (a JSON
        policy text) and AdvancedOptions are kept.
        """

        ret = cls.redact({key: value for key, value in domain.items() if key != "ModifyingProperties"})
        if "ModifyingProperties" in domain:
            ret["ModifyingProperties"] = []
            for modifying in domain["ModifyingProperties"] or []:
                values = {key: modifying[key] for key in ("ActiveValue", "PendingValue") if key in modifying}
                item = cls.redact({key: value for key, value in modifying.items() if key not in values})
                for key, value in values.items():
                    item[key] = cls.redact_json_text(value) if modifying.get("ValueType") == "STRINGIFIED_JSON" \
                        else cls.redact(value)
                ret["ModifyingProperties"].append(item)
        return ret

    # ---- domains ----

    @classmethod
    def domain_summary(cls, domain: dict[str, Any]) -> dict[str, Any]:
        """
        The DOMAIN_SUMMARY_KEYS of a DomainStatus and the CLUSTER_CONFIG_SUMMARY_KEYS of its ClusterConfig.
        """

        ret = {key: domain[key] for key in cls.DOMAIN_SUMMARY_KEYS if key in domain}
        cluster_config = domain.get("ClusterConfig") or {}
        ret["ClusterConfig"] = {key: cluster_config[key] for key in cls.CLUSTER_CONFIG_SUMMARY_KEYS
                                if key in cluster_config}
        return cls.redact(ret)

    def list_domains(self, name_contains: str = "", engine_type: str = "", limit: int | None = None,
                     region: str | Region | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Domains of the region by name, summarized (domain_summary). Only the listed names are described.

        :param name_contains: case-insensitive substring of the domain name
        :param engine_type: OpenSearch or Elasticsearch, empty - both
        :param limit:
        :param region:
        :return: summaries, truncated
        """

        region = self.get_region(region)
        request = {"EngineType": self.canonical(engine_type, self.ENGINE_TYPES, "engine_type")} if engine_type else {}
        names = sorted(info["DomainName"] for info in
                       self.aws_api.opensearch_client.yield_list_domain_names_raw(region, request)
                       if info.get("DomainName") and self.contains(info["DomainName"], name_contains))
        names, truncated = self.take(names, self.clamp_limit(limit))
        domains: list[dict[str, Any]] = []
        for batch in self.chunks(names, self.aws_api.opensearch_client.DESCRIBE_DOMAINS_MAX_NAMES):
            domains += self.aws_api.opensearch_client.describe_domains_raw(
                region, {"DomainNames": batch}).get("DomainStatusList", [])
        return [self.domain_summary(domain) for domain in sorted(domains, key=lambda domain: domain["DomainName"])], \
            truncated

    def describe_domain(self, domain_name: str, region: str | Region | None = None) -> dict[str, Any]:
        """
        DescribeDomain DomainStatus, secrets redacted (redact_domain).

        :raises AWSAPIError: ResourceNotFoundException
        """

        return self.redact_domain(self.aws_api.opensearch_client.describe_domain_raw(
            self.get_region(region), {"DomainName": domain_name})["DomainStatus"])

    def get_domain_config(self, domain_name: str, region: str | Region | None = None,
                          summary: bool = False) -> dict[str, Any]:
        """
        DescribeDomainConfig: every option with its Status (CreationDate, UpdateDate, UpdateVersion, State,
        PendingDeletion).

        :param summary: the access policy texts summarized (opensearch_inspection_summaries.summarize_domain_config,
            SUMMARY_MAX_IPS addresses listed): a long IP allow-list makes the full configuration tens of KB
        :return: {"DomainConfig": secrets redacted, "RecentlyUpdated": [{"Option": name, **Status}] by UpdateDate,
            newest first}
        :raises AWSAPIError: ResourceNotFoundException
        """

        config = self.redact_domain(self.aws_api.opensearch_client.describe_domain_config_raw(
            self.get_region(region), {"DomainName": domain_name})["DomainConfig"])
        if summary:
            config = summaries.summarize_domain_config(config, max_ips=self.SUMMARY_MAX_IPS)
        recently_updated = sorted(({"Option": name, **value["Status"]} for name, value in config.items()
                                   if isinstance(value, dict) and isinstance(value.get("Status"), dict)),
                                  key=lambda option: option.get("UpdateDate") or OLDEST, reverse=True)
        return {"DomainConfig": config, "RecentlyUpdated": recently_updated}

    def get_domain_health(self, domain_name: str, region: str | Region | None = None) -> dict[str, Any]:
        """
        DescribeDomainHealth: cluster health, domain state, AZ and node counts, shard counts, master node status, per
        AZ information. AWS returns the counts as strings.

        :raises AWSAPIError: ResourceNotFoundException
        """

        return self.redact(self.aws_api.opensearch_client.describe_domain_health_raw(
            self.get_region(region), {"DomainName": domain_name}))

    def list_domain_nodes(self, domain_name: str, limit: int | None = None,
                          region: str | Region | None = None) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
        """
        DescribeDomainNodes: id, type, AZ, instance type, status, storage of each node.

        :return: nodes, truncated, counts of all the nodes: {"Total", "NodeType": {type: count}, "NodeStatus",
            "AvailabilityZone"}
        :raises AWSAPIError: ResourceNotFoundException
        """

        nodes = self.redact(self.aws_api.opensearch_client.describe_domain_nodes_raw(
            self.get_region(region), {"DomainName": domain_name}).get("DomainNodesStatusList") or [])
        counts: dict[str, Any] = {"Total": len(nodes)}
        for field in ("NodeType", "NodeStatus", "AvailabilityZone"):
            counts[field] = dict(sorted(Counter(str(node.get(field)) for node in nodes).items()))
        items, truncated = self.take(nodes, self.clamp_limit(limit))
        return items, truncated, counts

    # ---- changes and upgrades ----

    def change_progress(self, progress: dict[str, Any] | None) -> dict[str, Any]:
        """
        A ChangeProgressStatus (secrets redacted) with its duration (change_measure), StageTimeline and BlueGreen.
        """

        if not progress:
            return {"ChangeId": None, **self.measure(None, reason="AWS returned no change progress"),
                    "StageTimeline": [], "BlueGreen": None}
        progress = self.redact(progress)
        stages = progress.get("ChangeProgressStages") or []
        return {**progress, **self.change_measure(progress),
                "StageTimeline": self.stage_timeline(progress.get("StartTime"), stages),
                "BlueGreen": self.is_blue_green(stages)}

    def get_change_progress(self, domain_name: str, change_id: str = "",
                            region: str | Region | None = None) -> dict[str, Any]:
        """
        DescribeDomainChangeProgress of a configuration change, see change_progress.

        :param domain_name:
        :param change_id: empty - the latest change
        :param region:
        :return:
        :raises AWSAPIError: ResourceNotFoundException
        """

        request = {"DomainName": domain_name}
        if change_id:
            request["ChangeId"] = change_id
        return self.change_progress(self.aws_api.opensearch_client.describe_domain_change_progress_raw(
            self.get_region(region), request).get("ChangeProgressStatus"))

    def get_upgrade_history(self, domain_name: str, limit: int | None = None,
                            region: str | Region | None = None) -> tuple[list[dict[str, Any]], bool,
                                                                         dict[str, Any] | None]:
        """
        Engine upgrades and upgrade eligibility checks (GetUpgradeHistory: the last 10), newest first, with their
        durations (upgrade_measure), and GetUpgradeStatus.

        :return: upgrades, truncated, the last upgrade's status (None - AWS has none)
        :raises AWSAPIError: ResourceNotFoundException
        """

        region = self.get_region(region)
        histories, truncated = self.take_sorted(
            self.aws_api.opensearch_client.yield_get_upgrade_history_raw(region, {"DomainName": domain_name}),
            self.clamp_limit(limit, self.DEFAULT_UPDATES_LIMIT),
            key=lambda history: history.get("StartTimestamp") or OLDEST)
        status = self.none_if_not_found(self.aws_api.opensearch_client.get_upgrade_status_raw, region,
                                        {"DomainName": domain_name})
        return ([{**self.redact(history), **self.upgrade_measure(history)} for history in histories], truncated,
                None if status is None else self.redact(status))

    # ---- update durations ----

    @staticmethod
    def update_item(source: str, **values: Any) -> dict[str, Any]:
        """
        An update record of get_update_durations, before its duration is measured.
        """

        item = {"ChangeId": None, "Source": source, "Sources": [source], "MatchedByTime": False, "EventName": None,
                "InitiatedBy": None, "Principal": None, "RequestedProperties": [], "TargetVersion": None,
                "StartTime": None, "EventTime": None, "EventId": None, "Upgrade": None}
        item.update(values)
        return item

    @classmethod
    def find_change_id(cls, response_elements: Any) -> str | None:
        """
        The change id of a CloudTrail event's response elements: changeProgressDetails.changeId at any depth, e.g.
        domainConfig.changeProgressDetails.changeId (UpdateDomainConfig) or changeProgressDetails.changeId
        (UpgradeDomain), any key case.
        """

        if isinstance(response_elements, list):
            return next((change_id for value in response_elements
                         if (change_id := cls.find_change_id(value))), None)
        if not isinstance(response_elements, dict):
            return None
        change_id = cls.get_key(cls.get_key(response_elements, "ChangeProgressDetails"), "ChangeId")
        if isinstance(change_id, str) and change_id:
            return change_id
        return cls.find_change_id(list(response_elements.values()))

    @classmethod
    def event_names_domain(cls, event: dict[str, Any], domain_name: str) -> bool:
        """
        A CloudTrail event (CloudtrailAPI.parse_event with bodies) of a call on the domain: its request parameter
        domainName, or a resource named after the domain when the request parameters are missing.
        """

        name = cls.get_key(event.get("request_parameters"), "DomainName")
        if name is not None:
            return name == domain_name
        return any(resource.get("name") == domain_name or str(resource.get("name")).endswith(f":domain/{domain_name}")
                   for resource in event.get("resources") or [])

    @classmethod
    def principal(cls, event: dict[str, Any]) -> str | None:
        """
        Who made a CloudTrail call: the user identity ARN, else the user name or type. Never the access key.
        """

        return cls.redact(event.get("user_arn") or event.get("username") or event.get("user_type"))

    def skip_reason(self, event: dict[str, Any]) -> str | None:
        """
        Why a CloudTrail call changed nothing: it failed, it was a dry run or an upgrade eligibility check. None - it
        started an update.
        """

        if event.get("error_code"):
            message = f"The call failed: {event['error_code']}: {event.get('error_message') or ''}"
            return self.redact(message.strip())[:self.MAX_REASON_CHARS]
        request = event.get("request_parameters")
        if self.is_true(self.get_key(request, "DryRun")):
            return "Dry run: nothing was changed"
        if self.is_true(self.get_key(request, "PerformCheckOnly")):
            return "Upgrade eligibility check only: nothing was changed"
        return None

    def cloudtrail_item(self, event: dict[str, Any]) -> dict[str, Any]:
        """
        An update record of a CloudTrail call: change id, principal, the requested properties (top-level request
        parameter names, never values), the target version of an upgrade.
        """

        request = event.get("request_parameters") if isinstance(event.get("request_parameters"), dict) else {}
        target_version = self.get_key(request, "TargetVersion") if event["event_name"] in self.UPGRADE_EVENT_NAMES \
            else None
        return self.update_item(
            "cloudtrail", ChangeId=self.find_change_id(event.get("response_elements")), EventName=event["event_name"],
            Principal=self.principal(event), TargetVersion=self.redact(target_version),
            RequestedProperties=sorted(key for key in request if isinstance(key, str) and key.lower() != "domainname"),
            StartTime=event["event_time"], EventTime=event["event_time"], EventId=event["event_id"])

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def lookup_update_events(self, domain_name: str, start_time: datetime.datetime, end_time: datetime.datetime,
                             limit: int, region: Region) -> tuple[list[dict[str, Any]], bool]:
        """
        The CloudTrail events (with bodies) of the UPDATE_EVENT_NAMES calls on the domain: one CloudtrailAPI lookup per
        event name, up to limit events each.

        :return: events newest first, complete (False - a limit stopped a lookup)
        """

        cloudtrail_api = CloudtrailAPI(CloudtrailAPIConfigurationPolicy(), self.environment_api)
        events: list[dict[str, Any]] = []
        complete = True
        for event_name in self.UPDATE_EVENT_NAMES:
            name_events, name_complete = cloudtrail_api.lookup_events(
                start_time, end_time, attributes={"EventName": event_name, "EventSource": self.CLOUDTRAIL_EVENT_SOURCE},
                limit=limit, region=region, include_bodies=True,
                predicate=lambda event: self.event_names_domain(event, domain_name))
            events += name_events
            complete = complete and name_complete
        return sorted(events, key=CloudtrailAPI.event_sort_key, reverse=True), complete

    def cloudtrail_update_items(self, domain_name: str, start_time: datetime.datetime, end_time: datetime.datetime,
                                limit: int, region: Region) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
        """
        The CloudTrail calls updating the domain (lookup_update_events).

        :return: update records newest first, calls that changed nothing newest first (EventName, EventTime,
            EventId, Principal, Reason), complete (False - a limit stopped a lookup)
        """

        events, complete = self.lookup_update_events(domain_name, start_time, end_time, limit, region)
        items, skipped = [], []
        for event in events:
            reason = self.skip_reason(event)
            if reason is None:
                items.append(self.cloudtrail_item(event))
            else:
                skipped.append({"EventName": event["event_name"], "EventTime": event["event_time"],
                                "EventId": event["event_id"], "Principal": self.principal(event), "Reason": reason})
        return items, skipped, complete

    def latest_change_item(self, domain: dict[str, Any]) -> dict[str, Any] | None:
        """
        The update record of the latest change of a DomainStatus (ChangeProgressDetails), None - no change. The
        only source of service-initiated changes: they have no CloudTrail event.
        """

        details = domain.get("ChangeProgressDetails") or {}
        if not details.get("ChangeId"):
            return None
        return self.update_item("describe_domain", ChangeId=details["ChangeId"], InitiatedBy=details.get("InitiatedBy"),
                                StartTime=details.get("StartTime"))

    def upgrade_history_items(self, domain_name: str, region: Region) -> list[dict[str, Any]]:
        """
        The update records of the GetUpgradeHistory upgrades (the last 10).
        """

        histories, _ = self.take(self.aws_api.opensearch_client.yield_get_upgrade_history_raw(
            region, {"DomainName": domain_name}), self.MAX_LIMIT)
        return [self.update_item("upgrade_history", StartTime=history.get("StartTimestamp"),
                                 Upgrade=self.redact(history)) for history in histories]

    @classmethod
    def closest(cls, time: datetime.datetime | None, items: list[dict[str, Any]]) -> dict[str, Any] | None:
        """
        The item whose StartTime is the closest to time, at most MATCH_TOLERANCE away; None - there is none.
        """

        if time is None:
            return None
        candidates = [item for item in items
                      if item["StartTime"] is not None and abs(item["StartTime"] - time) <= cls.MATCH_TOLERANCE]
        return min(candidates, key=lambda item: abs(item["StartTime"] - time), default=None)

    @staticmethod
    def item_sort_key(item: dict[str, Any]) -> datetime.datetime:
        """
        Sort key: the start time, unknown times the oldest.
        """

        return item["StartTime"] or OLDEST

    def merge_update_items(self, cloudtrail_items: list[dict[str, Any]], latest_change: dict[str, Any] | None,
                           upgrade_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        One record per update. CloudTrail calls returning the same change id: the oldest one (it started the change).
        The DescribeDomain latest change: merged into the call with its change id, else (unless service-initiated)
        into the closest call returning no change id (StartServiceSoftwareUpdate, AssociatePackage) within
        MATCH_TOLERANCE. GetUpgradeHistory upgrades: merged into the closest upgrade call (or customer latest change)
        within MATCH_TOLERANCE. MatchedByTime marks the merges by time.
        """

        items: list[dict[str, Any]] = []
        by_change_id: dict[str, dict[str, Any]] = {}
        for item in sorted(cloudtrail_items, key=self.item_sort_key):
            if item["ChangeId"] in by_change_id:
                continue
            if item["ChangeId"]:
                by_change_id[item["ChangeId"]] = item
            items.append(item)

        if latest_change is not None:
            host = by_change_id.get(latest_change["ChangeId"])
            if host is None and latest_change["InitiatedBy"] != "SERVICE":
                host = self.closest(latest_change["StartTime"], [item for item in items if not item["ChangeId"]])
                if host is not None:
                    host.update(ChangeId=latest_change["ChangeId"], MatchedByTime=True)
            if host is None:
                items.append(latest_change)
            else:
                host["InitiatedBy"] = latest_change["InitiatedBy"]
                host["Sources"].append("describe_domain")

        for upgrade_item in upgrade_items:
            host = self.closest(upgrade_item["StartTime"], [
                item for item in items if item["Upgrade"] is None and (
                    item["EventName"] in self.UPGRADE_EVENT_NAMES or
                    (item["Source"] == "describe_domain" and item["InitiatedBy"] != "SERVICE"))])
            if host is None:
                items.append(upgrade_item)
            else:
                host.update(Upgrade=upgrade_item["Upgrade"], MatchedByTime=True)
                host["Sources"].append("upgrade_history")
        return items

    def fetch_change_progress(self, domain_name: str, change_id: str | None,
                              region: Region) -> tuple[dict[str, Any] | None, str | None]:
        """
        The ChangeProgressStatus of a change id. A change AWS does not know (any more) or an invalid id is reported,
        not raised: the other updates are still listed.

        :return: ChangeProgressStatus (None - no change id or failed), the failure
        """

        if not change_id:
            return None, None
        try:
            return self.aws_api.opensearch_client.describe_domain_change_progress_raw(
                region, {"DomainName": domain_name, "ChangeId": change_id}).get("ChangeProgressStatus"), None
        except AWSAPIError as error_inst:
            if not error_inst.is_not_found and error_inst.category != AWSAPIError.INVALID_REQUEST:
                raise
            return None, f"DescribeDomainChangeProgress failed: {error_inst}"[:self.MAX_REASON_CHARS]

    def measure_update_item(self, item: dict[str, Any], domain_name: str, region: Region) -> dict[str, Any]:
        """
        An update record with its status and duration: from DescribeDomainChangeProgress when it has a change id,
        else from its upgrade (known only while running), else none and the reason.
        """

        progress, failure = self.fetch_change_progress(domain_name, item["ChangeId"], region)
        initiated_by = item["InitiatedBy"]
        if progress:
            details = self.change_progress(progress)
            initiated_by = details.get("InitiatedBy") or initiated_by
            status, timing = details.get("Status"), {key: details[key] for key in self.TIMING_KEYS}
            change = {"ConfigChangeStatus": details.get("ConfigChangeStatus"), "BlueGreen": details["BlueGreen"],
                      "CompletedProperties": details.get("CompletedProperties") or [],
                      "PendingProperties": details.get("PendingProperties") or []}
        else:
            upgrade = item["Upgrade"] if failure is None else None
            status = upgrade.get("UpgradeStatus") if upgrade else None
            timing = self.upgrade_measure(upgrade) if upgrade else \
                self.measure(item["StartTime"], running=None, reason=failure or self.NO_CHANGE_ID_REASON)
            change = {"ConfigChangeStatus": None, "BlueGreen": None, "CompletedProperties": [],
                      "PendingProperties": []}

        return {"ChangeId": item["ChangeId"], "Source": item["Source"], "Sources": item["Sources"],
                "MatchedByTime": item["MatchedByTime"], "EventName": item["EventName"], "InitiatedBy": initiated_by,
                "Principal": item["Principal"], "RequestedProperties": item["RequestedProperties"],
                "TargetVersion": item["TargetVersion"], "Status": status, **timing, **change,
                "EventTime": item["EventTime"], "EventId": item["EventId"], "Upgrade": item["Upgrade"]}

    def get_update_durations(self, domain_name: str, start_time: datetime.datetime, end_time: datetime.datetime,
                             include_service_initiated: bool = True, limit: int | None = None,
                             region: str | Region | None = None) -> dict[str, Any]:
        """
        The updates of the domain started in the window, newest first: configuration changes, engine upgrades, service
        software updates, package associations - start, end, duration, status, what changed, who started it.
        Sources: CloudTrail calls (UPDATE_EVENT_NAMES, the last 90 days) joined to DescribeDomainChangeProgress by
        change id; the DescribeDomain latest change (service-initiated changes have no CloudTrail event, and only the
        latest one is visible); GetUpgradeHistory (the last 10 upgrades). See merge_update_items.

        :param domain_name:
        :param start_time: window start; CloudTrail is looked up from 90 days ago at most (CloudtrailWindowClamped)
        :param end_time: window end
        :param include_service_initiated: False - drop the changes AWS started (InitiatedBy SERVICE)
        :param limit: max items, default DEFAULT_UPDATES_LIMIT
        :param region:
        :return: DomainName, Region, DomainProcessingStatus, Processing, UpgradeProcessing, Window,
            CloudtrailWindow (None - not looked up), CloudtrailWindowClamped, Items (see measure_update_item),
            Truncated, SkippedEvents (calls that changed nothing: failed, dry runs, eligibility checks), Notes
        :raises AWSAPIError: ResourceNotFoundException
        """

        if start_time >= end_time:
            raise ValueError(f"start_time {start_time.isoformat()} must be before end_time {end_time.isoformat()}")
        region = self.get_region(region)
        limit = self.clamp_limit(limit, self.DEFAULT_UPDATES_LIMIT)
        domain = self.aws_api.opensearch_client.describe_domain_raw(region, {"DomainName": domain_name})["DomainStatus"]

        notes = []
        cloudtrail_start = max(start_time, self.now() - CloudTrailClient.MAX_LOOKBACK)
        cloudtrail_items, skipped, complete = [], [], True
        if cloudtrail_start < end_time:
            cloudtrail_items, skipped, complete = self.cloudtrail_update_items(domain_name, cloudtrail_start, end_time,
                                                                               limit, region)
        if cloudtrail_start > start_time:
            notes.append(f"CloudTrail keeps 90 days of events: calls before {cloudtrail_start.isoformat()} were not "
                         "looked up. Older updates come only from DescribeDomain (the latest change) and "
                         "GetUpgradeHistory (the last 10 upgrades), without who started them.")

        items = [item for item in self.merge_update_items(cloudtrail_items, self.latest_change_item(domain),
                                                          self.upgrade_history_items(domain_name, region))
                 if (item["StartTime"] is None or start_time <= item["StartTime"] <= end_time)
                 and (include_service_initiated or item["InitiatedBy"] != "SERVICE")]
        items.sort(key=self.item_sort_key, reverse=True)
        truncated = not complete or len(items) > limit
        items = [self.measure_update_item(item, domain_name, region) for item in items[:limit]]
        items = sorted((item for item in items if include_service_initiated or item["InitiatedBy"] != "SERVICE"),
                       key=self.item_sort_key, reverse=True)

        return {"DomainName": domain_name, "Region": region.region_mark,
                "DomainProcessingStatus": domain.get("DomainProcessingStatus"), "Processing": domain.get("Processing"),
                "UpgradeProcessing": domain.get("UpgradeProcessing"),
                "Window": {"StartTime": start_time, "EndTime": end_time},
                "CloudtrailWindow": {"StartTime": cloudtrail_start, "EndTime": end_time}
                if cloudtrail_start < end_time else None,
                "CloudtrailWindowClamped": cloudtrail_start > start_time, "Items": items, "Truncated": truncated,
                "SkippedEvents": skipped[:limit], "Notes": notes}

    # ---- maintenance, scheduled actions, dry runs, versions, Auto-Tune ----

    def list_scheduled_actions(self, domain_name: str, limit: int | None = None,
                               region: str | Region | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        ListScheduledActions: service software updates and Auto-Tune actions, past and upcoming, the latest
        ScheduledTime first, with ScheduledTimeIso (ScheduledTime is epoch milliseconds).

        :return: actions, truncated
        :raises AWSAPIError: ResourceNotFoundException
        """

        actions, truncated = self.take_sorted(self.aws_api.opensearch_client.yield_list_scheduled_actions_raw(
            self.get_region(region), {"DomainName": domain_name}), self.clamp_limit(limit),
            key=lambda action: action.get("ScheduledTime") or 0)
        return [{**self.redact(action), "ScheduledTimeIso": self.epoch_to_datetime(action.get("ScheduledTime"))}
                for action in actions], truncated

    def list_domain_maintenances(self, domain_name: str, action: str = "", status: str = "",
                                 limit: int | None = None,
                                 region: str | Region | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        ListDomainMaintenances: node reboots, search and Dashboards process restarts, newest first, with their
        durations (maintenance_measure).

        :param domain_name:
        :param action: one of MAINTENANCE_ACTIONS, empty - all
        :param status: one of MAINTENANCE_STATUSES, empty - all
        :param limit:
        :param region:
        :return: maintenances, truncated
        :raises AWSAPIError: ResourceNotFoundException
        """

        request = {"DomainName": domain_name}
        if action:
            request["Action"] = self.canonical(action, self.MAINTENANCE_ACTIONS, "action")
        if status:
            request["Status"] = self.canonical(status, self.MAINTENANCE_STATUSES, "status")
        maintenances, truncated = self.take_sorted(self.aws_api.opensearch_client.yield_list_domain_maintenances_raw(
            self.get_region(region), request), self.clamp_limit(limit),
            key=lambda maintenance: maintenance.get("CreatedAt") or OLDEST)
        return [{**self.redact(maintenance), **self.maintenance_measure(maintenance)}
                for maintenance in maintenances], truncated

    def get_domain_maintenance_status(self, domain_name: str, maintenance_id: str,
                                      region: str | Region | None = None) -> dict[str, Any]:
        """
        GetDomainMaintenanceStatus with its duration (maintenance_measure).

        :raises AWSAPIError: ResourceNotFoundException
        """

        maintenance = self.aws_api.opensearch_client.get_domain_maintenance_status_raw(
            self.get_region(region), {"DomainName": domain_name, "MaintenanceId": maintenance_id})
        return {"MaintenanceId": maintenance_id, **self.redact(maintenance), **self.maintenance_measure(maintenance)}

    def get_dry_run_progress(self, domain_name: str, dry_run_id: str = "", load_dry_run_config: bool = False,
                             region: str | Region | None = None) -> dict[str, Any]:
        """
        DescribeDryRunProgress of a planned change (UpdateDomainConfig with DryRun) with BlueGreen from
        DryRunResults.DeploymentType (None - Undetermined or unknown).

        :param domain_name:
        :param dry_run_id: empty - the latest dry run
        :param load_dry_run_config: also DryRunConfig, the domain as the change would make it
        :param region:
        :return:
        :raises AWSAPIError: ResourceNotFoundException
        """

        request: dict[str, Any] = {"DomainName": domain_name}
        if dry_run_id:
            request["DryRunId"] = dry_run_id
        if load_dry_run_config:
            request["LoadDryRunConfig"] = True
        response = dict(self.aws_api.opensearch_client.describe_dry_run_progress_raw(self.get_region(region), request))
        config = response.pop("DryRunConfig", None)
        ret = self.redact(response)
        if config is not None:
            ret["DryRunConfig"] = self.redact_domain(config)
        ret["BlueGreen"] = self.DEPLOYMENT_TYPE_BLUE_GREEN.get((ret.get("DryRunResults") or {}).get("DeploymentType"))
        return ret

    def list_versions(self, limit: int | None = None,
                      region: str | Region | None = None) -> tuple[list[str], bool]:
        """
        ListVersions: the OpenSearch and Elasticsearch versions the region supports, e.g. "OpenSearch_2.11".

        :return: versions, truncated
        """

        return self.take(self.aws_api.opensearch_client.yield_list_versions_raw(self.get_region(region)),
                         self.clamp_limit(limit))

    def get_compatible_versions(self, domain_name: str = "",
                                region: str | Region | None = None) -> list[dict[str, Any]]:
        """
        GetCompatibleVersions: the versions each version can be upgraded to.

        :param domain_name: empty - every source version, else the domain's version only
        :param region:
        :return: [{"SourceVersion", "TargetVersions"}]
        :raises AWSAPIError: ResourceNotFoundException
        """

        request = {"DomainName": domain_name} if domain_name else {}
        return self.aws_api.opensearch_client.get_compatible_versions_raw(
            self.get_region(region), request).get("CompatibleVersions", [])

    def list_domain_packages(self, domain_name: str, limit: int | None = None,
                             region: str | Region | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        ListPackagesForDomain: the packages associated with a domain (dictionaries, plugins, licenses,
        configurations) with their association status and errors, in AWS order.

        :return: packages, truncated
        :raises AWSAPIError: ResourceNotFoundException
        """

        return self.take((self.redact(package) for package in self.aws_api.opensearch_client
                          .yield_list_packages_for_domain_raw(self.get_region(region), {"DomainName": domain_name})),
                         self.clamp_limit(limit))

    # ---- metrics ----

    def get_domain_metrics(self, domain_name: str, start_time: datetime.datetime, end_time: datetime.datetime, *,
                           presets: Iterable[str] = ("health",), metrics: Iterable[str] = (), period: int = 300,
                           client_id: str = "", include_datapoints: bool = False,
                           region: str | Region | None = None) -> dict[str, Any]:
        """
        CloudWatch AWS/ES metrics of a domain over a fixed window (opensearch_inspection_summaries.align_window), one
        GetMetricData request: summary statistics per metric (MonitoringInspectionAPI.datapoints_summary).

        :param presets: opensearch_inspection_summaries.METRIC_PRESETS names
        :param metrics: extra metrics, "MetricName" or "MetricName:Statistic"
        :param client_id: the domain's account id (the ClientId dimension), empty - from the DescribeDomain ARN
        :param include_datapoints: also the Timestamps and Values of every metric
        :return: {"DomainName", "ClientId", "Namespace", "Window": {"StartTime", "EndTime", "PeriodSeconds"},
            "Metrics": [{"Preset", "MetricName", "Stat", "StatusCode", **summary}], "NoData": metric names without
            datapoints, "Messages", "Truncated"}
        :raises AWSAPIError: ResourceNotFoundException (DescribeDomain)
        """

        region = self.get_region(region)
        specs = summaries.metric_specs(presets, metrics)
        start, end = summaries.align_window(start_time, end_time, period)
        if not client_id:
            client_id = self.aws_api.opensearch_client.describe_domain_raw(
                region, {"DomainName": domain_name})["DomainStatus"]["ARN"].split(":")[4]
        data = MonitoringInspectionAPI(self.environment_api).get_metrics_data(
            summaries.metric_queries(specs, {"DomainName": domain_name, "ClientId": client_id}, period),
            start_time=start, end_time=end, region=region)
        rows = summaries.metric_rows(specs, data["Results"], include_datapoints=include_datapoints)
        return {"DomainName": domain_name, "ClientId": client_id, "Namespace": summaries.METRIC_NAMESPACE,
                "Window": {"StartTime": start, "EndTime": end, "PeriodSeconds": period}, "Metrics": rows,
                "NoData": [row["MetricName"] for row in rows if not row["Datapoints"]], "Messages": data["Messages"],
                "Truncated": data["Truncated"]}

    def list_domain_auto_tunes(self, domain_name: str, limit: int | None = None,
                               region: str | Region | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        DescribeDomainAutoTunes: scheduled Auto-Tune actions (JVM heap and young generation tuning), the latest date
        first.

        :return: Auto-Tunes, truncated
        :raises AWSAPIError: ResourceNotFoundException
        """

        auto_tunes, truncated = self.take_sorted(self.aws_api.opensearch_client.yield_describe_domain_auto_tunes_raw(
            self.get_region(region), {"DomainName": domain_name}), self.clamp_limit(limit),
            key=lambda auto_tune: (((auto_tune.get("AutoTuneDetails") or {}).get("ScheduledAutoTuneDetails") or {})
                                   .get("Date") or OLDEST))
        return [self.redact(auto_tune) for auto_tune in auto_tunes], truncated
