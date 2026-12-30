"""
CloudTrail management events and trails of an environment's account. Read-only.

AWS is reached through the environment's horey.aws_api clients: cloudtrail_client (LookupEvents limits: see its
docstring) and ec2_client. Their errors are AWSAPIError: "<code> (<category>) calling <service> <operation>: ...".
"""

import concurrent.futures
import datetime
import json
from collections import Counter
from collections.abc import Callable
from typing import Any

from horey.aws_api.aws_clients.cloudtrail_client import CloudTrailClient
from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.base_entities.region import Region
from horey.h_logger import get_logger
from horey.infrastructure_api.cloudtrail_api_configuration_policy import CloudtrailAPIConfigurationPolicy
from horey.infrastructure_api.inspection_api import InspectionAPI

logger = get_logger()


class CloudtrailAPI:
    """
    CloudTrail management events lookup (current region or many regions), single events with their request and
    response, trails and their logging status.
    """

    # The AWS calls made, for the least-privilege IAM policy (see inspection_apis.get_read_only_iam_policy).
    AWS_OPERATIONS = {
        "cloudtrail": {"lookup_events": "cloudtrail:LookupEvents",
                       "describe_trails": "cloudtrail:DescribeTrails",
                       "get_trail_status": "cloudtrail:GetTrailStatus"},
        "ec2": {"describe_regions": "ec2:DescribeRegions"},
    }
    # Regions looked up in parallel: the LookupEvents rate limit is per region, within a region it is sequential.
    REGIONS_WORKERS = 8
    # Wall time of a many-regions lookup; regions not done by then are skipped.
    REGIONS_TIMEOUT_SECONDS = 120
    # A start_time of exactly 90 days computed a moment earlier is still accepted.
    LOOKBACK_TOLERANCE = datetime.timedelta(hours=1)
    MAX_REASON_CHARS = 300

    def __init__(self, configuration: CloudtrailAPIConfigurationPolicy, environment_api: Any) -> None:
        """

        :param configuration:
        :param environment_api: EnvironmentAPI - its AWS account and region are used.
        """

        self.configuration = configuration
        self.environment_api = environment_api

    @property
    def cloudtrail_client(self) -> CloudTrailClient:
        """
        The environment's horey.aws_api CloudTrail client.
        """

        return self.environment_api.aws_api.cloudtrail_client

    def get_region(self, region: str | Region | None = None) -> Region:
        """
        Region override or the environment region.

        :param region: e.g. "us-east-1", empty - the environment region
        :return:
        """

        if not region:
            return self.environment_api.region
        return region if isinstance(region, Region) else Region.get_region(region)

    @classmethod
    def check_time_range(cls, start_time: datetime.datetime,
                         end_time: datetime.datetime | None = None) -> tuple[datetime.datetime, datetime.datetime]:
        """
        Validate a lookup time range: start before end, start within the 90 days LookupEvents keeps.

        :param start_time:
        :param end_time: None - now
        :return: start_time, end_time
        """

        now = datetime.datetime.now(datetime.timezone.utc)
        end_time = end_time or now
        if start_time >= end_time:
            raise ValueError(f"start_time {start_time.isoformat()} must be before end_time {end_time.isoformat()}")
        if start_time < now - CloudTrailClient.MAX_LOOKBACK - cls.LOOKBACK_TOLERANCE:
            raise ValueError(f"start_time {start_time.isoformat()} is more than 90 days ago: CloudTrail LookupEvents "
                             "keeps 90 days. Query older events from the trail destination (S3 or CloudWatch Logs).")
        return start_time, end_time

    @staticmethod
    def parse_event(item: dict[str, Any], include_bodies: bool = False) -> dict[str, Any]:
        """
        A LookupEvents item as a flat dict. A malformed CloudTrailEvent JSON never fails: the item fields are
        returned with "parse_error": True.

        :param item: LookupEvents item
        :param include_bodies: also the request parameters and response elements, secret values redacted
        :return: event_time (datetime), event_id, event_name, event_source, username, read_only, access_key_id,
            resources, error_code, error_message, source_ip, user_agent, aws_region, user_type, user_arn,
            session_issuer_arn
        """

        item_read_only = item.get("ReadOnly")
        ret: dict[str, Any] = {
            "event_time": item.get("EventTime"), "event_id": item.get("EventId"), "event_name": item.get("EventName"),
            "event_source": item.get("EventSource"), "username": item.get("Username"),
            "read_only": item_read_only.lower() == "true" if isinstance(item_read_only, str) else None,
            "access_key_id": item.get("AccessKeyId"),
            "resources": [{"type": resource.get("ResourceType"), "name": resource.get("ResourceName")}
                          for resource in item.get("Resources") or []],
            "error_code": None, "error_message": None, "source_ip": None, "user_agent": None, "aws_region": None,
            "user_type": None, "user_arn": None, "session_issuer_arn": None}

        try:
            detail = json.loads(item.get("CloudTrailEvent") or "{}")
            if not isinstance(detail, dict):
                raise ValueError("CloudTrailEvent is not a JSON object")
        except (TypeError, ValueError):
            ret["parse_error"] = True
            return ret

        identity = detail.get("userIdentity") or {}
        ret.update({"error_code": detail.get("errorCode"), "error_message": detail.get("errorMessage"),
                    "source_ip": detail.get("sourceIPAddress"), "user_agent": detail.get("userAgent"),
                    "aws_region": detail.get("awsRegion"), "user_type": identity.get("type"),
                    "user_arn": identity.get("arn"),
                    "session_issuer_arn": ((identity.get("sessionContext") or {}).get("sessionIssuer") or {}).get(
                        "arn")})
        if isinstance(detail.get("readOnly"), bool):
            ret["read_only"] = detail["readOnly"]
        if include_bodies:
            ret["request_parameters"] = InspectionAPI.redact(detail.get("requestParameters"))
            ret["response_elements"] = InspectionAPI.redact(detail.get("responseElements"))
        return ret

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def lookup_events(self, start_time: datetime.datetime, end_time: datetime.datetime | None = None,
                      attributes: dict[str, str] | None = None, read_only: bool | None = None,
                      errors_only: bool = False, limit: int = 50, region: str | Region | None = None,
                      include_bodies: bool = False,
                      predicate: Callable[[dict[str, Any]], bool] | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Management events, newest first (see parse_event), the request/response bodies only with include_bodies.

        :param start_time:
        :param end_time: None - now
        :param attributes: {LookupEvents AttributeKey: value}, e.g. {"Username": "user-horey"}. All must match:
            the most selective is sent to AWS, the others filter here (case-sensitive equality).
        :param read_only: True - only read events, False - only write events, None - both
        :param errors_only: only the events with an error code (e.g. AccessDenied)
        :param limit: max events
        :param region: default the environment region
        :param include_bodies: also the request parameters and response elements, secret values redacted
        :param predicate: only the events it is true for (called with the parse_event result), before the limit:
            filters on fields LookupEvents has no attribute for, e.g. a request parameter
        :return: events, complete (False - the limit stopped the lookup, older matching events exist)
        """

        start_time, end_time = self.check_time_range(start_time, end_time)
        attributes = dict(attributes or {})
        if read_only is not None:
            attributes["ReadOnly"] = "true" if read_only else "false"

        events: list[dict[str, Any]] = []
        for item in self.cloudtrail_client.yield_events_matching_raw(self.get_region(region), start_time, end_time,
                                                                     attributes=attributes):
            event = self.parse_event(item, include_bodies=include_bodies)
            if errors_only and not event["error_code"]:
                continue
            if predicate is not None and not predicate(event):
                continue
            if len(events) == limit:
                return events, False
            events.append(event)
        return events, True

    def get_event(self, event_id: str, start_time: datetime.datetime | None = None,
                  end_time: datetime.datetime | None = None, region: str | Region | None = None) -> dict[str, Any]:
        """
        One event with its request parameters and response elements (secret values redacted).

        :param event_id: e.g. from lookup_events
        :param start_time: None - 90 days ago
        :param end_time: None - now
        :param region: the region the event was recorded in, default the environment region
        :return: parse_event with request_parameters and response_elements
        """

        region = self.get_region(region)
        start_time = start_time or datetime.datetime.now(datetime.timezone.utc) - CloudTrailClient.MAX_LOOKBACK
        start_time, end_time = self.check_time_range(start_time, end_time)
        for item in self.cloudtrail_client.yield_events_matching_raw(region, start_time, end_time,
                                                                     attributes={"EventId": event_id}):
            return self.parse_event(item, include_bodies=True)
        raise RuntimeError(f"CloudTrail event {event_id} not found in {region.region_mark} between "
                           f"{start_time.isoformat()} and {end_time.isoformat()}. Global service events (IAM, STS, "
                           "CloudFront, Route 53) are recorded in us-east-1.")

    @staticmethod
    def log_group_name_from_arn(log_group_arn: str | None) -> str | None:
        """
        "arn:aws:logs:<region>:<account>:log-group:<name>:*" -> "<name>".
        """

        if not log_group_arn or ":log-group:" not in log_group_arn:
            return None
        return log_group_arn.split(":log-group:", 1)[1].removesuffix(":*")

    def list_trails(self, region: str | Region | None = None) -> list[dict[str, Any]]:
        """
        The trails applying to a region (its own, multi-region and organization trails) and their logging status.
        A trail with a CloudWatch Logs log group can be queried with Logs Insights, beyond the LookupEvents limits.

        :param region: default the environment region
        :return: name, arn, home_region, is_multi_region, is_organization_trail, include_global_service_events,
            s3_bucket, cloud_watch_logs_log_group_arn/_name, is_logging, latest_delivery_time,
            latest_cloud_watch_logs_delivery_time, latest_delivery_error, status_error
        """

        trails = self.cloudtrail_client.describe_trails_raw(self.get_region(region))

        ret = []
        for trail in trails:
            log_group_arn = trail.get("CloudWatchLogsLogGroupArn")
            item = {"name": trail.get("Name"), "arn": trail.get("TrailARN"), "home_region": trail.get("HomeRegion"),
                    "is_multi_region": trail.get("IsMultiRegionTrail"),
                    "is_organization_trail": trail.get("IsOrganizationTrail"),
                    "include_global_service_events": trail.get("IncludeGlobalServiceEvents"),
                    "s3_bucket": trail.get("S3BucketName"), "cloud_watch_logs_log_group_arn": log_group_arn,
                    "cloud_watch_logs_log_group_name": self.log_group_name_from_arn(log_group_arn)}
            try:
                status = self.cloudtrail_client.get_trail_status_raw(
                    self.get_region(trail.get("HomeRegion") or region), trail["TrailARN"])
                item.update({"is_logging": status.get("IsLogging"),
                             "latest_delivery_time": status.get("LatestDeliveryTime"),
                             "latest_cloud_watch_logs_delivery_time": status.get("LatestCloudWatchLogsDeliveryTime"),
                             "latest_delivery_error": status.get("LatestDeliveryError")})
            except AWSAPIError as error_inst:
                # E.g. an organization trail seen from a member account: the trail is still listed.
                item["status_error"] = str(error_inst)[:self.MAX_REASON_CHARS]
            ret.append(item)
        return ret

    def get_enabled_regions(self) -> list[str]:
        """
        The regions enabled for the account (EC2 DescribeRegions: opted-in and default regions).

        :return: region marks
        """

        regions = self.environment_api.aws_api.ec2_client.yield_describe_regions_raw(self.environment_api.region)
        return sorted(region["RegionName"] for region in regions)

    @staticmethod
    def event_sort_key(event: dict[str, Any]) -> datetime.datetime:
        """
        Sort key: event time, unknown times the oldest.
        """

        return event["event_time"] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)

    # pylint: disable= too-many-locals
    def lookup_events_in_regions(self, start_time: datetime.datetime, end_time: datetime.datetime | None = None,
                                 attributes: dict[str, str] | None = None, read_only: bool | None = None,
                                 errors_only: bool = False, regions: list[str] | str | None = None,
                                 limit_per_region: int = 50,
                                 timeout_seconds: float | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """
        lookup_events in many regions in parallel (one sequential lookup per region). A failing region (not enabled,
        connection timeout, access denied) does not fail the call: it is reported in skipped_regions.
        Global service events (IAM, STS, CloudFront, Route 53) are recorded in us-east-1 only; events are
        de-duplicated by event_id.

        :param start_time:
        :param end_time: None - now
        :param attributes: see lookup_events
        :param read_only: see lookup_events
        :param errors_only: see lookup_events
        :param regions: region marks, None or "all" - every region enabled for the account
        :param limit_per_region: max events per region
        :param timeout_seconds: wall time, default REGIONS_TIMEOUT_SECONDS; regions not done are skipped
        :return: events newest first, report {"regions", "skipped_regions": {region: reason},
            "incomplete_regions": [regions the limit stopped], "regions_with_events": {region: count}}
        """

        start_time, end_time = self.check_time_range(start_time, end_time)
        region_marks = self.get_enabled_regions() if regions in (None, "all") else list(dict.fromkeys(regions))
        if not region_marks:
            raise ValueError("No regions to look up")
        timeout_seconds = timeout_seconds or self.REGIONS_TIMEOUT_SECONDS
        report: dict[str, Any] = {"regions": region_marks, "skipped_regions": {}, "incomplete_regions": [],
                                  "regions_with_events": {}}

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(self.REGIONS_WORKERS, len(region_marks)))
        futures = {executor.submit(self.lookup_events, start_time, end_time, attributes, read_only, errors_only,
                                   limit_per_region, Region.get_region(region_mark)): region_mark
                   for region_mark in region_marks}
        _, not_done = concurrent.futures.wait(futures, timeout=timeout_seconds)
        # Do not wait for the hanging regions: their threads finish in the background.
        executor.shutdown(wait=False, cancel_futures=True)

        events_by_id: dict[Any, dict[str, Any]] = {}
        for future, region_mark in futures.items():
            if future in not_done:
                report["skipped_regions"][region_mark] = f"Timed out after {timeout_seconds} seconds"
                continue
            try:
                events, complete = future.result()
            except Exception as error_inst:  # pylint: disable= broad-exception-caught
                logger.warning(f"CloudTrail lookup in {region_mark} failed: {repr(error_inst)}")
                report["skipped_regions"][region_mark] = str(error_inst)[:self.MAX_REASON_CHARS]
                continue
            if not complete:
                report["incomplete_regions"].append(region_mark)
            if events:
                report["regions_with_events"][region_mark] = len(events)
            for event in events:
                events_by_id.setdefault(event["event_id"] or id(event), event)

        return sorted(events_by_id.values(), key=self.event_sort_key, reverse=True), report

    @staticmethod
    def summarize_events(events: list[dict[str, Any]], max_values: int = 20) -> dict[str, Any]:
        """
        Aggregation of lookup_events results: counts by service and event name, read/write split, errors,
        distinct source IPs, user agents and principals, first and last event time. No AWS calls.

        :param events: lookup_events events
        :param max_values: max distinct values listed per field
        :return:
        """

        times = [event["event_time"] for event in events if event["event_time"]]
        return {"event_count": len(events),
                "first_event_time": min(times) if times else None, "last_event_time": max(times) if times else None,
                "read_events": sum(1 for event in events if event["read_only"] is True),
                "write_events": sum(1 for event in events if event["read_only"] is False),
                "error_events": sum(1 for event in events if event["error_code"]),
                "by_event_source": dict(Counter(event["event_source"] for event in events).most_common()),
                "by_event_name": dict(Counter(f"{event['event_source']} {event['event_name']}"
                                              for event in events).most_common(max_values)),
                "errors_by_code": dict(Counter(event["error_code"] for event in events
                                               if event["error_code"]).most_common(max_values)),
                "source_ips": dict(Counter(event["source_ip"] for event in events
                                           if event["source_ip"]).most_common(max_values)),
                "user_agents": dict(Counter(event["user_agent"] for event in events
                                            if event["user_agent"]).most_common(max_values)),
                "user_arns": dict(Counter(event["user_arn"] for event in events
                                          if event["user_arn"]).most_common(max_values))}
