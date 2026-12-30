"""
Testing the read-only *_raw methods of the CloudFront client. Offline: the boto3 CloudFront client is stubbed.

"""

import io

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.aws_clients.cloudfront_client import CloudfrontClient
from horey.aws_api.base_entities.region import Region

# pylint: disable= missing-function-docstring

REGION = Region.get_region("us-east-1")


def distribution_summary(distribution_id: str) -> dict:
    return {"Id": distribution_id, "ARN": f"arn:aws:cloudfront::000000000000:distribution/{distribution_id}",
            "Status": "Deployed", "LastModifiedTime": "2026-12-16T10:00:00Z", "DomainName": "d111.cloudfront.net",
            "Aliases": {"Quantity": 0}, "Origins": {"Quantity": 1, "Items": [{"Id": "origin-horey",
                                                                               "DomainName": "horey.com"}]},
            "DefaultCacheBehavior": {"TargetOriginId": "origin-horey", "ViewerProtocolPolicy": "allow-all"},
            "CacheBehaviors": {"Quantity": 0}, "CustomErrorResponses": {"Quantity": 0}, "Comment": "",
            "PriceClass": "PriceClass_All", "Enabled": True,
            "ViewerCertificate": {"CloudFrontDefaultCertificate": True},
            "Restrictions": {"GeoRestriction": {"RestrictionType": "none", "Quantity": 0}}, "WebACLId": "",
            "HttpVersion": "http2", "IsIPV6Enabled": True, "Staging": False}


@pytest.fixture(name="stubbed_client")
def fixture_stubbed_client(monkeypatch: pytest.MonkeyPatch):
    """
    CloudfrontClient whose session client is a stubbed boto3 CloudFront client.
    """

    session_client = boto3.client("cloudfront", region_name="us-east-1", aws_access_key_id="horey",
                                  aws_secret_access_key="horey")
    stubber = Stubber(session_client)
    client = CloudfrontClient()
    monkeypatch.setattr(client, "get_session_client", lambda region=None: session_client)
    with stubber:
        yield client, stubber
    stubber.assert_no_pending_responses()


@pytest.mark.unit
def test_yield_list_distributions_raw_follows_next_marker(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("list_distributions", {"DistributionList": {
        "Marker": "", "NextMarker": "marker-horey", "MaxItems": 1, "IsTruncated": True, "Quantity": 1,
        "Items": [distribution_summary("E1HOREY")]}}, {})
    stubber.add_response("list_distributions", {"DistributionList": {
        "Marker": "marker-horey", "MaxItems": 1, "IsTruncated": False, "Quantity": 1,
        "Items": [distribution_summary("E2HOREY")]}}, {"Marker": "marker-horey"})
    assert [item["Id"] for item in client.yield_list_distributions_raw(REGION)] == ["E1HOREY", "E2HOREY"]


@pytest.mark.unit
def test_yield_list_distributions_raw_empty_and_stops_when_the_caller_stops(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("list_distributions", {"DistributionList": {
        "Marker": "", "MaxItems": 100, "IsTruncated": False, "Quantity": 0}}, {})
    assert not list(client.yield_list_distributions_raw(REGION))
    stubber.add_response("list_distributions", {"DistributionList": {
        "Marker": "", "NextMarker": "marker-horey", "MaxItems": 2, "IsTruncated": True, "Quantity": 2,
        "Items": [distribution_summary("E1HOREY"), distribution_summary("E2HOREY")]}}, {})
    distributions = client.yield_list_distributions_raw(REGION)
    assert next(distributions)["Id"] == "E1HOREY"
    distributions.close()


@pytest.mark.unit
def test_get_distribution_raw_strips_response_metadata(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("get_distribution", {"ETag": "etag-horey", "Distribution": {
        "Id": "E1HOREY", "ARN": "arn:aws:cloudfront::000000000000:distribution/E1HOREY", "Status": "Deployed",
        "LastModifiedTime": "2026-12-16T10:00:00Z", "InProgressInvalidationBatches": 0,
        "DomainName": "d111.cloudfront.net",
        "DistributionConfig": {"CallerReference": "horey",
                               "Origins": {"Quantity": 1, "Items": [{"Id": "origin-horey", "DomainName": "horey.com"}]},
                               "DefaultCacheBehavior": {"TargetOriginId": "origin-horey",
                                                        "ViewerProtocolPolicy": "allow-all"},
                               "Comment": "", "Enabled": True}}}, {"Id": "E1HOREY"})
    response = client.get_distribution_raw(REGION, {"Id": "E1HOREY"})
    assert response["ETag"] == "etag-horey" and response["Distribution"]["Id"] == "E1HOREY"
    assert "ResponseMetadata" not in response


@pytest.mark.unit
def test_get_distribution_raw_not_found(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_client_error("get_distribution", service_error_code="NoSuchDistribution",
                             service_message="The specified distribution does not exist.", http_status_code=404)
    with pytest.raises(AWSAPIError, match=r"NoSuchDistribution \(not_found\) calling cloudfront get_distribution"):
        client.get_distribution_raw(REGION, {"Id": "E404HOREY"})


@pytest.mark.unit
def test_yield_list_response_headers_policies_raw_follows_next_marker(stubbed_client):
    client, stubber = stubbed_client

    def policy(policy_id: str) -> dict:
        return {"Type": "custom", "ResponseHeadersPolicy": {
            "Id": policy_id, "LastModifiedTime": "2026-12-16T10:00:00Z",
            "ResponseHeadersPolicyConfig": {"Name": f"rhp-{policy_id}"}}}

    stubber.add_response("list_response_headers_policies", {"ResponseHeadersPolicyList": {
        "NextMarker": "marker-horey", "MaxItems": 1, "Quantity": 1, "Items": [policy("p1")]}}, {"Type": "custom"})
    stubber.add_response("list_response_headers_policies", {"ResponseHeadersPolicyList": {
        "MaxItems": 1, "Quantity": 1, "Items": [policy("p2")]}}, {"Type": "custom", "Marker": "marker-horey"})
    policies = client.yield_list_response_headers_policies_raw(REGION, {"Type": "custom"})
    assert [item["ResponseHeadersPolicy"]["Id"] for item in policies] == ["p1", "p2"]


@pytest.mark.unit
@pytest.mark.parametrize("method, operation, response", [
    ("get_response_headers_policy_raw", "get_response_headers_policy",
     {"ETag": "etag-horey", "ResponseHeadersPolicy": {"Id": "id-horey", "LastModifiedTime": "2026-12-16T10:00:00Z",
                                                      "ResponseHeadersPolicyConfig": {"Name": "rhp-horey"}}}),
    ("get_cache_policy_raw", "get_cache_policy",
     {"ETag": "etag-horey", "CachePolicy": {"Id": "id-horey", "LastModifiedTime": "2026-12-16T10:00:00Z",
                                            "CachePolicyConfig": {"Name": "cp-horey", "MinTTL": 1}}}),
    ("get_origin_request_policy_raw", "get_origin_request_policy",
     {"ETag": "etag-horey", "OriginRequestPolicy": {
         "Id": "id-horey", "LastModifiedTime": "2026-12-16T10:00:00Z",
         "OriginRequestPolicyConfig": {"Name": "orp-horey", "HeadersConfig": {"HeaderBehavior": "none"},
                                       "CookiesConfig": {"CookieBehavior": "none"},
                                       "QueryStringsConfig": {"QueryStringBehavior": "none"}}}})])
def test_get_policy_raw(stubbed_client, method: str, operation: str, response: dict):
    client, stubber = stubbed_client
    stubber.add_response(operation, response, {"Id": "id-horey"})
    result = getattr(client, method)(REGION, {"Id": "id-horey"})
    assert result["ETag"] == "etag-horey" and "ResponseMetadata" not in result


@pytest.mark.unit
def test_list_tags_for_resource_raw(stubbed_client):
    client, stubber = stubbed_client
    resource = "arn:aws:cloudfront::000000000000:distribution/E1HOREY"
    stubber.add_response("list_tags_for_resource", {"Tags": {"Items": [{"Key": "Name", "Value": "cf-horey"}]}},
                         {"Resource": resource})
    assert client.list_tags_for_resource_raw(REGION, {"Resource": resource}) == {
        "Tags": {"Items": [{"Key": "Name", "Value": "cf-horey"}]}}


@pytest.mark.unit
def test_get_function_raw_reads_the_code_stream(stubbed_client):
    client, stubber = stubbed_client
    code = b"function handler(event) { return event.request; }"
    stubber.add_response("get_function", {"FunctionCode": StreamingBody(io.BytesIO(code), len(code)),
                                          "ETag": "etag-horey", "ContentType": "application/octet-stream"},
                         {"Name": "function-horey", "Stage": "LIVE"})
    response = client.get_function_raw(REGION, {"Name": "function-horey", "Stage": "LIVE"})
    assert response["FunctionCode"] == code and response["ETag"] == "etag-horey"


@pytest.mark.unit
def test_describe_function_raw(stubbed_client):
    client, stubber = stubbed_client
    stubber.add_response("describe_function", {"ETag": "etag-horey", "FunctionSummary": {
        "Name": "function-horey", "Status": "DEPLOYED",
        "FunctionConfig": {"Comment": "", "Runtime": "cloudfront-js-2.0"},
        "FunctionMetadata": {"FunctionARN": "arn:aws:cloudfront::000000000000:function/function-horey",
                             "Stage": "LIVE", "LastModifiedTime": "2026-12-16T10:00:00Z"}}},
                         {"Name": "function-horey", "Stage": "LIVE"})
    response = client.describe_function_raw(REGION, {"Name": "function-horey", "Stage": "LIVE"})
    assert response["FunctionSummary"]["FunctionConfig"]["Runtime"] == "cloudfront-js-2.0"
