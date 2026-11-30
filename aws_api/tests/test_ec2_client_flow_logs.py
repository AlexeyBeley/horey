"""
Testing EC2 client VPC flow logs. Offline: the boto3 EC2 client is stubbed.

"""

import boto3
import pytest
from botocore.stub import Stubber

from horey.aws_api.aws_clients.ec2_client import EC2Client
from horey.aws_api.aws_services_entities.vpc_flow_log import VPCFlowLog
from horey.aws_api.base_entities.region import Region

# pylint: disable= missing-function-docstring

FLOW_LOG_DICT = {
    "FlowLogId": "fl-horey",
    "FlowLogStatus": "ACTIVE",
    "DeliverLogsStatus": "SUCCESS",
    "ResourceId": "vpc-horey",
    "TrafficType": "ALL",
    "LogDestinationType": "s3",
    "LogDestination": "arn:aws:s3:::bucket-horey/flow-logs/",
    "LogFormat": "${version} ${account-id} ${interface-id}",
    "MaxAggregationInterval": 600,
    "Tags": [{"Key": "Name", "Value": "flow-log-horey"}],
}


@pytest.fixture(name="stubbed_client")
def fixture_stubbed_client(monkeypatch: pytest.MonkeyPatch):
    """
    EC2Client whose session client is a stubbed boto3 EC2 client.
    """

    session_client = boto3.client("ec2", region_name="us-east-1", aws_access_key_id="horey",
                                  aws_secret_access_key="horey")
    stubber = Stubber(session_client)
    client = EC2Client()
    monkeypatch.setattr(client, "get_session_client", lambda region=None: session_client)
    monkeypatch.setattr(client, "clear_cache", lambda *args, **kwargs: True)
    with stubber:
        yield client, stubber
    stubber.assert_no_pending_responses()


def make_flow_log(**attributes) -> VPCFlowLog:
    flow_log = VPCFlowLog({})
    flow_log.region = Region.get_region("us-east-1")
    flow_log.resource_id = "vpc-horey"
    flow_log.traffic_type = "ALL"
    flow_log.log_destination_type = "s3"
    flow_log.log_destination = "arn:aws:s3:::bucket-horey/flow-logs/"
    for name, value in attributes.items():
        setattr(flow_log, name, value)
    return flow_log


@pytest.mark.unit
def test_flow_log_from_raw_response():
    flow_log = VPCFlowLog(FLOW_LOG_DICT)
    assert flow_log.id == "fl-horey"
    assert flow_log.resource_id == "vpc-horey"
    assert flow_log.log_destination_type == "s3"
    assert flow_log.max_aggregation_interval == 600
    assert flow_log.name == "flow-log-horey"


@pytest.mark.unit
@pytest.mark.parametrize("resource_id, resource_type", [
    ("vpc-horey", "VPC"),
    ("subnet-horey", "Subnet"),
    ("eni-horey", "NetworkInterface"),
    ("tgw-horey", "TransitGateway"),
    ("tgw-attach-horey", "TransitGatewayAttachment"),
])
def test_flow_log_resource_type(resource_id: str, resource_type: str):
    assert make_flow_log(resource_id=resource_id).get_resource_type() == resource_type


@pytest.mark.unit
def test_flow_log_resource_type_unknown():
    with pytest.raises(ValueError, match="resource_type"):
        make_flow_log(resource_id="horey-unknown").get_resource_type()
    assert make_flow_log(resource_id="horey-unknown", resource_type="VPC").get_resource_type() == "VPC"


@pytest.mark.unit
def test_flow_log_generate_create_request():
    flow_log = make_flow_log(max_aggregation_interval=60, tags=[{"Key": "Name", "Value": "flow-log-horey"}])
    assert flow_log.generate_create_request() == {
        "ResourceIds": ["vpc-horey"],
        "ResourceType": "VPC",
        "TrafficType": "ALL",
        "LogDestinationType": "s3",
        "LogDestination": "arn:aws:s3:::bucket-horey/flow-logs/",
        "MaxAggregationInterval": 60,
        "TagSpecifications": [{"ResourceType": "vpc-flow-log",
                               "Tags": [{"Key": "Name", "Value": "flow-log-horey"}]}],
    }


@pytest.mark.unit
def test_flow_log_generate_create_request_log_group_name():
    flow_log = make_flow_log(log_destination_type=None, log_destination=None, log_group_name="log-group-horey",
                             deliver_logs_permission_arn="arn:aws:iam::123456789012:role/role-horey")
    request = flow_log.generate_create_request()
    assert request["LogGroupName"] == "log-group-horey"
    assert request["DeliverLogsPermissionArn"] == "arn:aws:iam::123456789012:role/role-horey"
    assert "LogDestination" not in request


@pytest.mark.unit
def test_flow_log_is_same_configuration():
    existing = VPCFlowLog(FLOW_LOG_DICT)
    assert make_flow_log().is_same_configuration(existing)
    assert not make_flow_log(traffic_type="REJECT").is_same_configuration(existing)
    assert not make_flow_log(log_destination="arn:aws:s3:::other-horey/").is_same_configuration(existing)


@pytest.mark.unit
def test_get_region_flow_logs(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("describe_flow_logs", {"FlowLogs": [FLOW_LOG_DICT]},
                         {"Filters": [{"Name": "resource-id", "Values": ["vpc-horey"]}]})
    flow_logs = list(client.yield_flow_logs_raw(
        Region.get_region("us-east-1"), filters_req={"Filters": [{"Name": "resource-id", "Values": ["vpc-horey"]}]}))
    assert flow_logs == [FLOW_LOG_DICT]


@pytest.mark.unit
def test_provision_flow_log_existing(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("describe_flow_logs", {"FlowLogs": [FLOW_LOG_DICT]},
                         {"Filters": [{"Name": "resource-id", "Values": ["vpc-horey"]}]})
    flow_log = make_flow_log()
    client.provision_flow_log(flow_log)
    assert flow_log.id == "fl-horey"


@pytest.mark.unit
def test_provision_flow_log_creates(stubbed_client):
    client, stubber = stubbed_client
    flow_log = make_flow_log()
    stubber.add_response("describe_flow_logs", {"FlowLogs": []},
                         {"Filters": [{"Name": "resource-id", "Values": ["vpc-horey"]}]})
    stubber.add_response("create_flow_logs", {"FlowLogIds": ["fl-horey"], "Unsuccessful": []},
                         flow_log.generate_create_request())
    stubber.add_response("describe_flow_logs", {"FlowLogs": [FLOW_LOG_DICT]}, {"FlowLogIds": ["fl-horey"]})
    client.provision_flow_log(flow_log)
    assert flow_log.id == "fl-horey"
    assert flow_log.flow_log_status == "ACTIVE"


@pytest.mark.unit
def test_create_flow_logs_unsuccessful_raises(stubbed_client):
    client, stubber = stubbed_client
    request = make_flow_log().generate_create_request()
    stubber.add_response("create_flow_logs", {"FlowLogIds": [], "Unsuccessful": [
        {"ResourceId": "vpc-horey", "Error": {"Code": "FlowLogAlreadyExists", "Message": "horey exists"}}]}, request)
    with pytest.raises(RuntimeError, match="FlowLogAlreadyExists horey exists"):
        client.create_flow_logs_raw(Region.get_region("us-east-1"), request)


@pytest.mark.unit
def test_dispose_flow_logs_one_request_per_region(stubbed_client):
    client, stubber = stubbed_client
    flow_logs = [make_flow_log(id="fl-horey"), make_flow_log(id="fl-horey-2")]
    stubber.add_response("delete_flow_logs", {"Unsuccessful": []}, {"FlowLogIds": ["fl-horey", "fl-horey-2"]})
    client.dispose_flow_logs(flow_logs)


@pytest.mark.unit
def test_delete_flow_logs_unsuccessful_raises(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("delete_flow_logs", {"Unsuccessful": [
        {"ResourceId": "fl-horey", "Error": {"Code": "InvalidFlowLogId.NotFound", "Message": "horey missing"}}]},
                         {"FlowLogIds": ["fl-horey"]})
    with pytest.raises(RuntimeError, match="InvalidFlowLogId.NotFound"):
        client.delete_flow_logs_raw(Region.get_region("us-east-1"), {"FlowLogIds": ["fl-horey"]})


@pytest.mark.unit
def test_get_flow_logs_integration_template(stubbed_client):
    client, stubber = stubbed_client
    flow_log = make_flow_log(id="fl-horey")
    stubber.add_response("get_flow_logs_integration_template", {"Result": "https://horey.com/template-horey"}, {
        "FlowLogId": "fl-horey",
        "ConfigDeliveryS3DestinationArn": "arn:aws:s3:::bucket-horey/templates/",
        "IntegrateServices": {"AthenaIntegrations": [
            {"IntegrationResultS3DestinationArn": "arn:aws:s3:::bucket-horey/athena/",
             "PartitionLoadFrequency": "none"}]},
    })
    assert client.get_flow_logs_integration_template(
        flow_log, "arn:aws:s3:::bucket-horey/templates/",
        "arn:aws:s3:::bucket-horey/athena/") == "https://horey.com/template-horey"
