"""
CloudtrailAPI and its MCP tools: CloudTrail lookups in one or many regions, single events, trails, summaries.
AWS stubbed with botocore Stubber (requests validated against the CloudTrail service model).
"""

import datetime
import json
import time
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from botocore.stub import ANY, Stubber
from mcp.server.mcpserver import MCPServer

from horey.aws_api.aws_clients.cloudtrail_client import CloudTrailClient
from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.cloudtrail_api import CloudtrailAPI
from horey.infrastructure_api.cloudtrail_api_configuration_policy import CloudtrailAPIConfigurationPolicy
from inspection_stubs import StubbedAWS, call, call_error, fixture_aws, fixture_mcp_server  # pylint: disable= unused-import

# pylint: disable= missing-function-docstring

ROLE_ARN = "arn:aws:iam::000000000000:role/role-horey"
TRAIL_ARN = "arn:aws:cloudtrail:us-east-1:000000000000:trail/trail-horey"
LOG_GROUP_ARN = "arn:aws:logs:us-east-1:000000000000:log-group:log-group-horey:*"
# Relative to now: LookupEvents keeps 90 days, fixed dates would expire.
END = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0) - datetime.timedelta(minutes=5)
START = END - datetime.timedelta(hours=1)


# pylint: disable= too-many-arguments, too-many-positional-arguments
def cloudtrail_event(event_id: str, event_name: str = "CreateUser", username: str = "user-horey",
                     read_only: bool = False, error_code: str | None = None,
                     event_time: datetime.datetime | None = None, access_key_id: str = "key-horey",
                     detail: str | None = None) -> dict[str, Any]:
    payload = {"eventID": event_id, "readOnly": read_only,
               "userIdentity": {"type": "AssumedRole", "arn": f"arn:aws:sts::000000000000:assumed-role/role-horey/"
                                                              f"{username}",
                                "sessionContext": {"sessionIssuer": {"arn": ROLE_ARN}}},
               "sourceIPAddress": "203.0.113.5", "userAgent": "agent-horey", "awsRegion": "us-east-1",
               "requestParameters": {"userName": "user-horey-new", "password": "password-horey",
                                     "note": "token=token-horey-value", "padding": "x" * 500},
               "responseElements": {"credentials": {"sessionToken": "session-horey"}}}
    if error_code:
        payload.update({"errorCode": error_code, "errorMessage": "not authorized"})
    return {"EventId": event_id, "EventName": event_name, "ReadOnly": "true" if read_only else "false",
            "AccessKeyId": access_key_id, "EventTime": event_time or END, "EventSource": "iam.amazonaws.com",
            "Username": username, "Resources": [{"ResourceType": "AWS::IAM::User", "ResourceName": "user-horey-new"}],
            "CloudTrailEvent": json.dumps(payload) if detail is None else detail}


def lookup_request(key: str | None = None, value: str | None = None) -> dict[str, Any]:
    request: dict[str, Any] = {"StartTime": START, "EndTime": END, "MaxResults": 50}
    if key:
        request["LookupAttributes"] = [{"AttributeKey": key, "AttributeValue": value}]
    return request


def time_range() -> dict[str, str]:
    return {"start_time": START.isoformat(), "end_time": END.isoformat()}


# ---- cloudtrail_lookup_events ----

@pytest.mark.unit
def test_lookup_events_by_user(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-2"), cloudtrail_event("id-1")]},
            expected_params=lookup_request("Username", "user-horey"))
    result = call(mcp_server, "cloudtrail_lookup_events", {"user_name": "user-horey", **time_range()})
    assert result["count"] == 2 and result["complete"] is True and result["region"] == "us-east-1"
    event = result["events"][0]
    assert event["event_id"] == "id-2" and event["event_name"] == "CreateUser"
    assert event["event_time"] == END.isoformat().replace("+00:00", "Z")
    assert event["username"] == "user-horey" and event["user_type"] == "AssumedRole"
    assert event["user_arn"].endswith("/user-horey") and event["session_issuer_arn"] == ROLE_ARN
    assert event["source_ip"] == "203.0.113.5" and event["user_agent"] == "agent-horey"
    assert event["access_key_id"] == "key-horey" and event["read_only"] is False
    assert event["resources"] == [{"type": "AWS::IAM::User", "name": "user-horey-new"}]
    dumped = json.dumps(result)
    assert "request_parameters" not in dumped and "password-horey" not in dumped and "session-horey" not in dumped


@pytest.mark.unit
def test_lookup_events_default_range(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": []}, expected_params={
        "StartTime": ANY, "EndTime": ANY, "MaxResults": 50,
        "LookupAttributes": [{"AttributeKey": "EventName", "AttributeValue": "CreateUser"}]})
    result = call(mcp_server, "cloudtrail_lookup_events", {"event_name": "CreateUser"})
    start = datetime.datetime.fromisoformat(result["start_time"])
    end = datetime.datetime.fromisoformat(result["end_time"])
    assert end - start == datetime.timedelta(minutes=20)


@pytest.mark.unit
def test_lookup_events_sends_one_attribute_and_filters_the_others(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [
        cloudtrail_event("id-1", event_name="CreateUser"), cloudtrail_event("id-2", event_name="DeleteUser"),
        cloudtrail_event("id-3", event_name="CreateUser", username="other-horey")]},
            expected_params=lookup_request("AccessKeyId", "key-horey"))
    result = call(mcp_server, "cloudtrail_lookup_events", {"access_key_id": "key-horey", "user_name": "user-horey",
                                                           "event_name": "CreateUser", **time_range()})
    assert [event["event_id"] for event in result["events"]] == ["id-1"]


@pytest.mark.unit
def test_lookup_events_limit_stops_paginating(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-2"), cloudtrail_event("id-1")],
                                            "NextToken": "token-horey"},
            expected_params=lookup_request("Username", "user-horey"))
    result = call(mcp_server, "cloudtrail_lookup_events", {"user_name": "user-horey", "limit": 1, **time_range()})
    assert result["count"] == 1 and result["complete"] is False


@pytest.mark.unit
def test_lookup_events_follows_pages(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-2")], "NextToken": "token-horey"},
            expected_params=lookup_request("Username", "user-horey"))
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-1")]},
            expected_params={**lookup_request("Username", "user-horey"), "NextToken": "token-horey"})
    result = call(mcp_server, "cloudtrail_lookup_events", {"user_name": "user-horey", **time_range()})
    assert [event["event_id"] for event in result["events"]] == ["id-2", "id-1"] and result["complete"] is True


@pytest.mark.unit
def test_lookup_events_malformed_event_does_not_fail(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-2", detail="{not json"),
                                                       cloudtrail_event("id-1", detail="[1, 2]"),
                                                       cloudtrail_event("id-0")]})
    events = call(mcp_server, "cloudtrail_lookup_events", time_range())["events"]
    assert [event.get("parse_error") for event in events] == [True, True, None]
    assert events[0]["event_name"] == "CreateUser" and events[0]["user_arn"] is None


@pytest.mark.unit
def test_lookup_events_errors_only(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-2"),
                                                       cloudtrail_event("id-1", error_code="AccessDenied")]})
    events = call(mcp_server, "cloudtrail_lookup_events", {"errors_only": True, **time_range()})["events"]
    assert [(event["event_id"], event["error_code"]) for event in events] == [("id-1", "AccessDenied")]
    assert events[0]["error_message"] == "not authorized"


@pytest.mark.unit
def test_lookup_events_read_only(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    # Alone: the lookup attribute.
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-1", read_only=True)]},
            expected_params=lookup_request("ReadOnly", "true"))
    events = call(mcp_server, "cloudtrail_lookup_events", {"read_only": True, **time_range()})["events"]
    assert events[0]["read_only"] is True
    # With another filter: client side.
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-2", read_only=True),
                                                       cloudtrail_event("id-1", read_only=False)]},
            expected_params=lookup_request("Username", "user-horey"))
    events = call(mcp_server, "cloudtrail_lookup_events", {"read_only": False, "user_name": "user-horey",
                                                           **time_range()})["events"]
    assert [event["event_id"] for event in events] == ["id-1"]


@pytest.mark.unit
def test_lookup_events_invalid_time_range(mcp_server: MCPServer) -> None:
    assert "must be before end_time" in call_error(mcp_server, "cloudtrail_lookup_events", {
        "start_time": END.isoformat(), "end_time": START.isoformat()})
    assert "more than 90 days ago" in call_error(mcp_server, "cloudtrail_lookup_events", {"start_time": "91d"})
    assert "limit must be between 1 and 1000" in call_error(mcp_server, "cloudtrail_lookup_events", {"limit": 1001})


TOOLS = {
    "cloudtrail_lookup_events": ({}, "lookup_events"),
    "cloudtrail_get_event": ({"event_id": "id-horey"}, "lookup_events"),
    "cloudtrail_list_trails": ({}, "describe_trails"),
    "cloudtrail_summarize_activity": ({"user_name": "user-horey"}, "lookup_events"),
}


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_access_denied(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, operation = TOOLS[tool_name]
    aws.error("cloudtrail", operation, "AccessDeniedException", "User: role-horey is not authorized", 403)
    text = call_error(mcp_server, tool_name, arguments)
    assert f"AccessDeniedException (access_denied) calling cloudtrail {operation}" in text
    assert "is not authorized" in text


@pytest.mark.unit
def test_invalid_request_is_not_retried(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.error("cloudtrail", "lookup_events", "InvalidLookupAttributesException", "attribute-horey")
    started = time.monotonic()
    text = call_error(mcp_server, "cloudtrail_lookup_events", {"user_name": "user-horey"})
    assert "InvalidLookupAttributesException (invalid_request)" in text
    assert time.monotonic() - started < 5


# ---- cloudtrail_get_event ----

@pytest.mark.unit
def test_get_event_redacts_and_truncates(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-horey")]}, expected_params={
        "StartTime": START, "EndTime": ANY, "MaxResults": 50,
        "LookupAttributes": [{"AttributeKey": "EventId", "AttributeValue": "id-horey"}]})
    event = call(mcp_server, "cloudtrail_get_event", {"event_id": "id-horey", "start_time": START.isoformat(),
                                                      "max_chars": 200})
    assert event["event_id"] == "id-horey"
    assert len(event["request_parameters"]) == 200 and event["request_parameters_truncated"] is True
    assert event["response_elements_truncated"] is False
    assert json.loads(event["response_elements"]) == {"credentials": {"sessionToken": "***redacted***"}}
    dumped = json.dumps(event)
    for secret in ["password-horey", "token-horey-value", "session-horey"]:
        assert secret not in dumped


@pytest.mark.unit
def test_get_event_full_request_parameters(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": [cloudtrail_event("id-horey")]})
    event = call(mcp_server, "cloudtrail_get_event", {"event_id": "id-horey"})
    request_parameters = json.loads(event["request_parameters"])
    assert request_parameters["userName"] == "user-horey-new" and request_parameters["password"] == "***redacted***"
    assert event["request_parameters_truncated"] is False


@pytest.mark.unit
def test_get_event_not_found(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudtrail", "lookup_events", {"Events": []})
    assert "CloudTrail event id-horey not found in us-east-1" in call_error(mcp_server, "cloudtrail_get_event",
                                                                           {"event_id": "id-horey"})


# ---- cloudtrail_list_trails ----

@pytest.mark.unit
def test_list_trails(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    other_trail_arn = "arn:aws:cloudtrail:us-east-1:111111111111:trail/org-trail-horey"
    aws.add("cloudtrail", "describe_trails", {"trailList": [
        {"Name": "trail-horey", "TrailARN": TRAIL_ARN, "HomeRegion": "us-east-1", "IsMultiRegionTrail": True,
         "S3BucketName": "bucket-horey", "CloudWatchLogsLogGroupArn": LOG_GROUP_ARN,
         "IncludeGlobalServiceEvents": True, "IsOrganizationTrail": False},
        {"Name": "org-trail-horey", "TrailARN": other_trail_arn, "HomeRegion": "us-east-1",
         "IsOrganizationTrail": True}]}, expected_params={})
    aws.add("cloudtrail", "get_trail_status", {"IsLogging": True, "LatestDeliveryTime": END},
            expected_params={"Name": TRAIL_ARN})
    aws.error("cloudtrail", "get_trail_status", "TrailNotFoundException", "trail-horey not found")
    trails = call(mcp_server, "cloudtrail_list_trails")["result"]
    assert trails[0]["name"] == "trail-horey" and trails[0]["is_logging"] is True
    assert trails[0]["cloud_watch_logs_log_group_name"] == "log-group-horey"
    assert trails[0]["latest_delivery_time"] == END.isoformat().replace("+00:00", "Z")
    assert trails[1]["name"] == "org-trail-horey" and "TrailNotFoundException (not_found)" in trails[1]["status_error"]


# ---- cloudtrail_summarize_activity ----

@pytest.mark.unit
def test_summarize_activity(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    earlier = END - datetime.timedelta(minutes=10)
    aws.add("cloudtrail", "lookup_events", {"Events": [
        cloudtrail_event("id-3"), cloudtrail_event("id-2", event_name="GetUser", read_only=True),
        cloudtrail_event("id-1", error_code="AccessDenied", event_time=earlier)]},
            expected_params=lookup_request("Username", "user-horey"))
    summary = call(mcp_server, "cloudtrail_summarize_activity", {"user_name": "user-horey", **time_range()})
    assert summary["event_count"] == 3 and summary["complete"] is True
    assert summary["read_events"] == 1 and summary["write_events"] == 2 and summary["error_events"] == 1
    assert summary["by_event_source"] == {"iam.amazonaws.com": 3}
    assert summary["by_event_name"] == {"iam.amazonaws.com CreateUser": 2, "iam.amazonaws.com GetUser": 1}
    assert summary["errors_by_code"] == {"AccessDenied": 1} and summary["source_ips"] == {"203.0.113.5": 3}
    assert summary["first_event_time"] == earlier.isoformat().replace("+00:00", "Z")
    assert summary["last_event_time"] == END.isoformat().replace("+00:00", "Z")


# ---- cloudtrail_lookup_events_all_regions ----

class RegionalCloudTrail:
    """
    One stubbed CloudTrail client per region: the regions are looked up in parallel threads.
    """

    def __init__(self) -> None:
        self.clients: dict[str, Any] = {}
        self.stubbers: dict[str, Stubber] = {}

    def stubber(self, region_mark: str) -> Stubber:
        if region_mark not in self.clients:
            client = boto3.client("cloudtrail", region_name=region_mark, aws_access_key_id="testing",
                                  aws_secret_access_key="testing")
            self.clients[region_mark] = client
            self.stubbers[region_mark] = Stubber(client)
            self.stubbers[region_mark].activate()
        return self.stubbers[region_mark]


@pytest.fixture(name="regional")
def fixture_regional(aws: StubbedAWS, monkeypatch: pytest.MonkeyPatch) -> Any:
    """
    CloudTrailClient sessions per region; other services stay on the aws fixture.
    """

    del aws
    regional = RegionalCloudTrail()

    def get_session_client(_self: CloudTrailClient, region: Any = None) -> Any:
        return regional.clients[region.region_mark]

    monkeypatch.setattr(CloudTrailClient, "get_session_client", get_session_client)
    yield regional
    for stubber in regional.stubbers.values():
        stubber.assert_no_pending_responses()


@pytest.mark.unit
def test_lookup_events_all_regions(aws: StubbedAWS, regional: RegionalCloudTrail, mcp_server: MCPServer) -> None:
    aws.add("ec2", "describe_regions", {"Regions": [{"RegionName": "us-east-1"}, {"RegionName": "eu-west-1"},
                                                    {"RegionName": "me-south-1"}, {"RegionName": "us-west-2"}]})
    earlier = END - datetime.timedelta(minutes=10)
    regional.stubber("us-east-1").add_response("lookup_events", {"Events": [
        cloudtrail_event("id-global"), cloudtrail_event("id-east", event_time=earlier)]},
                                               lookup_request("Username", "user-horey"))
    # A global event seen in another region too: de-duplicated.
    regional.stubber("eu-west-1").add_response("lookup_events", {"Events": [
        cloudtrail_event("id-global"), cloudtrail_event("id-west", event_time=END - datetime.timedelta(minutes=5))]},
                                               lookup_request("Username", "user-horey"))
    regional.stubber("me-south-1").add_client_error("lookup_events", service_error_code="UnrecognizedClientException",
                                                    service_message="region-horey not enabled", http_status_code=400)
    regional.stubber("us-west-2").add_response("lookup_events", {"Events": []},
                                               lookup_request("Username", "user-horey"))

    result = call(mcp_server, "cloudtrail_lookup_events_all_regions", {"user_name": "user-horey", **time_range()})
    assert [event["event_id"] for event in result["events"]] == ["id-global", "id-west", "id-east"]
    assert result["count"] == 3
    assert result["regions_with_events"] == {"us-east-1": 2, "eu-west-1": 2}
    assert list(result["skipped_regions"]) == ["me-south-1"]
    assert "UnrecognizedClientException" in result["skipped_regions"]["me-south-1"]
    assert result["incomplete_regions"] == []
    assert sorted(result["regions"]) == ["eu-west-1", "me-south-1", "us-east-1", "us-west-2"]


@pytest.mark.unit
def test_lookup_events_given_regions_and_limit(regional: RegionalCloudTrail, mcp_server: MCPServer) -> None:
    regional.stubber("eu-west-1").add_response("lookup_events", {"Events": [cloudtrail_event("id-2"),
                                                                            cloudtrail_event("id-1")]})
    result = call(mcp_server, "cloudtrail_lookup_events_all_regions", {"regions": ["eu-west-1", "eu-west-1"],
                                                                       "limit_per_region": 1, **time_range()})
    assert result["regions"] == ["eu-west-1"] and result["incomplete_regions"] == ["eu-west-1"]
    assert result["count"] == 1


@pytest.mark.unit
def test_lookup_events_in_regions_skips_hanging_regions(monkeypatch: pytest.MonkeyPatch) -> None:
    def yield_events_matching_raw(_self: CloudTrailClient, region: Region, *_args: Any, **_kwargs: Any) -> Any:
        if region.region_mark == "me-south-1":
            time.sleep(2)
        yield cloudtrail_event(f"id-{region.region_mark}")

    monkeypatch.setattr(CloudTrailClient, "yield_events_matching_raw", yield_events_matching_raw)
    environment_api = SimpleNamespace(aws_api=SimpleNamespace(cloudtrail_client=CloudTrailClient()),
                                      region=Region.get_region("us-east-1"))
    events, report = CloudtrailAPI(CloudtrailAPIConfigurationPolicy(), environment_api).lookup_events_in_regions(
        START, END, regions=["us-east-1", "me-south-1"], timeout_seconds=0.5)
    assert [event["event_id"] for event in events] == ["id-us-east-1"]
    assert report["skipped_regions"] == {"me-south-1": "Timed out after 0.5 seconds"}


@pytest.mark.unit
def test_parse_event_read_only_from_item_when_detail_missing() -> None:
    event = CloudtrailAPI.parse_event({"EventId": "id-horey", "ReadOnly": "true", "CloudTrailEvent": "{}"})
    assert event["read_only"] is True and "parse_error" not in event
    assert CloudtrailAPI.log_group_name_from_arn(LOG_GROUP_ARN) == "log-group-horey"
    assert CloudtrailAPI.log_group_name_from_arn(None) is None
