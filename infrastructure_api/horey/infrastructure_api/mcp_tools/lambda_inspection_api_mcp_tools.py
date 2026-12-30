"""
MCP tools of horey.infrastructure_api LambdaInspectionAPI: read-only Lambda functions (Lambda@Edge included):
configuration without environment values, versions, source code of zip-packaged functions.
"""

from typing import Any

from horey.infrastructure_api.lambda_inspection_api import LambdaInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


def function_summary(configuration: dict[str, Any]) -> dict[str, Any]:
    """
    Function configuration: runtime, handler, role, limits, code identity, state, environment variable names.
    """

    vpc_config = configuration.get("VpcConfig") or {}
    return {"name": configuration.get("FunctionName"), "arn": configuration.get("FunctionArn"),
            "version": configuration.get("Version"), "description": configuration.get("Description"),
            "runtime": configuration.get("Runtime"), "handler": configuration.get("Handler"),
            "role": configuration.get("Role"), "memory_size": configuration.get("MemorySize"),
            "timeout": configuration.get("Timeout"),
            "ephemeral_storage_mb": (configuration.get("EphemeralStorage") or {}).get("Size"),
            "architectures": configuration.get("Architectures", []), "package_type": configuration.get("PackageType"),
            "last_modified": configuration.get("LastModified"), "code_size": configuration.get("CodeSize"),
            "code_sha256": configuration.get("CodeSha256"), "state": configuration.get("State"),
            "state_reason": configuration.get("StateReason"),
            "last_update_status": configuration.get("LastUpdateStatus"),
            "last_update_status_reason": configuration.get("LastUpdateStatusReason"),
            "environment_variable_names": sorted(((configuration.get("Environment") or {}).get("Variables") or {})),
            "layers": [{"arn": layer.get("Arn"), "code_size": layer.get("CodeSize")}
                       for layer in configuration.get("Layers", [])],
            "vpc_config": {"vpc_id": vpc_config.get("VpcId"), "subnet_ids": vpc_config.get("SubnetIds", []),
                           "security_group_ids": vpc_config.get("SecurityGroupIds", [])}
            if vpc_config.get("VpcId") else None,
            "master_arn": configuration.get("MasterArn"),
            "tracing_mode": (configuration.get("TracingConfig") or {}).get("Mode"),
            "log_group": (configuration.get("LoggingConfig") or {}).get("LogGroup")}


class LambdaInspectionAPIMCPTools(BaseMCPTools):
    """
    LambdaInspectionAPI tools.
    """

    def lambda_api(self, configuration_name: str | None) -> LambdaInspectionAPI:
        """
        LambdaInspectionAPI of the configuration environment.
        """

        return LambdaInspectionAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def lambda_get_function(function_name_or_arn: str, qualifier: str = "", region: str = "",
                                configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get a Lambda function's configuration: runtime, handler, role, memory, timeout, architectures, last
            modified, code size and SHA-256 (compare versions), state and last update status with reasons, layers,
            VPC, log group, environment variable NAMES (values are never returned), master_arn for Lambda@Edge
            replicas. Use it for Lambda@Edge ARNs from cloudfront_get_distribution (lambda_function_associations) or
            any function. function_name_or_arn: name, ARN or qualified ARN ("...:function:name:3").
            qualifier: version or alias, empty - $LATEST or the ARN's. region: default the ARN's region; Lambda@Edge
            functions are in us-east-1 (a replica name "us-east-1.<name>" is read there); else the environment region.
            """
            return function_summary(self.lambda_api(configuration_name).get_function(
                function_name_or_arn, qualifier=qualifier, region=region))

        @self.registry.tool(read_only=True)
        def lambda_list_versions(function_name_or_arn: str, region: str = "", limit: int = 50,
                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the published versions of a Lambda function, newest first ($LATEST first): version, last modified,
            code SHA-256 and size, runtime, description, environment variable names. Use it to see which version a
            CloudFront association pins and what changed between versions (same code_sha256 = same code).
            function_name_or_arn: name or unqualified ARN. region: as lambda_get_function. limit: 1-500; truncated:
            more exist.
            """
            versions, truncated = self.lambda_api(configuration_name).list_versions(function_name_or_arn,
                                                                                    region=region, limit=limit)
            return page([function_summary(version) for version in versions], truncated)

        @self.registry.tool(read_only=True)
        def lambda_get_function_code(function_name_or_arn: str, qualifier: str = "", region: str = "",
                                     max_chars: int = 20000, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Read the source code of a zip-packaged Lambda function, e.g. the Lambda@Edge viewer-response function that
            sets security headers (CSP, X-Frame-Options, HSTS) or CORS headers: the text of its .js, .mjs, .cjs, .py
            and .json files outside node_modules (at most 25, shallowest first), each cut to max_chars with
            truncated: true, credentials scrubbed; skipped_files counts the others. The code zip (at most 2 MiB) is
            downloaded on the MCP server and unzipped in memory; the zip and its download URL are never returned.
            Not for container image functions.
            function_name_or_arn: name, ARN or qualified ARN (Lambda@Edge associations pin a version). qualifier:
            version or alias. region: as lambda_get_function. max_chars: per file, 1-200000.
            """
            code = self.lambda_api(configuration_name).get_function_code(
                function_name_or_arn, qualifier=qualifier, region=region, max_chars=max_chars)
            return {"function": function_summary(code["Configuration"]), "files": to_snake(code["Files"]),
                    "skipped_files": to_snake(code["SkippedFiles"])}
