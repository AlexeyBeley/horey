"""
MCP tools of horey.infrastructure_api CloudFrontInspectionAPI: read-only CloudFront distributions, response headers /
cache / origin request policies and CloudFront Functions. CloudFront is global: the API region is us-east-1.
"""

from typing import Any

from horey.infrastructure_api.cloudfront_inspection_api import CloudFrontInspectionAPI, cloudfront_items
from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


def flatten(obj: Any) -> Any:
    """
    CloudFront lists without their wrappers: {"Quantity": n, "Items": [...]} -> [...], "Quantity" dropped elsewhere.
    """

    if isinstance(obj, dict):
        if "Quantity" in obj and set(obj) <= {"Quantity", "Items"}:
            return [flatten(item) for item in obj.get("Items") or []]
        return {key: flatten(value) for key, value in obj.items() if key != "Quantity"}
    if isinstance(obj, list):
        return [flatten(value) for value in obj]
    return obj


def all_behaviors(config: dict[str, Any]) -> list[dict[str, Any]]:
    """
    The default cache behavior and the path pattern ones.
    """

    return [config.get("DefaultCacheBehavior") or {}] + cloudfront_items(config.get("CacheBehaviors"))


def certificate_info(viewer_certificate: dict[str, Any]) -> dict[str, Any]:
    """
    Viewer certificate: source, ARN (ACM) or id (IAM), TLS settings.
    """

    return {"source": viewer_certificate.get("CertificateSource") or
                      ("cloudfront" if viewer_certificate.get("CloudFrontDefaultCertificate") else None),
            "cloudfront_default_certificate": bool(viewer_certificate.get("CloudFrontDefaultCertificate")),
            "acm_certificate_arn": viewer_certificate.get("ACMCertificateArn"),
            "iam_certificate_id": viewer_certificate.get("IAMCertificateId"),
            "ssl_support_method": viewer_certificate.get("SSLSupportMethod"),
            "minimum_protocol_version": viewer_certificate.get("MinimumProtocolVersion")}


def distribution_summary(item: dict[str, Any]) -> dict[str, Any]:
    """
    ListDistributions summary: what is needed to pick a distribution.
    """

    behaviors = all_behaviors(item)
    return {"id": item.get("Id"), "arn": item.get("ARN"), "domain_name": item.get("DomainName"),
            "aliases": cloudfront_items(item.get("Aliases")), "status": item.get("Status"),
            "enabled": item.get("Enabled"), "comment": item.get("Comment"),
            "origins": [{"id": origin.get("Id"), "domain_name": origin.get("DomainName")}
                        for origin in cloudfront_items(item.get("Origins"))],
            "certificate": certificate_info(item.get("ViewerCertificate") or {}), "price_class": item.get("PriceClass"),
            "last_modified_time": to_snake(item.get("LastModifiedTime")), "http_version": item.get("HttpVersion"),
            "ipv6_enabled": item.get("IsIPV6Enabled"), "web_acl_id": item.get("WebACLId") or None,
            "staging": item.get("Staging"),
            "has_lambda_edge": any(cloudfront_items(behavior.get("LambdaFunctionAssociations"))
                                   for behavior in behaviors),
            "has_cloudfront_functions": any(cloudfront_items(behavior.get("FunctionAssociations"))
                                            for behavior in behaviors)}


def origin_summary(origin: dict[str, Any]) -> dict[str, Any]:
    """
    Origin: domain, path, S3 / custom / VPC configuration, OAC / OAI, custom header names (values never).
    """

    s3_config = origin.get("S3OriginConfig")
    custom_config = origin.get("CustomOriginConfig")
    vpc_config = origin.get("VpcOriginConfig")
    return {"id": origin.get("Id"), "domain_name": origin.get("DomainName"), "origin_path": origin.get("OriginPath"),
            "type": "s3" if s3_config is not None else "custom" if custom_config else "vpc" if vpc_config else None,
            "origin_access_control_id": origin.get("OriginAccessControlId") or None,
            "s3_origin_access_identity": (s3_config or {}).get("OriginAccessIdentity") or None,
            "custom_origin_config": to_snake(flatten(custom_config)) if custom_config else None,
            "vpc_origin_config": to_snake(vpc_config) if vpc_config else None,
            "custom_header_names": [header.get("HeaderName") for header in cloudfront_items(origin.get("CustomHeaders"))],
            "connection_attempts": origin.get("ConnectionAttempts"),
            "connection_timeout": origin.get("ConnectionTimeout"),
            "origin_shield": to_snake(origin.get("OriginShield"))}


def behavior_summary(behavior: dict[str, Any]) -> dict[str, Any]:
    """
    Cache behavior: origin, protocol, methods, policies, legacy cache settings, edge functions.
    """

    allowed_methods = behavior.get("AllowedMethods") or {}
    ret = {"path_pattern": behavior.get("PathPattern", "*"), "target_origin_id": behavior.get("TargetOriginId"),
           "viewer_protocol_policy": behavior.get("ViewerProtocolPolicy"),
           "allowed_methods": cloudfront_items(allowed_methods),
           "cached_methods": cloudfront_items(allowed_methods.get("CachedMethods")), "compress": behavior.get("Compress"),
           "cache_policy_id": behavior.get("CachePolicyId"),
           "origin_request_policy_id": behavior.get("OriginRequestPolicyId"),
           "response_headers_policy_id": behavior.get("ResponseHeadersPolicyId"),
           "lambda_function_associations": [{"arn": association.get("LambdaFunctionARN"),
                                             "event_type": association.get("EventType"),
                                             "include_body": association.get("IncludeBody", False)}
                                            for association in cloudfront_items(behavior.get("LambdaFunctionAssociations"))],
           "function_associations": [{"arn": association.get("FunctionARN"), "event_type": association.get("EventType")}
                                     for association in cloudfront_items(behavior.get("FunctionAssociations"))],
           "realtime_log_config_arn": behavior.get("RealtimeLogConfigArn") or None,
           "field_level_encryption_id": behavior.get("FieldLevelEncryptionId") or None,
           "trusted_key_groups": to_snake(flatten(behavior.get("TrustedKeyGroups"))),
           "trusted_signers": to_snake(flatten(behavior.get("TrustedSigners")))}
    if "ForwardedValues" in behavior:
        ret["forwarded_values"] = to_snake(flatten(behavior["ForwardedValues"]))
        ret["ttl"] = {"min": behavior.get("MinTTL"), "default": behavior.get("DefaultTTL"),
                      "max": behavior.get("MaxTTL")}
    return ret


def distribution_details(distribution: dict[str, Any], diagnostics: dict[str, Any]) -> dict[str, Any]:
    """
    The live distribution configuration with its diagnostics.
    """

    config = distribution.get("DistributionConfig") or {}
    return {"id": distribution.get("Id"), "arn": distribution.get("ARN"), "domain_name": distribution.get("DomainName"),
            "status": distribution.get("Status"), "last_modified_time": to_snake(distribution.get("LastModifiedTime")),
            "etag": distribution.get("ETag"),
            "in_progress_invalidation_batches": distribution.get("InProgressInvalidationBatches"),
            "aliases": cloudfront_items(config.get("Aliases")), "enabled": config.get("Enabled"),
            "comment": config.get("Comment"), "price_class": config.get("PriceClass"),
            "http_version": config.get("HttpVersion"), "ipv6_enabled": config.get("IsIPV6Enabled"),
            "default_root_object": config.get("DefaultRootObject") or None,
            "web_acl_id": config.get("WebACLId") or None, "staging": config.get("Staging"),
            "continuous_deployment_policy_id": config.get("ContinuousDeploymentPolicyId") or None,
            "origins": [origin_summary(origin) for origin in cloudfront_items(config.get("Origins"))],
            "origin_groups": to_snake(flatten(config.get("OriginGroups"))) or [],
            "default_cache_behavior": behavior_summary(config.get("DefaultCacheBehavior") or {}),
            "cache_behaviors": [behavior_summary(behavior) for behavior in cloudfront_items(config.get("CacheBehaviors"))],
            "custom_error_responses": to_snake(flatten(config.get("CustomErrorResponses"))) or [],
            "viewer_certificate": certificate_info(config.get("ViewerCertificate") or {}),
            "restrictions": to_snake(flatten(config.get("Restrictions"))),
            "logging": to_snake(config.get("Logging")), "tags": distribution.get("Tags", {}),
            "diagnostics": to_snake(diagnostics)}


def response_headers_policy_details(policy: dict[str, Any]) -> dict[str, Any]:
    """
    Response headers policy: CORS, security headers, custom, server timing and removed headers.
    """

    config = flatten(policy.get("ResponseHeadersPolicyConfig") or {})
    return {"id": policy.get("Id"), "name": config.get("Name"), "comment": config.get("Comment"),
            "last_modified_time": to_snake(policy.get("LastModifiedTime")), "etag": policy.get("ETag"),
            "cors_config": to_snake(config.get("CorsConfig")),
            "security_headers_config": to_snake(config.get("SecurityHeadersConfig")),
            "custom_headers_config": to_snake(config.get("CustomHeadersConfig")),
            "server_timing_headers_config": to_snake(config.get("ServerTimingHeadersConfig")),
            "remove_headers_config": to_snake(config.get("RemoveHeadersConfig"))}


def response_headers_policy_summary(item: dict[str, Any]) -> dict[str, Any]:
    """
    ListResponseHeadersPolicies item: id, name, type, the sections it configures.
    """

    policy = item.get("ResponseHeadersPolicy") or {}
    config = policy.get("ResponseHeadersPolicyConfig") or {}
    sections = {"CorsConfig": "cors", "SecurityHeadersConfig": "security_headers",
                "CustomHeadersConfig": "custom_headers", "ServerTimingHeadersConfig": "server_timing",
                "RemoveHeadersConfig": "remove_headers"}
    return {"id": policy.get("Id"), "name": config.get("Name"), "type": item.get("Type"),
            "comment": config.get("Comment"), "last_modified_time": to_snake(policy.get("LastModifiedTime")),
            "configures": [name for key, name in sections.items() if config.get(key)]}


def names_config(config: dict[str, Any] | None, behavior_key: str, names_key: str) -> dict[str, Any]:
    """
    {"behavior": "none" | "whitelist" | ..., "names": [...]} of a headers / cookies / query strings config.
    """

    config = config or {}
    return {"behavior": config.get(behavior_key), "names": cloudfront_items(config.get(names_key))}


def cache_policy_details(policy: dict[str, Any]) -> dict[str, Any]:
    """
    Cache policy: TTLs, cache key, compression, origin_in_cache_key.
    """

    config = policy.get("CachePolicyConfig") or {}
    parameters = config.get("ParametersInCacheKeyAndForwardedToOrigin") or {}
    return {"id": policy.get("Id"), "name": config.get("Name"), "comment": config.get("Comment"),
            "last_modified_time": to_snake(policy.get("LastModifiedTime")), "etag": policy.get("ETag"),
            "min_ttl": config.get("MinTTL"), "default_ttl": config.get("DefaultTTL"), "max_ttl": config.get("MaxTTL"),
            "headers_in_cache_key": names_config(parameters.get("HeadersConfig"), "HeaderBehavior", "Headers"),
            "cookies_in_cache_key": names_config(parameters.get("CookiesConfig"), "CookieBehavior", "Cookies"),
            "query_strings_in_cache_key": names_config(parameters.get("QueryStringsConfig"), "QueryStringBehavior",
                                                       "QueryStrings"),
            "enable_accept_encoding_gzip": parameters.get("EnableAcceptEncodingGzip"),
            "enable_accept_encoding_brotli": parameters.get("EnableAcceptEncodingBrotli"),
            "origin_in_cache_key": CloudFrontInspectionAPI.cache_key_has_origin(policy)}


def origin_request_policy_details(policy: dict[str, Any]) -> dict[str, Any]:
    """
    Origin request policy: what is forwarded to the origin, forwards_origin_header.
    """

    config = policy.get("OriginRequestPolicyConfig") or {}
    return {"id": policy.get("Id"), "name": config.get("Name"), "comment": config.get("Comment"),
            "last_modified_time": to_snake(policy.get("LastModifiedTime")), "etag": policy.get("ETag"),
            "headers": names_config(config.get("HeadersConfig"), "HeaderBehavior", "Headers"),
            "cookies": names_config(config.get("CookiesConfig"), "CookieBehavior", "Cookies"),
            "query_strings": names_config(config.get("QueryStringsConfig"), "QueryStringBehavior", "QueryStrings"),
            "forwards_origin_header": CloudFrontInspectionAPI.origin_request_policy_forwards_origin(policy)}


def function_details(function: dict[str, Any]) -> dict[str, Any]:
    """
    CloudFront Function: metadata and code.
    """

    config = function.get("FunctionConfig") or {}
    metadata = function.get("FunctionMetadata") or {}
    return {"name": function.get("Name"), "status": function.get("Status"), "stage": metadata.get("Stage"),
            "arn": metadata.get("FunctionARN"), "runtime": config.get("Runtime"), "comment": config.get("Comment"),
            "key_value_store_arns": [association.get("KeyValueStoreARN") for association in
                                     cloudfront_items(config.get("KeyValueStoreAssociations"))],
            "created_time": to_snake(metadata.get("CreatedTime")),
            "last_modified_time": to_snake(metadata.get("LastModifiedTime")), "code": function.get("Code"),
            "code_truncated": function.get("CodeTruncated"), "code_total_chars": function.get("CodeTotalChars")}


class CloudFrontInspectionAPIMCPTools(BaseMCPTools):
    """
    CloudFrontInspectionAPI tools.
    """

    def cloudfront(self, configuration_name: str | None) -> CloudFrontInspectionAPI:
        """
        CloudFrontInspectionAPI of the configuration environment (its AWS account; the region is always us-east-1).
        """

        return CloudFrontInspectionAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def cloudfront_list_distributions(domain_contains: str = "", alias_contains: str = "", limit: int = 50,
                                          configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the CloudFront distributions of the account: id, ARN, CloudFront domain (dxxx.cloudfront.net),
            aliases (CNAMEs), status, enabled, comment, origins, viewer certificate (source, ACM ARN, TLS policy),
            price class, HTTP version, WAF web ACL, whether Lambda@Edge / CloudFront Functions are attached.
            Use it first for any CORS / CSP / framing / TLS / caching problem of a site served by CloudFront: find the
            distribution of a hostname, then cloudfront_get_distribution.
            domain_contains: case-insensitive substring of the CloudFront domain, an alias or the comment.
            alias_contains: case-insensitive substring of an alias, e.g. the site hostname "app.horey.com".
            Global service: always us-east-1, whatever the configuration region. limit: 1-500; truncated: more exist.
            """
            distributions, truncated = self.cloudfront(configuration_name).list_distributions(
                domain_contains=domain_contains, alias_contains=alias_contains, limit=limit)
            return page([distribution_summary(item) for item in distributions], truncated)

        @self.registry.tool(read_only=True)
        def cloudfront_get_distribution(distribution_id_or_domain_or_alias: str,
                                        configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the live configuration of a CloudFront distribution: aliases; origins (domain, path, S3 / custom
            origin settings and protocols, origin access control id / OAI, custom header NAMES - values are never
            returned, connection settings, origin shield); default and path-pattern cache behaviors (target origin,
            viewer protocol policy, allowed / cached methods, compression, cache / origin request / response headers
            policy ids, legacy forwarded values and TTLs, Lambda@Edge associations (ARN, event type, include body),
            CloudFront Function associations, real-time logs, field-level encryption); custom error responses; viewer
            certificate (ACM ARN, SNI, minimum TLS version); geo restrictions; WAF web ACL; logging; HTTP version; IPv6;
            ETag; status; tags.
            Plus "diagnostics", derived facts: certificate_status (ACM status, MISSING, CLOUDFRONT_DEFAULT),
            alias_covered_by_certificate / aliases_not_covered; for the default behavior (and per path pattern in
            cache_behaviors) cors_headers_sources - where CloudFront itself can add CORS headers: a response headers
            policy with a CORS config, a viewer/origin-response Lambda@Edge or CloudFront Function (read its code to
            confirm), none (only the origin's headers) - origin_header_in_cache_key and forwards_origin_header (null:
            a policy could not be read, see errors); s3_origin_cors_notes.
            Next: cloudfront_get_response_headers_policy (CSP, X-Frame-Options, CORS), lambda_get_function_code for
            Lambda@Edge ARNs, cloudfront_get_cache_policy, acm_get_certificate, http_probe to see the real headers.
            distribution_id_or_domain_or_alias: id ("E..."), CloudFront domain name or exact alias (a wildcard alias
            matches when no exact one does). Global service: us-east-1.
            """
            api = self.cloudfront(configuration_name)
            distribution = api.get_distribution(distribution_id_or_domain_or_alias)
            return distribution_details(distribution, api.get_distribution_diagnostics(distribution))

        @self.registry.tool(read_only=True)
        def cloudfront_get_response_headers_policy(policy_id: str,
                                                   configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get a CloudFront response headers policy (managed or custom) - the headers CloudFront adds to responses:
            cors_config (access_control_allow_origins / methods / headers, expose headers, max age, allow credentials,
            origin_override: whether it replaces the origin's CORS headers), security_headers_config
            (content_security_policy, frame_options = X-Frame-Options, strict_transport_security, referrer_policy,
            xss_protection, content_type_options; each with override), custom_headers_config, server timing,
            remove_headers_config. Use it for CORS errors and CSP / iframe (framing) blocks.
            policy_id: response_headers_policy_id from cloudfront_get_distribution. Global service: us-east-1.
            """
            return response_headers_policy_details(self.cloudfront(configuration_name).get_response_headers_policy(
                policy_id))

        # pylint: disable= redefined-builtin
        @self.registry.tool(read_only=True)
        def cloudfront_list_response_headers_policies(type: str = "custom", limit: int = 50,
                                                      configuration_name: str | None = None) -> dict[str, Any]:
            """
            List CloudFront response headers policies: id, name, type, comment, last modified, the sections each one
            configures (cors, security_headers, custom_headers, server_timing, remove_headers). Use it to find a
            policy by name or to compare with AWS managed policies (e.g. Managed-SimpleCORS); details with
            cloudfront_get_response_headers_policy.
            type: custom, managed, or empty - both. limit: 1-500; truncated: more exist. Global service: us-east-1.
            """
            policies, truncated = self.cloudfront(configuration_name).list_response_headers_policies(
                policy_type=type, limit=limit)
            return page([response_headers_policy_summary(item) for item in policies], truncated)

        @self.registry.tool(read_only=True)
        def cloudfront_get_cache_policy(policy_id: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get a CloudFront cache policy (managed, e.g. Managed-CachingOptimized / Managed-CachingDisabled, or
            custom): min / default / max TTL, the headers, cookies and query strings in the cache key (also forwarded
            to the origin), gzip / brotli, and origin_in_cache_key: whether the Origin header is in the cache key -
            when it is not, a response cached for one origin (or without CORS headers) is served to other origins.
            policy_id: cache_policy_id from cloudfront_get_distribution. Global service: us-east-1.
            """
            return cache_policy_details(self.cloudfront(configuration_name).get_cache_policy(policy_id))

        @self.registry.tool(read_only=True)
        def cloudfront_get_origin_request_policy(policy_id: str,
                                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get a CloudFront origin request policy (managed, e.g. Managed-CORS-S3Origin / Managed-AllViewer, or
            custom): the headers, cookies and query strings forwarded to the origin besides the cache key ones, and
            forwards_origin_header: whether the viewer's Origin header reaches the origin (an S3 / custom origin only
            answers with CORS headers when it receives Origin).
            policy_id: origin_request_policy_id from cloudfront_get_distribution. Global service: us-east-1.
            """
            return origin_request_policy_details(self.cloudfront(configuration_name).get_origin_request_policy(
                policy_id))

        @self.registry.tool(read_only=True)
        def cloudfront_get_function(name: str, stage: str = "LIVE",
                                    configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get a CloudFront Function (not Lambda@Edge): status, stage, runtime, comment, key value stores, times and
            its JavaScript code (first 20000 characters, credentials scrubbed). Use it when a behavior has
            function_associations, e.g. a viewer-response function setting security or CORS headers, or a
            viewer-request one rewriting URLs.
            name: function name or ARN (function_associations arn). stage: LIVE (what viewers get) or DEVELOPMENT.
            Global service: us-east-1.
            """
            return function_details(self.cloudfront(configuration_name).get_function(name, stage=stage))
