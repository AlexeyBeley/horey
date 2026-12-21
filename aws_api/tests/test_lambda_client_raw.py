"""
Testing the read-only *_raw methods of the Lambda client. Offline: the boto3 Lambda client is stubbed.

"""

import boto3
import pytest
from botocore.stub import Stubber

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.aws_clients.lambda_client import LambdaClient
from horey.aws_api.base_entities.region import Region

# pylint: disable= missing-function-docstring

REGION = Region.get_region("us-east-1")
FUNCTION_ARN = "arn:aws:lambda:us-east-1:000000000000:function:function-horey"


@pytest.fixture(name="stubbed_client")
def fixture_stubbed_client(monkeypatch: pytest.MonkeyPatch):
    """
    LambdaClient whose session client is a stubbed boto3 Lambda client.
    """

    session_client = boto3.client("lambda", region_name="us-east-1", aws_access_key_id="horey",
                                  aws_secret_access_key="horey")
    stubber = Stubber(session_client)
    client = LambdaClient()
    monkeypatch.setattr(client, "get_session_client", lambda region=None: session_client)
    with stubber:
        yield client, stubber
    stubber.assert_no_pending_responses()


@pytest.mark.unit
def test_get_function_raw(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("get_function", {
        "Configuration": {"FunctionName": "function-horey", "FunctionArn": f"{FUNCTION_ARN}:3", "Version": "3"},
        "Code": {"RepositoryType": "S3", "Location": "https://horey.com/code.zip"}},
                         {"FunctionName": "function-horey", "Qualifier": "3"})
    response = client.get_function_raw(REGION, {"FunctionName": "function-horey", "Qualifier": "3"})
    assert response["Configuration"]["Version"] == "3" and "ResponseMetadata" not in response


@pytest.mark.unit
def test_get_function_configuration_raw(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("get_function_configuration", {"FunctionName": "function-horey", "Runtime": "nodejs20.x"},
                         {"FunctionName": FUNCTION_ARN})
    assert client.get_function_configuration_raw(REGION, {"FunctionName": FUNCTION_ARN}) == {
        "FunctionName": "function-horey", "Runtime": "nodejs20.x"}


@pytest.mark.unit
def test_get_function_raw_not_found(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_client_error("get_function", service_error_code="ResourceNotFoundException",
                             service_message="Function not found", http_status_code=404)
    with pytest.raises(AWSAPIError, match=r"ResourceNotFoundException \(not_found\) calling lambda get_function"):
        client.get_function_raw(REGION, {"FunctionName": "function-horey"})


@pytest.mark.unit
def test_yield_list_versions_by_function_raw_paginates(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("list_versions_by_function", {"Versions": [{"Version": "$LATEST"}, {"Version": "1"}],
                                                       "NextMarker": "marker-horey"},
                         {"FunctionName": "function-horey"})
    stubber.add_response("list_versions_by_function", {"Versions": [{"Version": "2"}]},
                         {"FunctionName": "function-horey", "Marker": "marker-horey"})
    versions = client.yield_list_versions_by_function_raw(REGION, {"FunctionName": "function-horey"})
    assert [item["Version"] for item in versions] == ["$LATEST", "1", "2"]
