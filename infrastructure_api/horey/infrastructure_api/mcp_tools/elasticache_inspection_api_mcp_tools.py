"""
MCP tools of horey.infrastructure_api ElastiCacheInspectionAPI: serverless caches, RBAC users and user groups (never
passwords), events, and a server-side AUTH check with a Secrets Manager password that is never returned.
"""

from typing import Any

from horey.infrastructure_api.elasticache_inspection_api import ElastiCacheInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.secrets_api import SecretsAPI
from horey.infrastructure_api.secrets_api_configuration_policy import SecretsAPIConfigurationPolicy


class ElastiCacheInspectionAPIMCPTools(BaseMCPTools):
    """
    ElastiCacheInspectionAPI tools.
    """

    def elasticache(self, configuration_name: str | None) -> ElastiCacheInspectionAPI:
        """
        ElastiCacheInspectionAPI of the configuration environment.
        """

        return ElastiCacheInspectionAPI(self.environment_api(configuration_name))

    def secrets_api(self, configuration_name: str | None, region: str | None) -> SecretsAPI:
        """
        SecretsAPI of the configuration environment, reading in region (default: the secrets region).
        """

        api = self.environment_api(configuration_name)
        secrets_api_configuration = SecretsAPIConfigurationPolicy()
        secrets_api_configuration.region = region or api.configuration.secrets_manager_region
        return SecretsAPI(secrets_api_configuration, api)

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def elasticache_list_serverless_caches(name_contains: str = "", limit: int = 50,
                                               configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the ElastiCache serverless caches of the environment region: name, status, engine and version,
            endpoint and reader endpoint, security groups, subnets, user group id, usage limits.
            name_contains: case-insensitive substring. limit: 1-500; truncated: more exist.
            """
            caches, truncated = self.elasticache(configuration_name).list_serverless_caches(
                name_contains=name_contains, limit=limit)
            return page(to_snake(caches), truncated)

        @self.registry.tool(read_only=True)
        def elasticache_get_serverless_cache(name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe an ElastiCache serverless cache: status, engine and version, endpoint and reader endpoint,
            security group ids, subnet ids, KMS key, usage limits, snapshot settings, user_group_id and user_group (the
            attached RBAC user group: status, member user_ids, pending changes; null when none is attached - then any
            client connects without a user).
            """
            return to_snake(self.elasticache(configuration_name).get_serverless_cache(name))

        @self.registry.tool(read_only=True)
        def elasticache_list_user_groups(limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the ElastiCache RBAC user groups: id, status, engine, member user_ids, pending changes (users to add
            or remove), attached replication groups and serverless caches. limit: 1-500; truncated: more exist.
            """
            groups, truncated = self.elasticache(configuration_name).list_user_groups(limit=limit)
            return page(to_snake(groups), truncated)

        @self.registry.tool(read_only=True)
        def elasticache_get_user_group(user_group_id: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe an ElastiCache RBAC user group: status, engine, member user_ids, pending changes, attached
            replication groups and serverless caches.
            """
            return to_snake(self.elasticache(configuration_name).get_user_group(user_group_id))

        @self.registry.tool(read_only=True)
        def elasticache_list_users(limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the ElastiCache RBAC users: user id and name, status, engine, access string, authentication type and
            password count, user group ids. AWS never returns password values. limit: 1-500; truncated: more exist.
            """
            users, truncated = self.elasticache(configuration_name).list_users(limit=limit)
            return page(to_snake(users), truncated)

        @self.registry.tool(read_only=True)
        def elasticache_get_user(user_id: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe an ElastiCache RBAC user: user name (the one sent in AUTH), status (active, modifying...),
            engine, access string, authentication type (password, no-password, iam) and password count, user group ids.
            AWS never returns password values.
            """
            return to_snake(self.elasticache(configuration_name).get_user(user_id))

        @self.registry.tool(read_only=True)
        def elasticache_validate_user_auth(cache_name: str, user_id: str, secret_name: str, secret_key: str = "",
                                           secret_region: str | None = None,
                                           configuration_name: str | None = None) -> dict[str, Any]:
            """
            Check a password without exposing it: read it from a Secrets Manager secret and send Redis/Valkey
            AUTH <user name> <password> to the serverless cache endpoint (TLS), both on the MCP server. Returns ok
            and the server error only (e.g. WRONGPASS), never the password, plus the user status and whether the user
            is in the cache's user group. Needs a network path from the MCP server to the cache and
            secretsmanager:GetSecretValue. secret_key: key of the password when the secret is a JSON object, empty -
            the whole secret string. secret_region: default - the environment secrets region.
            """
            password = ElastiCacheInspectionAPI.password_from_secret(
                self.secrets_api(configuration_name, secret_region).get_secret(secret_name), secret_key)
            result = self.elasticache(configuration_name).validate_user_auth(cache_name, user_id, password)
            return {**result, "secret_name": secret_name}

        @self.registry.tool(read_only=True)
        def elasticache_describe_events(source_type: str = "", source_identifier: str = "", duration_minutes: int = 60,
                                        limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List ElastiCache events of the last duration_minutes (1-20160, 14 days), newest first: source, type, date,
            message (e.g. user group modified, cache failover, scaling). source_type: cache-cluster,
            cache-parameter-group, cache-security-group, cache-subnet-group, replication-group, serverless-cache,
            serverless-cache-snapshot, user, user-group; empty - all. source_identifier (needs source_type): e.g. the
            serverless cache name or user id. limit: 1-500; truncated: more exist.
            """
            events, truncated = self.elasticache(configuration_name).describe_events(
                source_type=source_type, source_identifier=source_identifier, duration_minutes=duration_minutes,
                limit=limit)
            return page(to_snake(events), truncated)
