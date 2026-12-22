"""
MCP tools of horey.infrastructure_api OpenSearchInspectionAPI: Amazon OpenSearch Service domains through the AWS control
plane - status, configuration, configuration changes and how long they took, engine upgrades, health, nodes,
maintenance, scheduled actions, dry runs, versions, Auto-Tune. Never the cluster REST API (indices, documents,
search): those are the opensearch_api_* tools.
"""

from typing import Any

from horey.infrastructure_api.mcp_tools.aws_format import page, snake_case, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.mcp_tools.cloudwatch_api_mcp_tools import parse_time
from horey.infrastructure_api.opensearch_inspection_api import OpenSearchInspectionAPI


def domain_config_result(config: dict[str, Any]) -> dict[str, Any]:
    """
    DescribeDomainConfig DomainConfig in snake_case: each option {"options", "status"} (the generic formatting keeps
    the keys under "Options" as they are).
    """

    ret: dict[str, Any] = {}
    for name, value in config.items():
        if isinstance(value, dict) and set(value) == {"Options", "Status"}:
            ret[snake_case(name)] = {"options": to_snake(value["Options"]), "status": to_snake(value["Status"])}
        else:
            ret[snake_case(name)] = to_snake(value)
    return ret


class OpenSearchInspectionAPIMCPTools(BaseMCPTools):
    """
    OpenSearchInspectionAPI tools.
    """

    def opensearch(self, configuration_name: str | None) -> OpenSearchInspectionAPI:
        """
        OpenSearchInspectionAPI of the configuration environment.
        """

        return OpenSearchInspectionAPI(self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def opensearch_list_domains(name_contains: str = "", engine_type: str = "", limit: int = 50, region: str = "",
                                    configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the Amazon OpenSearch Service domains of a region (AWS control plane): name, ARN, engine version,
            created/deleted, processing and upgrade_processing flags, domain_processing_status (Active, Modifying,
            UpgradingEngineVersion, UpdatingServiceSoftware, Isolated...), endpoint/endpoints/endpoint_v2,
            cluster_config summary (instance type and count, dedicated master type and count, zone awareness, warm,
            cold storage), service_software_options (current/new version, update_status, update_available,
            automated_update_date), change_progress_details (the latest change: change_id, config_change_status,
            initiated_by, start_time, last_updated_time). Use it to find a domain name for the other opensearch_*
            tools; the opensearch_api_* tools are the cluster REST API (indices, search), not domains.
            name_contains: case-insensitive substring. engine_type: OpenSearch or Elasticsearch, empty - both.
            region: default the environment region - a domain often lives in another region (e.g. one domain shared
            by several environments): pass it. limit: 1-500; truncated: more exist.
            """
            api = self.opensearch(configuration_name)
            domains, truncated = api.list_domains(name_contains=name_contains, engine_type=engine_type, limit=limit,
                                                  region=region)
            return page(to_snake(domains), truncated, region=api.get_region(region).region_mark)

        @self.registry.tool(read_only=True)
        def opensearch_describe_domain(domain_name: str, region: str = "",
                                       configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe an Amazon OpenSearch Service domain (AWS control plane DescribeDomain): the full domain status -
            engine version, endpoints, processing flags and domain_processing_status, change_progress_details (the
            latest change), modifying_properties (what is changing right now: name, active and pending value),
            service_software_options, software_update_options, off_peak_window_options, auto_tune_options,
            cluster_config, ebs_options, vpc_options, encryption, advanced_security_options (never a password),
            access_policies (the JSON policy text) and advanced_options as AWS returns them.
            For how long changes took use opensearch_get_update_durations; for indices and search the
            opensearch_api_* tools. region: default the environment region - pass the domain's region.
            """
            return to_snake(self.opensearch(configuration_name).describe_domain(domain_name, region=region))

        @self.registry.tool(read_only=True)
        def opensearch_get_change_progress(domain_name: str, change_id: str = "", region: str = "",
                                           configuration_name: str | None = None) -> dict[str, Any]:
            """
            Progress and duration of one configuration change of an OpenSearch Service domain
            (DescribeDomainChangeProgress): change_id, status (PENDING, PROCESSING, COMPLETED, FAILED), config_change_status,
            initiated_by (CUSTOMER or SERVICE), start_time, last_updated_time, total_number_of_stages,
            completed_properties, pending_properties, change_progress_stages (name, status, description,
            last_updated). Computed: duration_seconds and duration_human (e.g. "1h 23m 05s") from start_time to
            end_time - last_updated_time when COMPLETED or FAILED, now when still running (in_progress: true);
            null with reason when AWS gives no time. stage_timeline: the stages by last_updated with
            elapsed_from_start_seconds and seconds_since_previous_stage, approximate (AWS gives only each stage's
            last update time). blue_green: true when the stage names show a blue/green deployment (new nodes, shards
            copied, old nodes removed), null without stages. change_id: empty - the latest change; change ids come
            from opensearch_get_update_durations or opensearch_describe_domain. region: default the environment
            region - pass the domain's region.
            """
            return to_snake(self.opensearch(configuration_name).get_change_progress(domain_name, change_id=change_id,
                                                                                   region=region))

        @self.registry.tool(read_only=True)
        def opensearch_get_upgrade_history(domain_name: str, limit: int = 20, region: str = "",
                                           configuration_name: str | None = None) -> dict[str, Any]:
            """
            Engine version upgrades and upgrade eligibility checks of an OpenSearch Service domain (GetUpgradeHistory:
            AWS keeps the last 10), newest first: upgrade_name, start_timestamp, upgrade_status (IN_PROGRESS,
            SUCCEEDED, SUCCEEDED_WITH_ISSUES, FAILED), steps_list (upgrade_step PRE_UPGRADE_CHECK / SNAPSHOT /
            UPGRADE, upgrade_step_status, issues, progress_percent). AWS gives no end time and no step times: a
            finished upgrade has duration_seconds null and a reason; a running one is measured until now
            (in_progress: true). current_upgrade_status: the last upgrade or check (GetUpgradeStatus), null when AWS
            has none. For how long an upgrade took use opensearch_get_update_durations (it joins the UpgradeDomain
            call to its change progress). Engine upgrades only: configuration changes are
            opensearch_get_change_progress. region: default the environment region - pass the domain's region.
            limit: 1-500; truncated: more exist.
            """
            upgrades, truncated, status = self.opensearch(configuration_name).get_upgrade_history(
                domain_name, limit=limit, region=region)
            return page(to_snake(upgrades), truncated, current_upgrade_status=to_snake(status))

        @self.registry.tool(read_only=True)
        def opensearch_get_update_durations(domain_name: str, start_time: str = "30d", end_time: str = "",
                                            include_service_initiated: bool = True, limit: int = 20,
                                            region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            Answer "how long did the last update of OpenSearch domain X take, what changed, who started it, is it
            finished?" in one call: every update of the domain started between start_time and end_time, newest first
            - configuration changes (UpdateDomainConfig), engine upgrades (UpgradeDomain), service software updates,
            package associations, and changes AWS started itself.
            Per item: change_id, event_name (the API call, null for AWS-started changes), initiated_by (CUSTOMER /
            SERVICE), principal (the caller's IAM ARN), requested_properties (the changed option names, never
            values), target_version (upgrades), status, start_time, end_time, duration_seconds, duration_human
            (e.g. "1h 23m 05s"), in_progress (true - still running, measured until now; null - unknown), reason (why
            duration_seconds is null), blue_green, completed_properties / pending_properties, source (cloudtrail,
            describe_domain or upgrade_history) and sources, matched_by_time (records of one update without a common
            change id merged by start times within 5 minutes), event_id (cloudtrail_get_event(event_id, region=...)
            shows the full redacted request), upgrade (the upgrade history entry).
            Top level: domain_name, region, domain_processing_status / processing (the domain now), window,
            cloudtrail_window, cloudtrail_window_clamped, skipped_events (calls that changed nothing: failed, dry runs,
            upgrade eligibility checks), notes, truncated.
            How: CloudTrail calls on the domain joined to DescribeDomainChangeProgress by change id, plus the latest
            change of DescribeDomain and GetUpgradeHistory. Known gaps: CloudTrail keeps 90 days (start_time is clamped
            and flagged) and shows calls 5-15 minutes late; AWS-started changes are visible only while they are the
            domain's latest change (see opensearch_list_scheduled_actions for service software updates); a call
            returning no change id (StartServiceSoftwareUpdate, AssociatePackage) has no duration unless it matches
            the latest change; EventBridge "Amazon OpenSearch Service" notifications cannot be read back (no AWS
            API). start_time / end_time: a duration before now ("30d", "12h") or ISO 8601; end_time empty - now.
            include_service_initiated: false - only customer changes. region: default the environment region - a
            domain often lives in another region (e.g. one shared domain per environment level): pass it.
            limit: 1-500; truncated: more updates exist.
            """
            api = self.opensearch(configuration_name)
            now = api.now()
            result = api.get_update_durations(domain_name, parse_time(start_time, now=now),
                                              parse_time(end_time, now=now),
                                              include_service_initiated=include_service_initiated, limit=limit,
                                              region=region)
            items, truncated = result.pop("Items"), result.pop("Truncated")
            return {**to_snake(result), **page(to_snake(items), truncated)}

        @self.registry.tool(read_only=True)
        def opensearch_describe_domain_config(domain_name: str, summary: bool = True, region: str = "",
                                              configuration_name: str | None = None) -> dict[str, Any]:
            """
            Configuration of an OpenSearch Service domain with when each setting last changed
            (DescribeDomainConfig): domain_config - per option (engine_version, cluster_config, ebs_options,
            access_policies, advanced_options, advanced_security_options, vpc_options...) its options and status
            (creation_date, update_date, update_version, state Active / Processing / RequiresIndexDocuments,
            pending_deletion); recently_updated - the options by update_date, newest first ("what changed last?").
            summary: true (default) - the access policy (also an access policy change in modifying_properties) as
            statement_count, principals, ip_allow_list (the sorted aws:SourceIp values of the Allow statements, the
            first 50: ip_allow_list_truncated), ip_allow_list_count, ip_allow_list_sha256 (of the whole sorted list)
            and sha256 (equal policies, equal hashes): a long IP allow-list makes the full text tens of KB; false - the
            policy text as AWS returns it. region: default the environment region - pass the domain's region.
            """
            result = self.opensearch(configuration_name).get_domain_config(domain_name, region=region, summary=summary)
            return {"domain_config": domain_config_result(result["DomainConfig"]),
                    "recently_updated": [{**to_snake(option), "option": snake_case(option["Option"])}
                                         for option in result["RecentlyUpdated"]]}

        @self.registry.tool(read_only=True)
        def opensearch_list_domain_packages(domain_name: str, limit: int = 50, region: str = "",
                                            configuration_name: str | None = None) -> dict[str, Any]:
            """
            Packages associated with an OpenSearch Service domain (ListPackagesForDomain): package_id, package_name,
            package_type (TXT-DICTIONARY, ZIP-PLUGIN, PACKAGE-LICENSE, PACKAGE-CONFIG), package_version,
            domain_package_status (ASSOCIATING, ASSOCIATION_FAILED, ACTIVE, DISSOCIATING, DISSOCIATION_FAILED),
            last_updated, reference_path, error_details. An engine upgrade needs every plugin package compatible with
            the target version. region: default the environment region - pass the domain's region. limit: 1-500;
            truncated: more exist.
            """
            packages, truncated = self.opensearch(configuration_name).list_domain_packages(domain_name, limit=limit,
                                                                                           region=region)
            return page(to_snake(packages), truncated)

        @self.registry.tool(read_only=True)
        def opensearch_get_domain_metrics(domain_name: str, presets: list[str] | None = None,
                                          metrics: list[str] | None = None, window: str = "1h", end_time: str = "",
                                          period: int = 300, include_datapoints: bool = False, client_id: str = "",
                                          region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            CloudWatch metrics of an OpenSearch Service domain (namespace AWS/ES, dimensions DomainName and ClientId -
            the account id, from the domain ARN when client_id is empty) over a fixed window, one GetMetricData call:
            per metric preset, metric_name, stat, status_code and summary statistics of its per-period values -
            datapoints, minimum, maximum, average, last, first_timestamp, last_timestamp. no_data: the metrics
            without datapoints (not published by the domain, or a wrong dimension). Presets (default ["health"]):
            health - ClusterStatus.green (Minimum), ClusterStatus.yellow / ClusterStatus.red (Maximum), Nodes
            (Minimum), Shards.unassigned, ClusterIndexWritesBlocked, AutomatedSnapshotFailure (Maximum); resources -
            CPUUtilization, JVMMemoryPressure, OldGenJVMMemoryPressure, SysMemoryUtilization (Maximum),
            FreeStorageSpace (Minimum, MiB); traffic - SearchRate, IndexingRate, SearchLatency, IndexingLatency
            (Average), ThreadpoolSearchRejected, ThreadpoolWriteRejected, 4xx, 5xx (Sum); alerting - AlertingDegraded,
            AlertingNodesNotOnSchedule, AlertingIndexStatus.red (Maximum), AlertingScheduledJobEnabled (Minimum).
            metrics: extra metrics "MetricName" (Average) or "MetricName:Statistic" (Average, Sum, Minimum, Maximum,
            SampleCount, or a percentile such as p99). window: the length before end_time ("1h", "24h", "7d") in whole
            periods; end_time: ISO 8601 or a duration before now, empty - now, aligned down to the period (seconds,
            multiple of 60): equal windows cover equal periods, so two runs (e.g. before and after an upgrade)
            compare. include_datapoints: also timestamps and values. region: default the environment region - pass
            the domain's region.
            """
            api = self.opensearch(configuration_name)
            end = parse_time(end_time) if end_time else parse_time("now")
            result = api.get_domain_metrics(domain_name, parse_time(window, now=end), end,
                                            presets=presets if presets is not None else ("health",),
                                            metrics=metrics or (), period=period, client_id=client_id,
                                            include_datapoints=include_datapoints, region=region)
            return to_snake(result)

        @self.registry.tool(read_only=True)
        def opensearch_describe_domain_health(domain_name: str, region: str = "",
                                              configuration_name: str | None = None) -> dict[str, Any]:
            """
            Health of an OpenSearch Service domain (DescribeDomainHealth): cluster_health (Green, Yellow, Red,
            NotAvailable), domain_state (Active, Processing, NotAvailable), availability zone counts (active,
            standby), master_eligible_node_count, data_node_count, warm_node_count, master_node (Available /
            UnAvailable), total_shards, total_un_assigned_shards and per-AZ environment_information. AWS returns the
            counts as strings. Cluster internals (indices, shard allocation reasons) are the opensearch_api_* tools.
            region: default the environment region - pass the domain's region.
            """
            return to_snake(self.opensearch(configuration_name).get_domain_health(domain_name, region=region))

        @self.registry.tool(read_only=True)
        def opensearch_describe_domain_nodes(domain_name: str, limit: int = 50, region: str = "",
                                             configuration_name: str | None = None) -> dict[str, Any]:
            """
            Nodes of an OpenSearch Service domain (DescribeDomainNodes): node_id, node_type (Data, Master, Warm,
            Ultrawarm), availability_zone, instance_type, node_status (Active, StandBy, NotAvailable), storage type,
            volume type and size. During a blue/green change it lists the old and the new nodes. node_counts: total
            and counts by type, status and AZ over all the nodes. region: default the environment region - pass the
            domain's region. limit: 1-500; truncated: more nodes exist.
            """
            nodes, truncated, counts = self.opensearch(configuration_name).list_domain_nodes(domain_name, limit=limit,
                                                                                             region=region)
            return page(to_snake(nodes), truncated, node_counts=to_snake(counts))

        @self.registry.tool(read_only=True)
        def opensearch_list_scheduled_actions(domain_name: str, limit: int = 50, region: str = "",
                                              configuration_name: str | None = None) -> dict[str, Any]:
            """
            Scheduled actions of an OpenSearch Service domain (ListScheduledActions): service software updates and
            Auto-Tune actions, past and upcoming - id, type, severity, scheduled_time (epoch milliseconds) and
            scheduled_time_iso, scheduled_by (CUSTOMER / SYSTEM), status, mandatory, cancellable, description.
            Explains updates "nobody started". Latest scheduled time first. region: default the environment region -
            pass the domain's region. limit: 1-500; truncated: more exist.
            """
            actions, truncated = self.opensearch(configuration_name).list_scheduled_actions(domain_name, limit=limit,
                                                                                            region=region)
            return page(to_snake(actions), truncated)

        @self.registry.tool(read_only=True)
        def opensearch_list_domain_maintenances(domain_name: str, action: str = "", status: str = "",
                                                limit: int = 50, region: str = "",
                                                configuration_name: str | None = None) -> dict[str, Any]:
            """
            Maintenance actions of an OpenSearch Service domain (ListDomainMaintenances), newest first:
            maintenance_id, action (REBOOT_NODE, RESTART_SEARCH_PROCESS, RESTART_DASHBOARD), node_id, status
            (PENDING, IN_PROGRESS, COMPLETED, FAILED, TIMED_OUT), status_message, created_at, updated_at, and the
            duration (start_time, end_time, duration_seconds, duration_human; running ones until now with
            in_progress: true). action / status: filters, empty - all. region: default the environment region - pass
            the domain's region. limit: 1-500; truncated: more exist.
            """
            maintenances, truncated = self.opensearch(configuration_name).list_domain_maintenances(
                domain_name, action=action, status=status, limit=limit, region=region)
            return page(to_snake(maintenances), truncated)

        @self.registry.tool(read_only=True)
        def opensearch_get_domain_maintenance_status(domain_name: str, maintenance_id: str, region: str = "",
                                                     configuration_name: str | None = None) -> dict[str, Any]:
            """
            One maintenance action of an OpenSearch Service domain (GetDomainMaintenanceStatus): action, node_id,
            status, status_message, created_at, updated_at and its duration (start_time, end_time, duration_seconds,
            duration_human, in_progress). maintenance_id: from opensearch_list_domain_maintenances. region: default
            the environment region - pass the domain's region.
            """
            return to_snake(self.opensearch(configuration_name).get_domain_maintenance_status(
                domain_name, maintenance_id, region=region))

        @self.registry.tool(read_only=True)
        def opensearch_get_dry_run_progress(domain_name: str, dry_run_id: str = "", load_dry_run_config: bool = False,
                                            region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            Result of a dry run of a planned OpenSearch Service domain change (DescribeDryRunProgress): whether
            the change would need a blue/green deployment - dry_run_results.deployment_type (Blue/Green,
            DynamicUpdate, Undetermined, None) and blue_green (true / false, null - undetermined), message,
            dry_run_progress_status (status, creation and update dates, validation_failures).
            load_dry_run_config: also dry_run_config, the domain status the change would produce. dry_run_id: empty
            - the latest dry run. Nothing is started: dry runs are created by UpdateDomainConfig with DryRun, which
            this tool never calls. region: default the environment region - pass the domain's region.
            """
            return to_snake(self.opensearch(configuration_name).get_dry_run_progress(
                domain_name, dry_run_id=dry_run_id, load_dry_run_config=load_dry_run_config, region=region))

        @self.registry.tool(read_only=True)
        def opensearch_list_versions(limit: int = 50, region: str = "",
                                     configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the OpenSearch and Elasticsearch engine versions Amazon OpenSearch Service supports in a region
            (ListVersions), e.g. "OpenSearch_2.11", "Elasticsearch_7.10". For the versions a domain can upgrade to use
            opensearch_get_compatible_versions. region: default the environment region. limit: 1-500; truncated:
            more exist.
            """
            versions, truncated = self.opensearch(configuration_name).list_versions(limit=limit, region=region)
            return page(versions, truncated)

        @self.registry.tool(read_only=True)
        def opensearch_get_compatible_versions(domain_name: str = "", region: str = "",
                                               configuration_name: str | None = None) -> dict[str, Any]:
            """
            The engine versions an OpenSearch Service domain can be upgraded to (GetCompatibleVersions):
            compatible_versions [{source_version, target_versions}] - the upgrade path from the current version.
            domain_name: empty - the targets of every source version. region: default the environment region - pass
            the domain's region.
            """
            return {"compatible_versions": to_snake(self.opensearch(configuration_name).get_compatible_versions(
                domain_name=domain_name, region=region))}

        @self.registry.tool(read_only=True)
        def opensearch_describe_domain_auto_tunes(domain_name: str, limit: int = 50, region: str = "",
                                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            Auto-Tune actions of an OpenSearch Service domain (DescribeDomainAutoTunes), latest first:
            auto_tune_type and scheduled_auto_tune_details (date, action_type JVM_HEAP_SIZE_TUNING /
            JVM_YOUNG_GEN_TUNING, action, severity). Auto-Tune changes may coincide with updates or restarts.
            region: default the environment region - pass the domain's region. limit: 1-500; truncated: more exist.
            """
            auto_tunes, truncated = self.opensearch(configuration_name).list_domain_auto_tunes(
                domain_name, limit=limit, region=region)
            return page(to_snake(auto_tunes), truncated)
