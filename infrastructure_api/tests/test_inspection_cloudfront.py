"""
Read-only CloudFront inspection tools: distributions, diagnostics, policies, CloudFront Functions. AWS stubbed with
botocore Stubber. Also: the IAM policy and the registration of the CloudFront / Lambda / HTTP probe tools.
"""

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from inspection_stubs import (NOW, StubbedAWS, arn, call, call_error, fixture_aws,  # pylint: disable= unused-import
                              fixture_mcp_server)
from mcp.server.mcpserver import MCPServer

from horey.infrastructure_api.cloudfront_inspection_api import CloudFrontInspectionAPI
from horey.infrastructure_api.inspection_apis import FORBIDDEN_IAM_ACTIONS, get_read_only_iam_policy
from horey.infrastructure_api.mcp_tools import register_mcp_tools
from horey.infrastructure_api.mcp_tools.cloudfront_inspection_api_mcp_tools import CloudFrontInspectionAPIMCPTools
from horey.infrastructure_api.mcp_tools.http_probe_api_mcp_tools import HTTPProbeAPIMCPTools
from horey.infrastructure_api.mcp_tools.lambda_inspection_api_mcp_tools import LambdaInspectionAPIMCPTools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

DISTRIBUTION_ID = "E1HOREY0000001"
DISTRIBUTION_ARN = f"arn:aws:cloudfront::000000000000:distribution/{DISTRIBUTION_ID}"
CERT_ARN = arn("acm", "certificate/12345678-1234-1234-1234-123456789012")
LAMBDA_ARN = "arn:aws:lambda:us-east-1:000000000000:function:headers-horey:7"
FUNCTION_ARN = "arn:aws:cloudfront::000000000000:function/rewrite-horey"
S3_DOMAIN = "bucket-horey.s3.us-east-1.amazonaws.com"


def summary(distribution_id: str = DISTRIBUTION_ID, domain: str = "d111.cloudfront.net",
            aliases: tuple[str, ...] = ("app.horey.com",), comment: str = "", lambda_edge: bool = False) -> dict[str, Any]:
    default_behavior: dict[str, Any] = {"TargetOriginId": "s3-horey", "ViewerProtocolPolicy": "redirect-to-https"}
    if lambda_edge:
        default_behavior["LambdaFunctionAssociations"] = {"Quantity": 1, "Items": [
            {"LambdaFunctionARN": LAMBDA_ARN, "EventType": "viewer-response"}]}
    return {"Id": distribution_id, "ARN": f"arn:aws:cloudfront::000000000000:distribution/{distribution_id}",
            "Status": "Deployed", "LastModifiedTime": NOW, "DomainName": domain,
            "Aliases": {"Quantity": len(aliases), "Items": list(aliases)},
            "Origins": {"Quantity": 1, "Items": [{"Id": "s3-horey", "DomainName": S3_DOMAIN}]},
            "DefaultCacheBehavior": default_behavior, "CacheBehaviors": {"Quantity": 0},
            "CustomErrorResponses": {"Quantity": 0}, "Comment": comment, "PriceClass": "PriceClass_100",
            "Enabled": True, "ViewerCertificate": {"ACMCertificateArn": CERT_ARN, "SSLSupportMethod": "sni-only",
                                                   "MinimumProtocolVersion": "TLSv1.2_2021",
                                                   "CertificateSource": "acm"},
            "Restrictions": {"GeoRestriction": {"RestrictionType": "none", "Quantity": 0}}, "WebACLId": "",
            "HttpVersion": "http2and3", "IsIPV6Enabled": True, "Staging": False}


def list_response(*items: dict[str, Any], next_marker: str = "") -> dict[str, Any]:
    distribution_list: dict[str, Any] = {"Marker": "", "MaxItems": 100, "IsTruncated": bool(next_marker),
                                         "Quantity": len(items), "Items": list(items)}
    if next_marker:
        distribution_list["NextMarker"] = next_marker
    return {"DistributionList": distribution_list}


def legacy_behavior(**extra: Any) -> dict[str, Any]:
    return {"TargetOriginId": "s3-horey", "ViewerProtocolPolicy": "redirect-to-https",
            "AllowedMethods": {"Quantity": 3, "Items": ["GET", "HEAD", "OPTIONS"],
                               "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
            "ForwardedValues": {"QueryString": False, "Cookies": {"Forward": "none"},
                                "Headers": {"Quantity": 2, "Items": ["Origin", "Access-Control-Request-Method"]}},
            "MinTTL": 0, "DefaultTTL": 86400, "MaxTTL": 31536000, "Compress": True, **extra}


def distribution(default_behavior: dict[str, Any] | None = None, cache_behaviors: list[dict[str, Any]] | None = None,
                 aliases: tuple[str, ...] = ("app.horey.com",)) -> dict[str, Any]:
    return {"ETag": "etag-horey", "Distribution": {
        "Id": DISTRIBUTION_ID, "ARN": DISTRIBUTION_ARN, "Status": "Deployed", "LastModifiedTime": NOW,
        "InProgressInvalidationBatches": 0, "DomainName": "d111.cloudfront.net",
        "DistributionConfig": {
            "CallerReference": "horey", "Aliases": {"Quantity": len(aliases), "Items": list(aliases)},
            "DefaultRootObject": "index.html",
            "Origins": {"Quantity": 2, "Items": [
                {"Id": "s3-horey", "DomainName": S3_DOMAIN, "OriginPath": "",
                 "S3OriginConfig": {"OriginAccessIdentity": ""}, "OriginAccessControlId": "oac-horey",
                 "CustomHeaders": {"Quantity": 0}},
                {"Id": "api-horey", "DomainName": "api.horey.com", "OriginPath": "/v1",
                 "CustomHeaders": {"Quantity": 1, "Items": [{"HeaderName": "X-Origin-Verify",
                                                             "HeaderValue": "shared-secret-horey"}]},
                 "CustomOriginConfig": {"HTTPPort": 80, "HTTPSPort": 443, "OriginProtocolPolicy": "https-only",
                                        "OriginSslProtocols": {"Quantity": 1, "Items": ["TLSv1.2"]}},
                 "ConnectionAttempts": 3, "ConnectionTimeout": 10}]},
            "DefaultCacheBehavior": default_behavior or legacy_behavior(),
            "CacheBehaviors": {"Quantity": len(cache_behaviors or []), "Items": cache_behaviors or []},
            "CustomErrorResponses": {"Quantity": 1, "Items": [{"ErrorCode": 403, "ResponsePagePath": "/index.html",
                                                               "ResponseCode": "200", "ErrorCachingMinTTL": 10}]},
            "Comment": "site-horey",
            "Logging": {"Enabled": False, "IncludeCookies": False, "Bucket": "", "Prefix": ""},
            "PriceClass": "PriceClass_100", "Enabled": True,
            "ViewerCertificate": {"ACMCertificateArn": CERT_ARN, "SSLSupportMethod": "sni-only",
                                  "MinimumProtocolVersion": "TLSv1.2_2021", "CertificateSource": "acm"},
            "Restrictions": {"GeoRestriction": {"RestrictionType": "none", "Quantity": 0}}, "WebACLId": "",
            "HttpVersion": "http2", "IsIPV6Enabled": True}}}


def certificate(status: str = "ISSUED", names: tuple[str, ...] = ("horey.com", "*.horey.com")) -> dict[str, Any]:
    return {"Certificate": {"CertificateArn": CERT_ARN, "DomainName": names[0], "SubjectAlternativeNames": list(names),
                            "Status": status, "NotAfter": NOW}}


def cache_policy(policy_id: str, name: str, headers: tuple[str, ...] = ()) -> dict[str, Any]:
    headers_config: dict[str, Any] = {"HeaderBehavior": "whitelist" if headers else "none"}
    if headers:
        headers_config["Headers"] = {"Quantity": len(headers), "Items": list(headers)}
    return {"ETag": "etag-horey", "CachePolicy": {"Id": policy_id, "LastModifiedTime": NOW, "CachePolicyConfig": {
        "Name": name, "MinTTL": 1, "DefaultTTL": 86400, "MaxTTL": 31536000,
        "ParametersInCacheKeyAndForwardedToOrigin": {
            "EnableAcceptEncodingGzip": True, "EnableAcceptEncodingBrotli": True, "HeadersConfig": headers_config,
            "CookiesConfig": {"CookieBehavior": "none"}, "QueryStringsConfig": {"QueryStringBehavior": "none"}}}}}


def origin_request_policy(policy_id: str, name: str, behavior: str = "whitelist",
                          headers: tuple[str, ...] = ()) -> dict[str, Any]:
    headers_config: dict[str, Any] = {"HeaderBehavior": behavior}
    if headers:
        headers_config["Headers"] = {"Quantity": len(headers), "Items": list(headers)}
    return {"ETag": "etag-horey", "OriginRequestPolicy": {"Id": policy_id, "LastModifiedTime": NOW,
                                                          "OriginRequestPolicyConfig": {
        "Name": name, "HeadersConfig": headers_config, "CookiesConfig": {"CookieBehavior": "none"},
        "QueryStringsConfig": {"QueryStringBehavior": "none"}}}}


def response_headers_policy(policy_id: str = "rhp-horey", cors: bool = True) -> dict[str, Any]:
    config: dict[str, Any] = {
        "Name": "rhp-horey", "Comment": "site headers",
        "SecurityHeadersConfig": {
            "FrameOptions": {"Override": True, "FrameOption": "SAMEORIGIN"},
            "ContentSecurityPolicy": {"Override": True, "ContentSecurityPolicy": "frame-ancestors 'self'"},
            "StrictTransportSecurity": {"Override": True, "IncludeSubdomains": True, "Preload": False,
                                        "AccessControlMaxAgeSec": 31536000},
            "ReferrerPolicy": {"Override": True, "ReferrerPolicy": "strict-origin-when-cross-origin"},
            "XSSProtection": {"Override": True, "Protection": True, "ModeBlock": True},
            "ContentTypeOptions": {"Override": True}},
        "CustomHeadersConfig": {"Quantity": 1, "Items": [{"Header": "X-Site", "Value": "horey", "Override": False}]}}
    if cors:
        config["CorsConfig"] = {
            "AccessControlAllowOrigins": {"Quantity": 1, "Items": ["https://horey.com"]},
            "AccessControlAllowHeaders": {"Quantity": 1, "Items": ["*"]},
            "AccessControlAllowMethods": {"Quantity": 2, "Items": ["GET", "OPTIONS"]},
            "AccessControlAllowCredentials": False, "AccessControlMaxAgeSec": 600, "OriginOverride": True}
    return {"ETag": "etag-horey", "ResponseHeadersPolicy": {"Id": policy_id, "LastModifiedTime": NOW,
                                                            "ResponseHeadersPolicyConfig": config}}


def add_get_distribution(aws: StubbedAWS, response: dict[str, Any], tags: list[dict[str, str]] | None = None) -> None:
    aws.add("cloudfront", "get_distribution", response, expected_params={"Id": DISTRIBUTION_ID})
    aws.add("cloudfront", "list_tags_for_resource", {"Tags": {"Items": tags or []}},
            expected_params={"Resource": DISTRIBUTION_ARN})


@pytest.fixture(name="mcp_server_eu")
def fixture_mcp_server_eu(tmp_path: Path) -> MCPServer:
    """
    MCP server whose only configuration is in eu-west-1: CloudFront calls must still go to us-east-1.
    """

    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    (configurations_dir_path / "infrastructure_api_configuration_eu_horey.json").write_text(json.dumps(
        {"region": "eu-west-1", "data_directory_path": str(tmp_path / "data")}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "infrastructure_api", configurations_dir_path))
    return mcp_server


# ---- list / find ----

@pytest.mark.unit
@pytest.mark.parametrize("arguments, expected", [
    ({"alias_contains": "APP.horey"}, ["E1HOREY0000001"]),
    ({"domain_contains": "d222"}, ["E2HOREY0000002"]),
    ({"domain_contains": "legacy site"}, ["E3HOREY0000003"]),
    ({"domain_contains": "horey.com"}, ["E1HOREY0000001", "E2HOREY0000002"]),
    ({}, ["E1HOREY0000001", "E2HOREY0000002", "E3HOREY0000003"])])
def test_cloudfront_list_distributions_filters(aws: StubbedAWS, mcp_server_eu: MCPServer, arguments: dict[str, Any],
                                               expected: list[str]) -> None:
    aws.add("cloudfront", "list_distributions", list_response(
        summary(lambda_edge=True), summary("E2HOREY0000002", "d222.cloudfront.net", ("static.horey.com",)),
        summary("E3HOREY0000003", "d333.cloudfront.net", (), comment="Legacy site")), expected_params={})
    result = call(mcp_server_eu, "cloudfront_list_distributions", arguments)
    assert [item["id"] for item in result["items"]] == expected
    assert aws.regions[-1] == ("cloudfront", "us-east-1")
    if "alias_contains" in arguments:
        item = result["items"][0]
        assert item["has_lambda_edge"] is True and item["aliases"] == ["app.horey.com"]
        assert item["certificate"]["acm_certificate_arn"] == CERT_ARN and item["origins"][0]["domain_name"] == S3_DOMAIN


@pytest.mark.unit
def test_cloudfront_list_distributions_truncated_across_pages(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudfront", "list_distributions", list_response(summary(), next_marker="marker-horey"),
            expected_params={})
    aws.add("cloudfront", "list_distributions", list_response(summary("E2HOREY0000002")),
            expected_params={"Marker": "marker-horey"})
    result = call(mcp_server, "cloudfront_list_distributions", {"limit": 1})
    assert result["count"] == 1 and result["truncated"] is True


@pytest.mark.unit
def test_cloudfront_list_distributions_empty(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudfront", "list_distributions", {"DistributionList": {"Marker": "", "MaxItems": 100,
                                                                      "IsTruncated": False, "Quantity": 0}})
    assert call(mcp_server, "cloudfront_list_distributions") == {"items": [], "count": 0, "truncated": False}


# ---- get_distribution ----

@pytest.mark.unit
def test_cloudfront_get_distribution_by_id(aws: StubbedAWS, mcp_server_eu: MCPServer) -> None:
    add_get_distribution(aws, distribution(), tags=[{"Key": "env_name", "Value": "development"}])
    aws.add("acm", "describe_certificate", certificate(), expected_params={"CertificateArn": CERT_ARN})
    result = call(mcp_server_eu, "cloudfront_get_distribution", {"distribution_id_or_domain_or_alias": DISTRIBUTION_ID})
    assert dict(aws.regions) == {"cloudfront": "us-east-1", "acm": "us-east-1"}
    assert result["id"] == DISTRIBUTION_ID and result["etag"] == "etag-horey" and result["aliases"] == ["app.horey.com"]
    assert result["tags"] == {"env_name": "development"} and result["default_root_object"] == "index.html"
    s3_origin, api_origin = result["origins"]
    assert s3_origin["type"] == "s3" and s3_origin["origin_access_control_id"] == "oac-horey"
    assert api_origin["type"] == "custom" and api_origin["custom_header_names"] == ["X-Origin-Verify"]
    assert api_origin["custom_origin_config"]["origin_ssl_protocols"] == ["TLSv1.2"]
    assert api_origin["custom_origin_config"]["https_port"] == 443
    behavior = result["default_cache_behavior"]
    assert behavior["path_pattern"] == "*" and behavior["allowed_methods"] == ["GET", "HEAD", "OPTIONS"]
    assert behavior["cached_methods"] == ["GET", "HEAD"]
    assert behavior["forwarded_values"] == {"query_string": False, "cookies": {"forward": "none"},
                                            "headers": ["Origin", "Access-Control-Request-Method"]}
    assert behavior["ttl"] == {"min": 0, "default": 86400, "max": 31536000}
    assert result["custom_error_responses"][0]["error_code"] == 403
    assert result["viewer_certificate"]["minimum_protocol_version"] == "TLSv1.2_2021"
    assert result["restrictions"] == {"geo_restriction": {"restriction_type": "none"}}
    diagnostics = result["diagnostics"]
    assert diagnostics["certificate_status"] == "ISSUED" and diagnostics["alias_covered_by_certificate"] is True
    assert diagnostics["origin_header_in_cache_key"] is True and diagnostics["forwards_origin_header"] is True
    assert diagnostics["cors_headers_source"] == "none" and diagnostics["errors"] == []
    assert diagnostics["s3_origin_cors_notes"] and "s3-horey" in diagnostics["s3_origin_cors_notes"][0]
    dumped = json.dumps(result)
    assert "shared-secret-horey" not in dumped and "***redacted***" not in dumped


@pytest.mark.unit
def test_cloudfront_get_distribution_redacts_custom_header_values() -> None:
    class FakeCloudfrontClient:  # pylint: disable= missing-class-docstring
        @staticmethod
        def get_distribution_raw(_region: Any, _request: dict[str, Any]) -> dict[str, Any]:
            return copy.deepcopy(distribution())

        @staticmethod
        def list_tags_for_resource_raw(_region: Any, _request: dict[str, Any]) -> dict[str, Any]:
            return {"Tags": {"Items": []}}

    class FakeEnvironmentAPI:  # pylint: disable= missing-class-docstring
        aws_api = type("AWSAPI", (), {"cloudfront_client": FakeCloudfrontClient})()
        region = None

    result = CloudFrontInspectionAPI(FakeEnvironmentAPI()).get_distribution(DISTRIBUTION_ID)
    headers = result["DistributionConfig"]["Origins"]["Items"][1]["CustomHeaders"]["Items"]
    assert headers == [{"HeaderName": "X-Origin-Verify", "HeaderValue": "***redacted***"}]


@pytest.mark.unit
@pytest.mark.parametrize("value", ["d111.cloudfront.net", "https://APP.horey.com/index.html", "app.horey.com."])
def test_cloudfront_get_distribution_by_domain_or_alias(aws: StubbedAWS, mcp_server: MCPServer, value: str) -> None:
    aws.add("cloudfront", "list_distributions", list_response(
        summary("E2HOREY0000002", "d222.cloudfront.net", ("static.horey.com",)), summary()))
    add_get_distribution(aws, distribution())
    aws.add("acm", "describe_certificate", certificate())
    assert call(mcp_server, "cloudfront_get_distribution",
                {"distribution_id_or_domain_or_alias": value})["id"] == DISTRIBUTION_ID


@pytest.mark.unit
def test_cloudfront_get_distribution_exact_alias_wins_over_wildcard(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudfront", "list_distributions", list_response(
        summary("E2HOREY0000002", "d222.cloudfront.net", ("*.horey.com",)), summary()))
    add_get_distribution(aws, distribution())
    aws.add("acm", "describe_certificate", certificate())
    assert call(mcp_server, "cloudfront_get_distribution",
                {"distribution_id_or_domain_or_alias": "app.horey.com"})["id"] == DISTRIBUTION_ID


@pytest.mark.unit
def test_cloudfront_get_distribution_by_wildcard_alias(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudfront", "list_distributions", list_response(summary(aliases=("*.horey.com",))))
    add_get_distribution(aws, distribution(aliases=("*.horey.com",)))
    aws.add("acm", "describe_certificate", certificate())
    result = call(mcp_server, "cloudfront_get_distribution", {"distribution_id_or_domain_or_alias": "new.horey.com"})
    assert result["diagnostics"]["alias_covered_by_certificate"] is True


@pytest.mark.unit
def test_cloudfront_get_distribution_ambiguous_alias(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudfront", "list_distributions", list_response(
        summary(aliases=("*.horey.com",)), summary("E2HOREY0000002", "d222.cloudfront.net", ("*.horey.com",))))
    text = call_error(mcp_server, "cloudfront_get_distribution", {"distribution_id_or_domain_or_alias": "x.horey.com"})
    assert "InvalidArgument (invalid_request)" in text and "pass the id" in text
    assert "E1HOREY0000001" in text and "E2HOREY0000002" in text


@pytest.mark.unit
def test_cloudfront_get_distribution_not_found(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.error("cloudfront", "get_distribution", "NoSuchDistribution", "The specified distribution does not exist.",
              404)
    text = call_error(mcp_server, "cloudfront_get_distribution", {"distribution_id_or_domain_or_alias": "E404HOREY000"})
    assert "NoSuchDistribution (not_found) calling cloudfront get_distribution" in text
    aws.add("cloudfront", "list_distributions", list_response(summary()))
    text = call_error(mcp_server, "cloudfront_get_distribution",
                      {"distribution_id_or_domain_or_alias": "missing.horey.com"})
    assert "NoSuchDistribution (not_found)" in text and "missing.horey.com" in text


# ---- diagnostics ----

@pytest.mark.unit
def test_cloudfront_diagnostics_with_policies(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    default_behavior = {"TargetOriginId": "s3-horey", "ViewerProtocolPolicy": "redirect-to-https",
                        "CachePolicyId": "cp-caching-optimized-horey",
                        "OriginRequestPolicyId": "orp-cors-s3-origin-horey", "ResponseHeadersPolicyId": "rhp-horey"}
    api_behavior = {"PathPattern": "/api/*", "TargetOriginId": "api-horey", "ViewerProtocolPolicy": "https-only",
                    "CachePolicyId": "cp-origin-horey", "ResponseHeadersPolicyId": "rhp-horey",
                    "LambdaFunctionAssociations": {"Quantity": 1, "Items": [
                        {"LambdaFunctionARN": LAMBDA_ARN, "EventType": "viewer-response", "IncludeBody": False}]}}
    assets_behavior = {"PathPattern": "/assets/*", "TargetOriginId": "s3-horey", "ViewerProtocolPolicy": "allow-all",
                       "CachePolicyId": "cp-caching-optimized-horey",
                       "FunctionAssociations": {"Quantity": 1, "Items": [{"FunctionARN": FUNCTION_ARN,
                                                                          "EventType": "viewer-request"}]}}
    add_get_distribution(aws, distribution(default_behavior, [api_behavior, assets_behavior],
                                           aliases=("app.horey.com", "app.other-horey.net")))
    aws.add("acm", "describe_certificate", certificate(status="EXPIRED"))
    aws.add("cloudfront", "get_response_headers_policy", response_headers_policy(), expected_params={"Id": "rhp-horey"})
    aws.add("cloudfront", "get_cache_policy", cache_policy("cp-caching-optimized-horey", "Managed-CachingOptimized"),
            expected_params={"Id": "cp-caching-optimized-horey"})
    aws.add("cloudfront", "get_origin_request_policy", origin_request_policy(
        "orp-cors-s3-origin-horey", "Managed-CORS-S3Origin",
        headers=("origin", "access-control-request-headers", "access-control-request-method")),
            expected_params={"Id": "orp-cors-s3-origin-horey"})
    aws.add("cloudfront", "get_cache_policy", cache_policy("cp-origin-horey", "cp-origin-horey", headers=("Origin",)),
            expected_params={"Id": "cp-origin-horey"})
    result = call(mcp_server, "cloudfront_get_distribution", {"distribution_id_or_domain_or_alias": DISTRIBUTION_ID})
    diagnostics = result["diagnostics"]
    assert diagnostics["certificate_status"] == "EXPIRED"
    assert diagnostics["alias_covered_by_certificate"] is False
    assert diagnostics["aliases_not_covered"] == ["app.other-horey.net"]
    assert diagnostics["cors_headers_source"] == "response_headers_policy"
    assert diagnostics["origin_header_in_cache_key"] is False and diagnostics["forwards_origin_header"] is True
    api, assets = diagnostics["cache_behaviors"]
    assert api["path_pattern"] == "/api/*" and api["cors_headers_source"] == "multiple"
    assert api["cors_headers_sources"] == ["response_headers_policy", "lambda_edge"]
    assert api["origin_header_in_cache_key"] is True and api["target_origin_is_s3"] is False
    assert assets["cors_headers_source"] == "none" and assets["forwards_origin_header"] is False
    assert len(diagnostics["s3_origin_cors_notes"]) == 1 and "/assets/*" in diagnostics["s3_origin_cors_notes"][0]
    behavior = result["cache_behaviors"][0]
    assert behavior["lambda_function_associations"] == [{"arn": LAMBDA_ARN, "event_type": "viewer-response",
                                                         "include_body": False}]
    assert "forwarded_values" not in behavior
    assert result["cache_behaviors"][1]["function_associations"] == [{"arn": FUNCTION_ARN,
                                                                       "event_type": "viewer-request"}]


@pytest.mark.unit
def test_cloudfront_diagnostics_policy_access_denied(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    add_get_distribution(aws, distribution({"TargetOriginId": "s3-horey", "ViewerProtocolPolicy": "allow-all",
                                            "CachePolicyId": "cp-horey", "ResponseHeadersPolicyId": "rhp-horey"}))
    aws.error("acm", "describe_certificate", "AccessDeniedException", "not authorized", 403)
    aws.error("cloudfront", "get_response_headers_policy", "AccessDenied", "not authorized", 403)
    aws.add("cloudfront", "get_cache_policy", cache_policy("cp-horey", "cp-horey"))
    diagnostics = call(mcp_server, "cloudfront_get_distribution",
                       {"distribution_id_or_domain_or_alias": DISTRIBUTION_ID})["diagnostics"]
    assert diagnostics["certificate_status"] is None and "AccessDeniedException" in diagnostics["certificate_error"]
    assert diagnostics["cors_headers_sources"] == ["response_headers_policy"]
    assert diagnostics["origin_header_in_cache_key"] is False
    assert len(diagnostics["errors"]) == 1 and "AccessDenied (access_denied)" in diagnostics["errors"][0]


@pytest.mark.unit
def test_cloudfront_diagnostics_missing_certificate_and_default_certificate(aws: StubbedAWS,
                                                                           mcp_server: MCPServer) -> None:
    add_get_distribution(aws, distribution())
    aws.error("acm", "describe_certificate", "ResourceNotFoundException", "not found")
    diagnostics = call(mcp_server, "cloudfront_get_distribution",
                       {"distribution_id_or_domain_or_alias": DISTRIBUTION_ID})["diagnostics"]
    assert diagnostics["certificate_status"] == "MISSING" and diagnostics["alias_covered_by_certificate"] is None
    api = CloudFrontInspectionAPI(None)
    assert api.get_certificate_diagnostics(["app.horey.com"], {"CloudFrontDefaultCertificate": True})[
        "AliasesNotCovered"] == ["app.horey.com"]


@pytest.mark.unit
@pytest.mark.parametrize("behavior, headers, expected", [
    ("none", (), False), ("whitelist", ("origin",), True), ("whitelist", ("Host",), False), ("allViewer", (), True),
    ("allViewerAndWhitelistCloudFront", ("CloudFront-Viewer-Country",), True), ("allExcept", ("Origin",), False),
    ("allExcept", ("Host",), True)])
def test_origin_request_policy_forwards_origin(behavior: str, headers: tuple[str, ...], expected: bool) -> None:
    policy = origin_request_policy("orp-horey", "orp-horey", behavior, headers)["OriginRequestPolicy"]
    assert CloudFrontInspectionAPI.origin_request_policy_forwards_origin(policy) is expected


@pytest.mark.unit
@pytest.mark.parametrize("headers, expected", [((), None), (("*",), True), (("Host",), False), (("ORIGIN",), True)])
def test_legacy_forwards_origin(headers: tuple[str, ...], expected: bool | None) -> None:
    behavior = {} if expected is None else {"ForwardedValues": {"Headers": {"Quantity": len(headers),
                                                                            "Items": list(headers)}}}
    assert CloudFrontInspectionAPI.legacy_forwards_origin(behavior) is expected


@pytest.mark.unit
def test_name_covered() -> None:
    assert CloudFrontInspectionAPI.name_covered("app.horey.com", ["*.horey.com"])
    assert CloudFrontInspectionAPI.name_covered("*.horey.com", ["*.horey.com"])
    assert not CloudFrontInspectionAPI.name_covered("a.app.horey.com", ["*.horey.com"])
    assert not CloudFrontInspectionAPI.name_covered("horey.com", ["*.horey.com"])


# ---- policies, functions ----

@pytest.mark.unit
def test_cloudfront_get_response_headers_policy(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudfront", "get_response_headers_policy", response_headers_policy(), expected_params={"Id": "rhp-horey"})
    result = call(mcp_server, "cloudfront_get_response_headers_policy", {"policy_id": "rhp-horey"})
    assert result["name"] == "rhp-horey" and result["etag"] == "etag-horey"
    assert result["cors_config"] == {"access_control_allow_origins": ["https://horey.com"],
                                     "access_control_allow_headers": ["*"],
                                     "access_control_allow_methods": ["GET", "OPTIONS"],
                                     "access_control_allow_credentials": False, "access_control_max_age_sec": 600,
                                     "origin_override": True}
    security = result["security_headers_config"]
    assert security["frame_options"] == {"override": True, "frame_option": "SAMEORIGIN"}
    assert security["content_security_policy"]["content_security_policy"] == "frame-ancestors 'self'"
    assert security["strict_transport_security"]["access_control_max_age_sec"] == 31536000
    assert security["referrer_policy"]["referrer_policy"] == "strict-origin-when-cross-origin"
    assert security["xss_protection"]["mode_block"] is True and security["content_type_options"] == {"override": True}
    assert result["custom_headers_config"] == [{"header": "X-Site", "value": "horey", "override": False}]


@pytest.mark.unit
def test_cloudfront_list_response_headers_policies(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    policy = response_headers_policy()["ResponseHeadersPolicy"]
    aws.add("cloudfront", "list_response_headers_policies", {"ResponseHeadersPolicyList": {
        "MaxItems": 100, "Quantity": 2, "Items": [{"Type": "managed", "ResponseHeadersPolicy": policy},
                                                  {"Type": "managed", "ResponseHeadersPolicy": policy}]}},
            expected_params={"Type": "managed"})
    result = call(mcp_server, "cloudfront_list_response_headers_policies", {"type": "Managed", "limit": 1})
    assert result["truncated"] is True and result["items"] == [{
        "id": "rhp-horey", "name": "rhp-horey", "type": "managed", "comment": "site headers",
        "last_modified_time": "2026-12-16T10:00:00Z", "configures": ["cors", "security_headers", "custom_headers"]}]


@pytest.mark.unit
@pytest.mark.parametrize("headers, expected", [((), False), (("Origin", "Host"), True)])
def test_cloudfront_get_cache_policy(aws: StubbedAWS, mcp_server: MCPServer, headers: tuple[str, ...],
                                     expected: bool) -> None:
    aws.add("cloudfront", "get_cache_policy", cache_policy("cp-horey", "Managed-CachingOptimized", headers),
            expected_params={"Id": "cp-horey"})
    result = call(mcp_server, "cloudfront_get_cache_policy", {"policy_id": "cp-horey"})
    assert result["origin_in_cache_key"] is expected and result["name"] == "Managed-CachingOptimized"
    assert result["headers_in_cache_key"]["names"] == list(headers)
    assert result["cookies_in_cache_key"] == {"behavior": "none", "names": []}
    assert result["default_ttl"] == 86400 and result["enable_accept_encoding_brotli"] is True


@pytest.mark.unit
def test_cloudfront_get_origin_request_policy(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("cloudfront", "get_origin_request_policy", origin_request_policy(
        "orp-horey", "Managed-CORS-S3Origin", headers=("origin", "access-control-request-method")),
            expected_params={"Id": "orp-horey"})
    result = call(mcp_server, "cloudfront_get_origin_request_policy", {"policy_id": "orp-horey"})
    assert result["forwards_origin_header"] is True
    assert result["headers"] == {"behavior": "whitelist", "names": ["origin", "access-control-request-method"]}


@pytest.mark.unit
def test_cloudfront_get_function(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    request = {"Name": "rewrite-horey", "Stage": "LIVE"}
    aws.add("cloudfront", "describe_function", {"ETag": "etag-horey", "FunctionSummary": {
        "Name": "rewrite-horey", "Status": "DEPLOYED",
        "FunctionConfig": {"Comment": "rewrite", "Runtime": "cloudfront-js-2.0"},
        "FunctionMetadata": {"FunctionARN": FUNCTION_ARN, "Stage": "LIVE", "LastModifiedTime": NOW}}},
            expected_params=request)
    code = b"function handler(event) {\n  var token = 'tok-horey-value';\n  return event.request;\n}"
    aws.add("cloudfront", "get_function", {"FunctionCode": code, "ETag": "etag-horey"}, expected_params=request)
    result = call(mcp_server, "cloudfront_get_function", {"name": FUNCTION_ARN})
    assert result["runtime"] == "cloudfront-js-2.0" and result["arn"] == FUNCTION_ARN and result["stage"] == "LIVE"
    assert "function handler(event)" in result["code"] and "tok-horey-value" not in result["code"]
    assert result["code_truncated"] is False


@pytest.mark.unit
@pytest.mark.parametrize("tool_name, arguments, operation", [
    ("cloudfront_list_distributions", {}, "list_distributions"),
    ("cloudfront_get_distribution", {"distribution_id_or_domain_or_alias": DISTRIBUTION_ID}, "get_distribution"),
    ("cloudfront_get_response_headers_policy", {"policy_id": "rhp-horey"}, "get_response_headers_policy"),
    ("cloudfront_list_response_headers_policies", {}, "list_response_headers_policies"),
    ("cloudfront_get_cache_policy", {"policy_id": "cp-horey"}, "get_cache_policy"),
    ("cloudfront_get_origin_request_policy", {"policy_id": "orp-horey"}, "get_origin_request_policy"),
    ("cloudfront_get_function", {"name": "rewrite-horey"}, "describe_function")])
def test_cloudfront_access_denied(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any],
                                  operation: str) -> None:
    aws.error("cloudfront", operation, "AccessDenied", "User: role-horey is not authorized", 403)
    text = call_error(mcp_server, tool_name, arguments)
    assert "AccessDenied (access_denied)" in text and "is not authorized" in text


# ---- IAM policy and registration of the CloudFront / Lambda / HTTP probe tools ----

@pytest.mark.unit
def test_iam_policy_has_the_cloudfront_and_lambda_actions() -> None:
    actions = {action for statement in get_read_only_iam_policy()["Statement"] for action in statement["Action"]}
    assert {"cloudfront:ListDistributions", "cloudfront:GetDistribution", "cloudfront:ListTagsForResource",
            "cloudfront:GetResponseHeadersPolicy", "cloudfront:ListResponseHeadersPolicies",
            "cloudfront:GetCachePolicy", "cloudfront:GetOriginRequestPolicy", "cloudfront:GetFunction",
            "cloudfront:DescribeFunction", "acm:DescribeCertificate", "lambda:GetFunction",
            "lambda:GetFunctionConfiguration", "lambda:ListVersionsByFunction"} <= actions
    assert not actions & set(FORBIDDEN_IAM_ACTIONS)
    assert {"lambda:InvokeFunction", "cloudfront:CreateInvalidation", "s3:GetObject"} <= set(FORBIDDEN_IAM_ACTIONS)


@pytest.mark.unit
@pytest.mark.parametrize("mcp_tools_class, expected", [
    (CloudFrontInspectionAPIMCPTools, ["cloudfront_list_distributions", "cloudfront_get_distribution",
                                       "cloudfront_get_response_headers_policy",
                                       "cloudfront_list_response_headers_policies", "cloudfront_get_cache_policy",
                                       "cloudfront_get_origin_request_policy", "cloudfront_get_function"]),
    (LambdaInspectionAPIMCPTools, ["lambda_get_function", "lambda_list_versions", "lambda_get_function_code"]),
    (HTTPProbeAPIMCPTools, ["http_probe"])])
def test_tools_registered_read_only(tmp_path: Path, mcp_tools_class: Any, expected: list[str]) -> None:
    mcp_server = MCPServer("horey")
    registry = MCPToolsRegistry(mcp_server, "infrastructure_api", tmp_path)
    mcp_tools_class(registry, lambda configuration_name: None).register()
    assert [name for name in registry.tool_names if name != "infrastructure_api_list_configurations"] == \
        [f"infrastructure_api_{name}" for name in expected]
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    for name in expected:
        tool = tools[f"infrastructure_api_{name}"]
        assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False, name
