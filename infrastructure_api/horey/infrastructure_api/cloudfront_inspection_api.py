"""
Read-only inspection of CloudFront distributions, their cache / origin request / response headers policies and
CloudFront Functions. CloudFront is a global service: every call goes to us-east-1, whatever the environment region.
"""

import re
from collections.abc import Callable
from typing import Any

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.inspection_api import InspectionAPI


def cloudfront_items(value: Any) -> list[Any]:
    """
    The items of a CloudFront {"Quantity": n, "Items": [...]} list, [] when absent.
    """

    return (value or {}).get("Items") or []


def has_header(names: list[str], header: str) -> bool:
    """
    The header is in names (case-insensitive).
    """

    return header.lower() in (name.lower() for name in names)


class CloudFrontInspectionAPI(InspectionAPI):
    """
    Distributions, policies and CloudFront Functions, with derived diagnostics for CORS / CSP / framing / TLS problems.
    """

    AWS_OPERATIONS = {
        "cloudfront": {"list_distributions": "cloudfront:ListDistributions",
                       "get_distribution": "cloudfront:GetDistribution",
                       "list_tags_for_resource": "cloudfront:ListTagsForResource",
                       "get_response_headers_policy": "cloudfront:GetResponseHeadersPolicy",
                       "list_response_headers_policies": "cloudfront:ListResponseHeadersPolicies",
                       "get_cache_policy": "cloudfront:GetCachePolicy",
                       "get_origin_request_policy": "cloudfront:GetOriginRequestPolicy",
                       "get_function": "cloudfront:GetFunction",
                       "describe_function": "cloudfront:DescribeFunction"},
        "acm": {"describe_certificate": "acm:DescribeCertificate"},
    }

    CLOUDFRONT_REGION = "us-east-1"
    DISTRIBUTION_ID_PATTERN = re.compile(r"E[A-Z0-9]{5,20}")
    S3_DOMAIN_PATTERN = re.compile(r"\.s3([.-][a-z0-9-]+)*\.amazonaws\.com(\.cn)?$")
    MAX_FUNCTION_CODE_CHARS = 200000
    # Events at which Lambda@Edge / CloudFront Functions can add response headers.
    RESPONSE_EVENT_TYPES = ("viewer-response", "origin-response")

    @property
    def cloudfront_region(self) -> Region:
        """
        us-east-1: the CloudFront API region (and the region of Lambda@Edge functions and CloudFront certificates).
        """

        return self.get_region(self.CLOUDFRONT_REGION)

    @staticmethod
    def normalize_domain(value: str) -> str:
        """
        "https://App.Horey.com./path" -> "app.horey.com".
        """

        value = value.strip().lower()
        value = value.split("://", 1)[-1]
        return value.split("/", 1)[0].rstrip(".")

    @staticmethod
    def name_covered(name: str, patterns: list[str]) -> bool:
        """
        A DNS name matches one of the certificate names / aliases: exactly, or by a "*." wildcard of one label.
        """

        name = name.lower().rstrip(".")
        for pattern in patterns:
            pattern = pattern.lower().rstrip(".")
            if pattern == name:
                return True
            if pattern.startswith("*.") and "." in name and name.split(".", 1)[1] == pattern[2:]:
                return True
        return False

    def list_distributions(self, domain_contains: str = "", alias_contains: str = "",
                           limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Distribution summaries.

        :param domain_contains: case-insensitive substring of the CloudFront domain name, an alias or the comment
        :param alias_contains: case-insensitive substring of an alias
        :param limit:
        :return: ListDistributions DistributionSummary items, truncated
        """

        def predicate(item: dict[str, Any]) -> bool:
            aliases = cloudfront_items(item.get("Aliases"))
            texts = [item.get("DomainName"), item.get("Comment"), *aliases]
            return any(self.contains(text, domain_contains) for text in texts) and \
                (not alias_contains or any(self.contains(alias, alias_contains) for alias in aliases))

        return self.take(self.aws_api.cloudfront_client.yield_list_distributions_raw(self.cloudfront_region),
                         self.clamp_limit(limit), predicate=predicate)

    def find_distribution_id(self, id_or_domain_or_alias: str) -> str:
        """
        Distribution id by id ("E..."), CloudFront domain name ("d111.cloudfront.net") or alias ("app.horey.com",
        exact; a "*.horey.com" alias matches when no distribution has the exact alias).

        :param id_or_domain_or_alias:
        :return:
        :raises AWSAPIError: NoSuchDistribution, or InvalidArgument when several distributions match.
        """

        value = id_or_domain_or_alias.strip()
        if "." not in value and self.DISTRIBUTION_ID_PATTERN.fullmatch(value.upper()):
            return value.upper()

        name = self.normalize_domain(value)
        exact: list[dict[str, Any]] = []
        wildcard: list[dict[str, Any]] = []
        for item in self.aws_api.cloudfront_client.yield_list_distributions_raw(self.cloudfront_region):
            aliases = [alias.lower() for alias in cloudfront_items(item.get("Aliases"))]
            if name == (item.get("DomainName") or "").lower() or name in aliases:
                exact.append(item)
            elif self.name_covered(name, [alias for alias in aliases if alias.startswith("*.")]):
                wildcard.append(item)
        candidates = exact or wildcard
        if not candidates:
            raise AWSAPIError("cloudfront", "ListDistributions", "NoSuchDistribution",
                              f"No distribution with the id, domain name or alias {value}; search with "
                              f"cloudfront_list_distributions(domain_contains=...)")
        if len(candidates) > 1:
            raise AWSAPIError("cloudfront", "ListDistributions", "InvalidArgument",
                              f"Several distributions match {value}, pass the id: " + ", ".join(
                                  f"{item['Id']} ({item.get('DomainName')}, aliases: "
                                  f"{', '.join(cloudfront_items(item.get('Aliases'))) or 'none'})"
                                  for item in candidates))
        return candidates[0]["Id"]

    def get_distribution(self, id_or_domain_or_alias: str) -> dict[str, Any]:
        """
        The live distribution with its configuration, ETag and tags. Origin custom header values (e.g. a shared
        secret header checked by the origin) are redacted, the names are kept.

        :param id_or_domain_or_alias: see find_distribution_id
        :return: GetDistribution "Distribution" with "ETag" and "Tags" ({key: value})
        """

        distribution_id = self.find_distribution_id(id_or_domain_or_alias)
        client = self.aws_api.cloudfront_client
        response = client.get_distribution_raw(self.cloudfront_region, {"Id": distribution_id})
        distribution = response["Distribution"]
        distribution["ETag"] = response.get("ETag")
        distribution["Tags"] = self.tags_to_dict(cloudfront_items(client.list_tags_for_resource_raw(
            self.cloudfront_region, {"Resource": distribution["ARN"]}).get("Tags")))
        for origin in cloudfront_items((distribution.get("DistributionConfig") or {}).get("Origins")):
            for header in cloudfront_items(origin.get("CustomHeaders")):
                header["HeaderValue"] = self.REDACTED
        return self.redact(distribution)

    def get_response_headers_policy(self, policy_id: str) -> dict[str, Any]:
        """
        Response headers policy (managed or custom): CORS, security headers, custom / removed headers.

        :param policy_id:
        :return: GetResponseHeadersPolicy "ResponseHeadersPolicy" with "ETag"
        """

        response = self.aws_api.cloudfront_client.get_response_headers_policy_raw(self.cloudfront_region,
                                                                                  {"Id": policy_id})
        return self.redact({**response["ResponseHeadersPolicy"], "ETag": response.get("ETag")})

    def list_response_headers_policies(self, policy_type: str = "custom",
                                       limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Response headers policies.

        :param policy_type: custom, managed, or empty - both
        :param limit:
        :return: ListResponseHeadersPolicies items ({"Type", "ResponseHeadersPolicy"}), truncated
        """

        request = {"Type": policy_type.lower()} if policy_type else {}
        policies, truncated = self.take(self.aws_api.cloudfront_client.yield_list_response_headers_policies_raw(
            self.cloudfront_region, request), self.clamp_limit(limit))
        return self.redact(policies), truncated

    def get_cache_policy(self, policy_id: str) -> dict[str, Any]:
        """
        Cache policy (managed or custom): TTLs and the headers / cookies / query strings in the cache key.
        Names only, no values: not redacted (the secret-name pass would hide CookieBehavior).

        :param policy_id:
        :return: GetCachePolicy "CachePolicy" with "ETag"
        """

        response = self.aws_api.cloudfront_client.get_cache_policy_raw(self.cloudfront_region, {"Id": policy_id})
        return {**response["CachePolicy"], "ETag": response.get("ETag")}

    def get_origin_request_policy(self, policy_id: str) -> dict[str, Any]:
        """
        Origin request policy (managed or custom): the headers / cookies / query strings forwarded to the origin.
        Names only, no values: not redacted.

        :param policy_id:
        :return: GetOriginRequestPolicy "OriginRequestPolicy" with "ETag"
        """

        response = self.aws_api.cloudfront_client.get_origin_request_policy_raw(self.cloudfront_region,
                                                                                {"Id": policy_id})
        return {**response["OriginRequestPolicy"], "ETag": response.get("ETag")}

    def get_function(self, name_or_arn: str, stage: str = "LIVE", max_chars: int = 20000) -> dict[str, Any]:
        """
        CloudFront Function metadata and code (credentials scrubbed, the first max_chars characters).

        :param name_or_arn: function name or ARN ("arn:aws:cloudfront::<account>:function/<name>")
        :param stage: LIVE or DEVELOPMENT
        :param max_chars:
        :return: DescribeFunction "FunctionSummary" with "Code", "CodeTruncated", "CodeTotalChars"
        """

        request = {"Name": name_or_arn.strip().rsplit("/", 1)[-1], "Stage": (stage or "LIVE").upper()}
        client = self.aws_api.cloudfront_client
        summary = client.describe_function_raw(self.cloudfront_region, request)["FunctionSummary"]
        code = client.get_function_raw(self.cloudfront_region, request).get("FunctionCode") or b""
        text = self.scrub_text(code.decode("utf-8", errors="replace") if isinstance(code, bytes) else str(code))
        max_chars = max(1, min(int(max_chars), self.MAX_FUNCTION_CODE_CHARS))
        return {**self.redact(summary), "Code": text[:max_chars], "CodeTruncated": len(text) > max_chars,
                "CodeTotalChars": len(text)}

    # ---- diagnostics ----

    @staticmethod
    def cache_key_has_origin(cache_policy: dict[str, Any]) -> bool:
        """
        The Origin request header is part of the cache key of a cache policy (and so forwarded to the origin).

        :param cache_policy: GetCachePolicy "CachePolicy"
        """

        headers_config = ((cache_policy.get("CachePolicyConfig") or {}).get(
            "ParametersInCacheKeyAndForwardedToOrigin") or {}).get("HeadersConfig") or {}
        return headers_config.get("HeaderBehavior") == "whitelist" and \
            has_header(cloudfront_items(headers_config.get("Headers")), "Origin")

    @staticmethod
    def origin_request_policy_forwards_origin(origin_request_policy: dict[str, Any]) -> bool:
        """
        An origin request policy forwards the viewer's Origin header to the origin.

        :param origin_request_policy: GetOriginRequestPolicy "OriginRequestPolicy"
        """

        headers_config = (origin_request_policy.get("OriginRequestPolicyConfig") or {}).get("HeadersConfig") or {}
        behavior = headers_config.get("HeaderBehavior")
        names = cloudfront_items(headers_config.get("Headers"))
        if behavior in ("allViewer", "allViewerAndWhitelistCloudFront"):
            return True
        if behavior == "whitelist":
            return has_header(names, "Origin")
        if behavior == "allExcept":
            return not has_header(names, "Origin")
        return False

    @staticmethod
    def legacy_forwards_origin(behavior: dict[str, Any]) -> bool | None:
        """
        Legacy cache settings (ForwardedValues): forwarded headers are also in the cache key.

        :return: None without ForwardedValues
        """

        if "ForwardedValues" not in behavior:
            return None
        headers = cloudfront_items(behavior["ForwardedValues"].get("Headers"))
        return "*" in headers or has_header(headers, "Origin")

    def get_certificate_diagnostics(self, aliases: list[str], viewer_certificate: dict[str, Any]) -> dict[str, Any]:
        """
        Viewer certificate status and whether it covers every alias (ACM certificates only, best effort).
        """

        certificate_arn = viewer_certificate.get("ACMCertificateArn")
        ret: dict[str, Any] = {"CertificateSource": viewer_certificate.get("CertificateSource"),
                               "CertificateArn": certificate_arn, "CertificateStatus": None,
                               "CertificateNotAfter": None, "AliasCoveredByCertificate": None,
                               "AliasesNotCovered": None}
        if viewer_certificate.get("CloudFrontDefaultCertificate"):
            ret.update({"CertificateSource": "cloudfront", "CertificateStatus": "CLOUDFRONT_DEFAULT",
                        "AliasCoveredByCertificate": not aliases, "AliasesNotCovered": aliases})
            return ret
        if not certificate_arn:
            ret["CertificateNote"] = "Not an ACM certificate (IAM server certificate): not inspected"
            return ret
        try:
            certificate = self.aws_api.acm_client.describe_certificate_raw(
                self.get_region(certificate_arn.split(":")[3]), {"CertificateArn": certificate_arn})["Certificate"]
        except AWSAPIError as error_inst:
            if error_inst.is_not_found:
                ret["CertificateStatus"] = "MISSING"
            else:
                ret["CertificateError"] = str(error_inst)
            return ret
        names = certificate.get("SubjectAlternativeNames") or [certificate.get("DomainName") or ""]
        not_covered = [alias for alias in aliases if not self.name_covered(alias, names)]
        ret.update({"CertificateStatus": certificate.get("Status"), "CertificateNotAfter": certificate.get("NotAfter"),
                    "CertificateNames": names, "AliasCoveredByCertificate": not not_covered,
                    "AliasesNotCovered": not_covered})
        return ret

    # pylint: disable= too-many-locals
    def get_behavior_diagnostics(self, path_pattern: str, behavior: dict[str, Any], origins: dict[str, Any],
                                 get_policy: Callable[[str, str], dict[str, Any] | None]) -> dict[str, Any]:
        """
        Where CORS headers can come from and whether the Origin header is in the cache key / forwarded, for one
        cache behavior.

        :param path_pattern: "*" for the default cache behavior
        :param behavior: DefaultCacheBehavior or a CacheBehaviors item
        :param origins: {origin id: Origins item}
        :param get_policy: (kind, id) -> policy, None when it could not be read
        :return:
        """

        sources = []
        response_headers_policy_id = behavior.get("ResponseHeadersPolicyId")
        if response_headers_policy_id:
            policy = get_policy("response_headers", response_headers_policy_id)
            if policy is None or (policy.get("ResponseHeadersPolicyConfig") or {}).get("CorsConfig"):
                sources.append("response_headers_policy")
        if any(association.get("EventType") in self.RESPONSE_EVENT_TYPES
               for association in cloudfront_items(behavior.get("LambdaFunctionAssociations"))):
            sources.append("lambda_edge")
        if any(association.get("EventType") in self.RESPONSE_EVENT_TYPES
               for association in cloudfront_items(behavior.get("FunctionAssociations"))):
            sources.append("cloudfront_function")

        origin_in_cache_key = self.legacy_forwards_origin(behavior)
        forwards_origin = origin_in_cache_key
        if behavior.get("CachePolicyId"):
            cache_policy = get_policy("cache", behavior["CachePolicyId"])
            origin_in_cache_key = None if cache_policy is None else self.cache_key_has_origin(cache_policy)
            forwards_origin = origin_in_cache_key
            if not forwards_origin and behavior.get("OriginRequestPolicyId"):
                origin_request_policy = get_policy("origin_request", behavior["OriginRequestPolicyId"])
                if origin_request_policy is None:
                    forwards_origin = None
                elif self.origin_request_policy_forwards_origin(origin_request_policy):
                    forwards_origin = True

        origin = origins.get(behavior.get("TargetOriginId"), {})
        return {"PathPattern": path_pattern, "TargetOriginId": behavior.get("TargetOriginId"),
                "TargetOriginIsS3": "S3OriginConfig" in origin or bool(self.S3_DOMAIN_PATTERN.search(
                    (origin.get("DomainName") or "").lower())),
                "CorsHeadersSources": sources,
                "CorsHeadersSource": sources[0] if len(sources) == 1 else ("multiple" if sources else "none"),
                "OriginHeaderInCacheKey": origin_in_cache_key, "ForwardsOriginHeader": forwards_origin}

    def get_distribution_diagnostics(self, distribution: dict[str, Any]) -> dict[str, Any]:
        """
        Facts derived from the distribution configuration, the policies it references and its ACM certificate.
        Policies and the certificate that cannot be read give null values and an entry in "Errors".

        :param distribution: get_distribution result
        :return: certificate fields (see get_certificate_diagnostics), the default cache behavior's
            CorsHeadersSource(s) / OriginHeaderInCacheKey / ForwardsOriginHeader, "CacheBehaviors" (the same per
            path pattern), "S3OriginCorsNotes", "Errors"
        """

        config = distribution.get("DistributionConfig") or {}
        diagnostics = self.get_certificate_diagnostics(cloudfront_items(config.get("Aliases")),
                                                       config.get("ViewerCertificate") or {})
        errors: list[str] = []
        policies: dict[tuple[str, str], dict[str, Any] | None] = {}
        getters = {"response_headers": self.get_response_headers_policy, "cache": self.get_cache_policy,
                   "origin_request": self.get_origin_request_policy}

        def get_policy(kind: str, policy_id: str) -> dict[str, Any] | None:
            if (kind, policy_id) not in policies:
                try:
                    policies[(kind, policy_id)] = getters[kind](policy_id)
                except AWSAPIError as error_inst:
                    errors.append(f"{kind} policy {policy_id}: {error_inst}")
                    policies[(kind, policy_id)] = None
            return policies[(kind, policy_id)]

        origins = {origin["Id"]: origin for origin in cloudfront_items(config.get("Origins"))}
        behaviors = [self.get_behavior_diagnostics("*", config.get("DefaultCacheBehavior") or {}, origins, get_policy)]
        behaviors += [self.get_behavior_diagnostics(behavior.get("PathPattern"), behavior, origins, get_policy)
                      for behavior in cloudfront_items(config.get("CacheBehaviors"))]
        default = behaviors[0]
        diagnostics.update({key: default[key] for key in ["CorsHeadersSource", "CorsHeadersSources",
                                                          "OriginHeaderInCacheKey", "ForwardsOriginHeader"]})
        diagnostics["CacheBehaviors"] = behaviors[1:]
        diagnostics["S3OriginCorsNotes"] = [
            f"Path {behavior['PathPattern']}: origin {behavior['TargetOriginId']} is S3 and CloudFront adds no CORS "
            f"headers; they come only from the bucket CORS configuration, which S3 applies only to requests with an "
            f"Origin header (forwards_origin_header: {behavior['ForwardsOriginHeader']})"
            for behavior in behaviors if behavior["TargetOriginIsS3"] and not behavior["CorsHeadersSources"]]
        diagnostics["Errors"] = errors
        return diagnostics
