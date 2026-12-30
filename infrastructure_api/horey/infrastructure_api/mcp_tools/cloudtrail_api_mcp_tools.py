"""
MCP tools of horey.infrastructure_api CloudtrailAPI: read-only CloudTrail management events lookup (one region or
many), single events with their request and response, trails and an activity summary.
"""

import datetime
import json
from typing import Any

from horey.infrastructure_api.cloudtrail_api import CloudtrailAPI
from horey.infrastructure_api.cloudtrail_api_configuration_policy import CloudtrailAPIConfigurationPolicy
from horey.infrastructure_api.infrastructure_api import InfrastructureAPI
from horey.infrastructure_api.mcp_tools.aws_format import iso_time
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.mcp_tools.cloudwatch_api_mcp_tools import check_limit, parse_time

MAX_LOOKUP_EVENTS = 1000
MAX_SUMMARY_EVENTS = 5000
MAX_BODY_CHARS = 100000


def time_range(start_time: str, end_time: str) -> tuple[datetime.datetime, datetime.datetime]:
    """
    parse_time of both ends against the same now, so "20m" to "" is exactly 20 minutes.
    """

    now = datetime.datetime.now(datetime.timezone.utc)
    return parse_time(start_time, now=now), parse_time(end_time, now=now)


def lookup_attributes(user_name: str = "", event_name: str = "", event_source: str = "",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                      resource_name: str = "", resource_type: str = "", access_key_id: str = "") -> dict[str, str]:
    """
    The tool filters as LookupEvents attributes, empty ones dropped.
    """

    attributes = {"Username": user_name, "EventName": event_name, "EventSource": event_source,
                  "ResourceName": resource_name, "ResourceType": resource_type, "AccessKeyId": access_key_id}
    return {key: value.strip() for key, value in attributes.items() if value and value.strip()}


def event_result(event: dict[str, Any]) -> dict[str, Any]:
    """
    CloudtrailAPI event with ISO 8601 UTC times.
    """

    return {key: iso_time(value) for key, value in event.items()}


def truncated_json(value: Any, max_chars: int) -> tuple[str | None, bool]:
    """
    JSON text of a value, cut to max_chars.

    :return: text (None for None), truncated
    """

    if value is None:
        return None, False
    text = json.dumps(value, default=str, sort_keys=True)
    return text[:max_chars], len(text) > max_chars


class CloudtrailAPIMCPTools(BaseMCPTools):
    """
    CloudtrailAPI tools.
    """

    def cloudtrail_api(self, configuration_name: str | None) -> CloudtrailAPI:
        """
        CloudtrailAPI of the configuration environment.
        """

        return InfrastructureAPI.get_cloudtrail_api(CloudtrailAPIConfigurationPolicy(),
                                                    self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def cloudtrail_lookup_events(start_time: str = "20m", end_time: str = "", user_name: str = "",
                                     event_name: str = "", event_source: str = "", resource_name: str = "",
                                     resource_type: str = "", access_key_id: str = "", read_only: bool | None = None,
                                     errors_only: bool = False, limit: int = 100, region: str | None = None,
                                     configuration_name: str | None = None) -> dict[str, Any]:
            """
            Look up CloudTrail management events of one region, newest first: time, event name and source, user name,
            principal ARN and type, session issuer (role) ARN, access key id, source IP, user agent, resources,
            error code and message. No request/response bodies: see cloudtrail_get_event(event_id).
            Answers "what did user X do in the last N minutes", "who changed this, and when", "who got AccessDenied".
            E.g. cloudtrail_lookup_events(user_name="user-horey", start_time="20m").
            user_name: the CloudTrail Username - the IAM user name for IAM users, but for an assumed role the role
            SESSION name, not the role name (look up by resource_name=<role name> or match user_arn instead).
            event_name: e.g. CreateUser, AuthorizeSecurityGroupIngress, RegisterTaskDefinition.
            event_source: e.g. iam.amazonaws.com, ec2.amazonaws.com. resource_name: e.g. sg-0123, a role name.
            resource_type: e.g. AWS::IAM::Role. All the given filters must match (case-sensitive equality);
            CloudTrail filters on one of them (access_key_id, user_name, resource_name, event_name, event_source,
            resource_type - the first given), the others are applied after.
            read_only: true - only reads, false - only changes. errors_only: only events with an error code.
            start_time / end_time: a duration before now ("20m", "2h", "7d") or ISO 8601; end_time empty - now.
            Limits: management events only (no S3 object or Lambda invoke data events), events appear 5-15 minutes
            after the call, 90 days of history, this region only (default the environment region; IAM, STS,
            CloudFront and Route 53 events are in us-east-1) - see cloudtrail_lookup_events_all_regions.
            complete is False when the limit stopped the lookup: narrow the range or raise limit (max 1000).
            """
            start, end = time_range(start_time, end_time)
            cloudtrail_api = self.cloudtrail_api(configuration_name)
            events, complete = cloudtrail_api.lookup_events(
                start, end, attributes=lookup_attributes(user_name, event_name, event_source, resource_name,
                                                         resource_type, access_key_id),
                read_only=read_only, errors_only=errors_only, limit=check_limit(limit, MAX_LOOKUP_EVENTS),
                region=region)
            return {"events": [event_result(event) for event in events], "count": len(events), "complete": complete,
                    "start_time": start.isoformat(), "end_time": end.isoformat(),
                    "region": cloudtrail_api.get_region(region).region_mark}

        @self.registry.tool(read_only=True)
        def cloudtrail_lookup_events_all_regions(start_time: str = "20m", end_time: str = "", user_name: str = "",
                                                 event_name: str = "", event_source: str = "",
                                                 resource_name: str = "", resource_type: str = "",
                                                 access_key_id: str = "", read_only: bool | None = None,
                                                 errors_only: bool = False, regions: list[str] | None = None,
                                                 limit_per_region: int = 100,
                                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            cloudtrail_lookup_events in many regions at once: "did this user do anything anywhere?".
            Same filters and limits as cloudtrail_lookup_events. regions: e.g. ["us-east-1", "eu-west-1"];
            empty - every region enabled for the account.
            Returns the events of all regions newest first (de-duplicated by event_id), regions_with_events
            ({region: count}), skipped_regions ({region: reason} - failed, not enabled or timed out; nothing is
            known about them) and incomplete_regions (limit_per_region stopped the lookup, max 1000).
            """
            start, end = time_range(start_time, end_time)
            events, report = self.cloudtrail_api(configuration_name).lookup_events_in_regions(
                start, end, attributes=lookup_attributes(user_name, event_name, event_source, resource_name,
                                                         resource_type, access_key_id),
                read_only=read_only, errors_only=errors_only, regions=regions or None,
                limit_per_region=check_limit(limit_per_region, MAX_LOOKUP_EVENTS))
            return {"events": [event_result(event) for event in events], "count": len(events),
                    "start_time": start.isoformat(), "end_time": end.isoformat(), **report}

        @self.registry.tool(read_only=True)
        def cloudtrail_get_event(event_id: str, start_time: str = "90d", region: str | None = None,
                                 max_chars: int = 4000, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get one CloudTrail event with its request parameters and response elements (JSON text, secret-looking
            values redacted, each cut to max_chars with a *_truncated flag): what exactly a call changed.
            event_id: from cloudtrail_lookup_events. region: where the event was recorded (its "aws_region";
            IAM, STS, CloudFront and Route 53 events are in us-east-1), default the environment region.
            start_time: a duration before now or ISO 8601, narrow it (e.g. the event time minus a minute) to save
            requests; default the 90 days of history.
            """
            if not 100 <= max_chars <= MAX_BODY_CHARS:
                raise ValueError(f"max_chars must be between 100 and {MAX_BODY_CHARS}")
            event = self.cloudtrail_api(configuration_name).get_event(event_id, start_time=parse_time(start_time),
                                                                      region=region)
            for key in ("request_parameters", "response_elements"):
                event[key], event[f"{key}_truncated"] = truncated_json(event[key], max_chars)
            return event_result(event)

        @self.registry.tool(read_only=True)
        def cloudtrail_list_trails(region: str | None = None,
                                   configuration_name: str | None = None) -> list[dict[str, Any]]:
            """
            List the CloudTrail trails applying to a region (its own, multi-region and organization trails):
            home region, S3 bucket, CloudWatch Logs log group, logging status, last delivery time and error.
            If a trail has cloud_watch_logs_log_group_name, the same events (and data events, if the trail records
            them) can be queried with run_insights_query over that log group: for ranges longer than practical with
            cloudtrail_lookup_events, or aggregations, e.g.
            "filter userIdentity.userName = 'user-horey' | stats count(*) by eventSource, eventName".
            region: default the environment region.
            """
            return [event_result(trail) for trail in self.cloudtrail_api(configuration_name).list_trails(region)]

        @self.registry.tool(read_only=True)
        def cloudtrail_summarize_activity(user_name: str = "", access_key_id: str = "", event_source: str = "",
                                          start_time: str = "1h", end_time: str = "", limit: int = 1000,
                                          region: str | None = None,
                                          configuration_name: str | None = None) -> dict[str, Any]:
            """
            Summarize CloudTrail management events of one region instead of listing them: counts by event source and
            by event name, read vs write, errors by code, source IPs, user agents and principal ARNs (with counts),
            first and last event time. E.g. cloudtrail_summarize_activity(user_name="user-horey", start_time="1d").
            Filters as in cloudtrail_lookup_events (user_name of an assumed role is the role session name).
            The newest limit events (max 5000) are summarized: complete is False when there were more.
            """
            cloudtrail_api = self.cloudtrail_api(configuration_name)
            start, end = time_range(start_time, end_time)
            events, complete = cloudtrail_api.lookup_events(
                start, end, attributes=lookup_attributes(user_name=user_name, access_key_id=access_key_id,
                                                         event_source=event_source),
                limit=check_limit(limit, MAX_SUMMARY_EVENTS), region=region)
            return {**event_result(cloudtrail_api.summarize_events(events)), "complete": complete,
                    "start_time": start.isoformat(), "end_time": end.isoformat(),
                    "region": cloudtrail_api.get_region(region).region_mark}
