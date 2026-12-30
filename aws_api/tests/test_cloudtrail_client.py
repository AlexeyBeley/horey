"""
Testing CloudTrail client. Offline: the boto3 CloudTrail client is stubbed.

"""

import datetime
import json

import boto3
import pytest
from botocore.stub import Stubber

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.aws_clients.cloudtrail_client import CloudTrailClient
from horey.aws_api.base_entities.region import Region

# pylint: disable= missing-function-docstring

REGION = Region.get_region("us-east-1")
START = datetime.datetime(2026, 12, 16, 9, 0, tzinfo=datetime.timezone.utc)
END = datetime.datetime(2026, 12, 16, 10, 0, tzinfo=datetime.timezone.utc)
TRAIL_ARN = "arn:aws:cloudtrail:us-east-1:000000000000:trail/trail-horey"


def event(event_id: str, event_name: str = "CreateUser", username: str = "user-horey",
          resource_name: str = "resource-horey") -> dict:
    return {"EventId": event_id, "EventName": event_name, "ReadOnly": "false", "AccessKeyId": "key-horey",
            "EventTime": END, "EventSource": "iam.amazonaws.com", "Username": username,
            "Resources": [{"ResourceType": "AWS::IAM::User", "ResourceName": resource_name}],
            "CloudTrailEvent": json.dumps({"eventID": event_id})}


@pytest.fixture(name="stubbed_client")
def fixture_stubbed_client(monkeypatch: pytest.MonkeyPatch):
    """
    CloudTrailClient whose session client is a stubbed boto3 CloudTrail client.
    """

    session_client = boto3.client("cloudtrail", region_name="us-east-1", aws_access_key_id="horey",
                                  aws_secret_access_key="horey")
    stubber = Stubber(session_client)
    client = CloudTrailClient()
    monkeypatch.setattr(client, "get_session_client", lambda region=None: session_client)
    with stubber:
        yield client, stubber
    stubber.assert_no_pending_responses()


@pytest.mark.unit
def test_yield_events_raw_paginates(stubbed_client):
    client, stubber = stubbed_client
    request = {"StartTime": START, "EndTime": END, "MaxResults": 50}
    stubber.add_response("lookup_events", {"Events": [event("id-1"), event("id-2")], "NextToken": "token-horey"},
                         request)
    stubber.add_response("lookup_events", {"Events": [event("id-3")]}, {**request, "NextToken": "token-horey"})
    assert [item["EventId"] for item in client.yield_events_raw(REGION, filters_req=request)] == \
        ["id-1", "id-2", "id-3"]


@pytest.mark.unit
def test_yield_events_raw_stops_requesting_when_the_caller_stops(stubbed_client):
    client, stubber = stubbed_client
    request = {"StartTime": START, "EndTime": END}
    stubber.add_response("lookup_events", {"Events": [event("id-1"), event("id-2")], "NextToken": "token-horey"},
                         request)
    events = client.yield_events_raw(REGION, filters_req=request)
    assert next(events)["EventId"] == "id-1"
    events.close()


@pytest.mark.unit
def test_yield_events_raw_raises_at_once(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_client_error("lookup_events", service_error_code="InvalidLookupAttributesException",
                             service_message="message-horey")
    with pytest.raises(AWSAPIError, match=r"InvalidLookupAttributesException \(invalid_request\) calling cloudtrail lookup_events"):
        list(client.yield_events_raw(REGION, filters_req={"StartTime": START}))


@pytest.mark.unit
def test_yield_events_matching_raw_sends_the_most_selective_attribute(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("lookup_events", {"Events": [
        event("id-1", event_name="CreateUser"), event("id-2", event_name="DeleteUser"),
        event("id-3", event_name="CreateUser", resource_name="other-horey")]}, {
        "StartTime": START, "EndTime": END, "MaxResults": 50,
        "LookupAttributes": [{"AttributeKey": "Username", "AttributeValue": "user-horey"}]})
    events = client.yield_events_matching_raw(REGION, START, END, attributes={
        "EventName": "CreateUser", "Username": "user-horey", "ResourceName": "resource-horey", "EventSource": ""})
    assert [item["EventId"] for item in events] == ["id-1"]


@pytest.mark.unit
def test_yield_events_matching_raw_read_only_alone_is_the_lookup_attribute(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("lookup_events", {"Events": []}, {
        "StartTime": START, "MaxResults": 50,
        "LookupAttributes": [{"AttributeKey": "ReadOnly", "AttributeValue": "false"}]})
    assert not list(client.yield_events_matching_raw(REGION, START, attributes={"ReadOnly": "false"}))


@pytest.mark.unit
def test_yield_events_matching_raw_refuses_unknown_attributes():
    with pytest.raises(ValueError, match="Unknown lookup attributes"):
        list(CloudTrailClient().yield_events_matching_raw(REGION, START, attributes={"UserName": "user-horey"}))


@pytest.mark.unit
def test_get_lookup_attribute_order():
    assert CloudTrailClient.get_lookup_attribute({"EventName": "a", "AccessKeyId": "b"}) == ("AccessKeyId", "b")
    assert CloudTrailClient.get_lookup_attribute({"ReadOnly": "true", "ResourceType": "c"}) == ("ResourceType", "c")
    assert CloudTrailClient.get_lookup_attribute({"EventName": ""}) is None


@pytest.mark.unit
def test_describe_trails_and_status(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("describe_trails", {"trailList": [{"Name": "trail-horey", "TrailARN": TRAIL_ARN}]},
                         {"includeShadowTrails": False})
    stubber.add_response("get_trail_status", {"IsLogging": True, "LatestDeliveryTime": END}, {"Name": TRAIL_ARN})
    trails = client.describe_trails_raw(REGION, filters_req={"includeShadowTrails": False})
    assert trails == [{"Name": "trail-horey", "TrailARN": TRAIL_ARN}]
    assert client.get_trail_status_raw(REGION, TRAIL_ARN) == {"IsLogging": True, "LatestDeliveryTime": END}
