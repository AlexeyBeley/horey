"""
Read-only inspection of ElastiCache: serverless caches, RBAC users and user groups (never passwords), events,
and a server-side Redis/Valkey AUTH check returning only ok or the server error.
"""

import json
import socket
import ssl
from typing import Any

from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.infrastructure_api.inspection_api import InspectionAPI


class ElastiCacheInspectionAPI(InspectionAPI):
    """
    ElastiCache serverless caches, users and user groups.
    """

    AWS_OPERATIONS = {
        "elasticache": {"describe_serverless_caches": "elasticache:DescribeServerlessCaches",
                        "describe_user_groups": "elasticache:DescribeUserGroups",
                        "describe_users": "elasticache:DescribeUsers",
                        "describe_events": "elasticache:DescribeEvents"},
    }

    # DescribeEvents Duration limit: 14 days.
    MAX_EVENTS_DURATION_MINUTES = 20160
    EVENT_SOURCE_TYPES = ("cache-cluster", "cache-parameter-group", "cache-security-group", "cache-subnet-group",
                          "replication-group", "serverless-cache", "serverless-cache-snapshot", "user", "user-group")
    REDIS_TIMEOUT_SECONDS = 5
    REDIS_MAX_REPLY_BYTES = 4096

    @staticmethod
    def first(items: Any, operation: str, code: str, message: str) -> dict[str, Any]:
        """
        The first item of a Describe call filtered by id; AWSAPIError not_found when there is none.
        """

        for item in items:
            return item
        raise AWSAPIError("elasticache", operation, code, message)

    def list_serverless_caches(self, name_contains: str = "",
                               limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Serverless caches of the region.

        :return: DescribeServerlessCaches items, truncated
        """

        return self.take(self.aws_api.elasticache_client.yield_describe_serverless_caches_raw(self.region),
                         self.clamp_limit(limit),
                         predicate=lambda cache: self.contains(cache.get("ServerlessCacheName"), name_contains))

    def get_serverless_cache(self, name: str, include_user_group: bool = True) -> dict[str, Any]:
        """
        One serverless cache with its "UserGroup" (DescribeUserGroups item, None without a user group).

        :param name: ServerlessCacheName
        :param include_user_group:
        :return: DescribeServerlessCaches item
        :raises AWSAPIError: ServerlessCacheNotFoundFault
        """

        cache = self.first(self.aws_api.elasticache_client.yield_describe_serverless_caches_raw(
            self.region, {"ServerlessCacheName": name}), "DescribeServerlessCaches", "ServerlessCacheNotFoundFault",
            f"Serverless cache {name} not found")
        if include_user_group:
            cache["UserGroup"] = self.get_user_group(cache["UserGroupId"]) if cache.get("UserGroupId") else None
        return cache

    def list_user_groups(self, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        RBAC user groups: member user ids, status, attached replication groups and serverless caches.

        :return: DescribeUserGroups items, truncated
        """

        return self.take(self.aws_api.elasticache_client.yield_describe_user_groups_raw(self.region),
                         self.clamp_limit(limit))

    def get_user_group(self, user_group_id: str) -> dict[str, Any]:
        """
        One user group.

        :raises AWSAPIError: UserGroupNotFound
        """

        return self.first(self.aws_api.elasticache_client.yield_describe_user_groups_raw(
            self.region, {"UserGroupId": user_group_id}), "DescribeUserGroups", "UserGroupNotFound",
            f"User group {user_group_id} not found")

    def list_users(self, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        RBAC users: status, access string, authentication type and password count, user groups. AWS never returns
        passwords.

        :return: DescribeUsers items, truncated
        """

        return self.take(self.aws_api.elasticache_client.yield_describe_users_raw(self.region),
                         self.clamp_limit(limit))

    def get_user(self, user_id: str) -> dict[str, Any]:
        """
        One user.

        :raises AWSAPIError: UserNotFound
        """

        return self.first(self.aws_api.elasticache_client.yield_describe_users_raw(self.region, {"UserId": user_id}),
                          "DescribeUsers", "UserNotFound", f"User {user_id} not found")

    def describe_events(self, source_type: str = "", source_identifier: str = "", duration_minutes: int = 60,
                        limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Events of the last duration_minutes, newest first.

        :param source_type: one of EVENT_SOURCE_TYPES, empty - all
        :param source_identifier: e.g. the serverless cache name, requires source_type
        :param duration_minutes: 1 - 20160 (14 days)
        :param limit:
        :return: DescribeEvents items, truncated
        """

        if source_type and source_type not in self.EVENT_SOURCE_TYPES:
            raise ValueError(f"source_type must be one of {', '.join(self.EVENT_SOURCE_TYPES)}: {source_type}")
        if source_identifier and not source_type:
            raise ValueError("source_identifier requires source_type")
        request: dict[str, Any] = {"Duration": max(1, min(int(duration_minutes), self.MAX_EVENTS_DURATION_MINUTES))}
        if source_type:
            request["SourceType"] = source_type
        if source_identifier:
            request["SourceIdentifier"] = source_identifier
        return self.take(self.aws_api.elasticache_client.yield_describe_events_raw(self.region, request),
                         self.clamp_limit(limit))

    @staticmethod
    def password_from_secret(secret_value: str, secret_key: str = "") -> str:
        """
        The password in a Secrets Manager secret string. Errors never contain the value.

        :param secret_value: plain password, or a JSON object when secret_key is set
        :param secret_key: key of the password in a JSON secret, empty - the whole string
        :return:
        """

        if not secret_key:
            if secret_value.lstrip().startswith("{"):
                raise ValueError("The secret is a JSON object: pass the key of the password as secret_key")
            return secret_value
        try:
            value = json.loads(secret_value)
        except ValueError as error_inst:
            raise ValueError(f"The secret is not a JSON object, it has no key {secret_key}") from error_inst
        if not isinstance(value, dict) or not isinstance(value.get(secret_key), str):
            raise ValueError(f"The secret JSON has no string key {secret_key}")
        return value[secret_key]

    def validate_user_auth(self, cache_name: str, user_id: str, password: str) -> dict[str, Any]:
        """
        Redis/Valkey AUTH <user name> <password> against the serverless cache endpoint (TLS), from the host running
        this code: it needs a network path to the cache. The password is never returned or logged.

        :param cache_name: ServerlessCacheName
        :param user_id: ElastiCache UserId, its UserName is sent in AUTH
        :param password:
        :return: {"ok", "error", "endpoint", cache, user and user group facts}
        """

        cache = self.get_serverless_cache(cache_name, include_user_group=False)
        user = self.get_user(user_id)
        endpoint = cache.get("Endpoint") or {}
        ret: dict[str, Any] = {"cache_name": cache_name, "cache_status": cache.get("Status"),
                               "user_id": user_id, "user_name": user.get("UserName"), "user_status": user.get("Status"),
                               "authentication_type": (user.get("Authentication") or {}).get("Type"),
                               "cache_user_group_id": cache.get("UserGroupId"),
                               "user_in_cache_user_group": bool(cache.get("UserGroupId")) and
                                                           cache.get("UserGroupId") in user.get("UserGroupIds", []),
                               "endpoint": None, "ok": False, "error": None}
        if not endpoint.get("Address"):
            ret["error"] = f"The cache has no endpoint (status {cache.get('Status')})"
            return ret
        ret["endpoint"] = f"{endpoint['Address']}:{endpoint.get('Port', 6379)}"
        try:
            error = self.redis_auth(endpoint["Address"], int(endpoint.get("Port", 6379)), user["UserName"], password)
        except (OSError, ValueError) as error_inst:
            error = f"Connection failed: {type(error_inst).__name__}: {error_inst}"
        if error is not None:
            error = self.scrub_text(error.replace(password, self.REDACTED) if password else error)
        ret["ok"] = error is None
        ret["error"] = error
        return ret

    @classmethod
    def open_redis_connection(cls, host: str, port: int) -> Any:
        """
        TLS connection to a cache endpoint, the certificate verified against the host name.
        """

        sock = socket.create_connection((host, port), timeout=cls.REDIS_TIMEOUT_SECONDS)
        try:
            return ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        except Exception:
            sock.close()
            raise

    @staticmethod
    def resp_command(*parts: str) -> bytes:
        """
        A RESP array of bulk strings.
        """

        ret = f"*{len(parts)}\r\n".encode()
        for part in parts:
            data = part.encode()
            ret += f"${len(data)}\r\n".encode() + data + b"\r\n"
        return ret

    @classmethod
    def redis_auth(cls, host: str, port: int, user_name: str, password: str) -> str | None:
        """
        One AUTH command.

        :return: None - authenticated, else the server error (e.g. "WRONGPASS invalid username-password pair...")
        :raises OSError: connection, TLS or timeout errors
        """

        connection = cls.open_redis_connection(host, port)
        try:
            connection.sendall(cls.resp_command("AUTH", user_name, password))
            reply = b""
            while b"\r\n" not in reply and len(reply) < cls.REDIS_MAX_REPLY_BYTES:
                chunk = connection.recv(cls.REDIS_MAX_REPLY_BYTES)
                if not chunk:
                    break
                reply += chunk
        finally:
            connection.close()
        line = reply.split(b"\r\n", 1)[0].decode("utf-8", errors="replace")
        if line == "+OK":
            return None
        if line.startswith("-"):
            return line[1:]
        return f"Unexpected reply: {line[:200]!r}" if line else "The connection was closed without a reply"
