"""
Inspection tools, P3: ElastiCache serverless caches, RBAC users and user groups, events, the server-side AUTH check;
Secrets Manager metadata; the ecs_set_desired_count write tool. AWS stubbed with botocore Stubber, Redis connections
and secret values faked.
"""

import asyncio
import copy
import datetime
import json
from typing import Any

import pytest
from inspection_stubs import NOW, StubbedAWS, arn, call, call_error, fixture_aws, fixture_mcp_server  # pylint: disable= unused-import
from mcp.server.mcpserver import MCPServer

from horey.infrastructure_api.elasticache_inspection_api import ElastiCacheInspectionAPI
from horey.infrastructure_api.secrets_api import SecretsAPI

# pylint: disable= missing-function-docstring

CACHE = "cache-horey"
USER_GROUP = "user-group-horey"
USER_ID = "user-id-horey"
USER_NAME = "user-horey"
PASSWORD = "password-value-horey"
SECRET = "secret-horey"
VERSION_ID = "00000000-0000-0000-0000-000000000000"
CLUSTER = "cluster-horey"
SERVICE = "service-horey"

CACHE_ITEM = {"ServerlessCacheName": CACHE, "Status": "available", "Engine": "valkey",
              "Endpoint": {"Address": "cache-horey.serverless.use1.cache.amazonaws.com", "Port": 6379},
              "SecurityGroupIds": ["sg-horey"], "SubnetIds": ["subnet-horey"], "UserGroupId": USER_GROUP}
USER_GROUP_ITEM = {"UserGroupId": USER_GROUP, "Status": "active", "Engine": "valkey", "UserIds": ["default", USER_ID],
                   "ServerlessCaches": [CACHE]}
USER_ITEM = {"UserId": USER_ID, "UserName": USER_NAME, "Status": "active", "Engine": "valkey",
             "AccessString": "on ~* +@all", "UserGroupIds": [USER_GROUP],
             "Authentication": {"Type": "password", "PasswordCount": 1}}

TOOLS = {
    "elasticache_list_serverless_caches": ({}, "elasticache", "describe_serverless_caches",
                                           "ServerlessCacheNotFoundFault"),
    "elasticache_get_serverless_cache": ({"name": CACHE}, "elasticache", "describe_serverless_caches",
                                         "ServerlessCacheNotFoundFault"),
    "elasticache_list_user_groups": ({}, "elasticache", "describe_user_groups", "UserGroupNotFound"),
    "elasticache_get_user_group": ({"user_group_id": USER_GROUP}, "elasticache", "describe_user_groups",
                                   "UserGroupNotFound"),
    "elasticache_list_users": ({}, "elasticache", "describe_users", "UserNotFound"),
    "elasticache_get_user": ({"user_id": USER_ID}, "elasticache", "describe_users", "UserNotFound"),
    "elasticache_describe_events": ({}, "elasticache", "describe_events", "InvalidParameterValue"),
    "secretsmanager_describe_secret": ({"secret_name": SECRET}, "secretsmanager", "describe_secret",
                                       "ResourceNotFoundException"),
}

LIST_TOOLS = {
    "elasticache_list_serverless_caches": ("describe_serverless_caches", "ServerlessCaches", CACHE_ITEM),
    "elasticache_list_user_groups": ("describe_user_groups", "UserGroups", USER_GROUP_ITEM),
    "elasticache_list_users": ("describe_users", "Users", USER_ITEM),
    "elasticache_describe_events": ("describe_events", "Events", {"SourceIdentifier": CACHE, "Message": "m"}),
}


class FakeRedisConnection:
    """
    Records what was sent, answers with reply.
    """

    def __init__(self, reply: bytes) -> None:
        self.reply = reply
        self.sent = b""
        self.closed = False

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, _size: int) -> bytes:
        reply, self.reply = self.reply, b""
        return reply

    def close(self) -> None:
        self.closed = True


@pytest.fixture(name="redis")
def fixture_redis(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """
    Fake cache endpoint and secret: {"reply": bytes, "error": connection exception or None, "connections": [...],
    "secret": value}.
    """

    state: dict[str, Any] = {"reply": b"+OK\r\n", "error": None, "connections": [], "secret": PASSWORD,
                             "secret_names": []}

    def open_redis_connection(_cls: Any, host: str, port: int) -> FakeRedisConnection:
        if state["error"] is not None:
            raise state["error"]  # pylint: disable= raising-bad-type
        connection = FakeRedisConnection(state["reply"])
        state["connections"].append((host, port, connection))
        return connection

    def get_secret(_self: SecretsAPI, secret_name: str, ignore_missing: bool = False) -> str:
        del ignore_missing
        state["secret_names"].append(secret_name)
        return state["secret"]

    monkeypatch.setattr(ElastiCacheInspectionAPI, "open_redis_connection", classmethod(open_redis_connection))
    monkeypatch.setattr(SecretsAPI, "get_secret", get_secret)
    return state


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_access_denied(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, _ = TOOLS[tool_name]
    aws.error(service_name, operation, "AccessDenied", "User: role-horey is not authorized", 403)
    text = call_error(mcp_server, tool_name, arguments)
    assert "AccessDenied (access_denied)" in text and "is not authorized" in text


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_not_found(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, service_name, operation, code = TOOLS[tool_name]
    aws.error(service_name, operation, code, "resource-horey not found")
    text = call_error(mcp_server, tool_name, arguments)
    assert code in text and "resource-horey not found" in text
    if "NotFound" in code:
        assert f"{code} (not_found)" in text


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(LIST_TOOLS))
def test_list_empty_and_truncated(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    operation, key, item = LIST_TOOLS[tool_name]
    aws.add("elasticache", operation, {key: []})
    assert call(mcp_server, tool_name)["count"] == 0
    aws.add("elasticache", operation, {key: [copy.deepcopy(item), copy.deepcopy(item)]})
    result = call(mcp_server, tool_name, {"limit": 1})
    assert result["count"] == 1 and result["truncated"] is True


# ---- ElastiCache ----

@pytest.mark.unit
def test_get_serverless_cache_with_user_group(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elasticache", "describe_serverless_caches", {"ServerlessCaches": [copy.deepcopy(CACHE_ITEM)]},
            expected_params={"ServerlessCacheName": CACHE})
    aws.add("elasticache", "describe_user_groups", {"UserGroups": [copy.deepcopy(USER_GROUP_ITEM)]},
            expected_params={"UserGroupId": USER_GROUP})
    result = call(mcp_server, "elasticache_get_serverless_cache", {"name": CACHE})
    assert result["endpoint"] == {"address": CACHE_ITEM["Endpoint"]["Address"], "port": 6379}
    assert result["security_group_ids"] == ["sg-horey"] and result["subnet_ids"] == ["subnet-horey"]
    assert result["user_group"]["user_ids"] == ["default", USER_ID]
    assert result["user_group"]["serverless_caches"] == [CACHE]


@pytest.mark.unit
def test_get_serverless_cache_without_user_group(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    cache = {key: value for key, value in CACHE_ITEM.items() if key != "UserGroupId"}
    aws.add("elasticache", "describe_serverless_caches", {"ServerlessCaches": [cache]})
    assert call(mcp_server, "elasticache_get_serverless_cache", {"name": CACHE})["user_group"] is None


@pytest.mark.unit
def test_get_serverless_cache_empty_response_is_not_found(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elasticache", "describe_serverless_caches", {"ServerlessCaches": []})
    assert "ServerlessCacheNotFoundFault (not_found)" in call_error(mcp_server, "elasticache_get_serverless_cache",
                                                                    {"name": CACHE})


@pytest.mark.unit
def test_get_user_and_user_group(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elasticache", "describe_users", {"Users": [copy.deepcopy(USER_ITEM)]}, expected_params={"UserId": USER_ID})
    result = call(mcp_server, "elasticache_get_user", {"user_id": USER_ID})
    assert result["authentication"] == {"type": "password", "password_count": 1}
    assert result["access_string"] == "on ~* +@all" and result["user_group_ids"] == [USER_GROUP]
    aws.add("elasticache", "describe_user_groups", {"UserGroups": [copy.deepcopy(USER_GROUP_ITEM)]},
            expected_params={"UserGroupId": USER_GROUP})
    assert call(mcp_server, "elasticache_get_user_group", {"user_group_id": USER_GROUP})["status"] == "active"


@pytest.mark.unit
def test_describe_events(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("elasticache", "describe_events", {"Events": [
        {"SourceIdentifier": USER_GROUP, "SourceType": "user-group", "Message": "User group modified", "Date": NOW}]},
            expected_params={"Duration": 20160, "SourceType": "user-group", "SourceIdentifier": USER_GROUP})
    result = call(mcp_server, "elasticache_describe_events", {"source_type": "user-group",
                                                              "source_identifier": USER_GROUP,
                                                              "duration_minutes": 100000})
    assert result["items"] == [{"source_identifier": USER_GROUP, "source_type": "user-group",
                                "message": "User group modified", "date": "2026-12-16T10:00:00Z"}]


@pytest.mark.unit
@pytest.mark.parametrize("arguments, message", [({"source_type": "cache"}, "source_type must be one of"),
                                                ({"source_identifier": CACHE}, "requires source_type")])
def test_describe_events_invalid(mcp_server: MCPServer, arguments: dict[str, Any], message: str) -> None:
    assert message in call_error(mcp_server, "elasticache_describe_events", arguments)


def add_cache_and_user(aws: StubbedAWS, user: dict[str, Any] | None = None) -> None:
    aws.add("elasticache", "describe_serverless_caches", {"ServerlessCaches": [copy.deepcopy(CACHE_ITEM)]},
            expected_params={"ServerlessCacheName": CACHE})
    aws.add("elasticache", "describe_users", {"Users": [copy.deepcopy(user or USER_ITEM)]},
            expected_params={"UserId": USER_ID})


VALIDATE_ARGUMENTS = {"cache_name": CACHE, "user_id": USER_ID, "secret_name": SECRET}


@pytest.mark.unit
def test_validate_user_auth_ok(aws: StubbedAWS, mcp_server: MCPServer, redis: dict[str, Any]) -> None:
    add_cache_and_user(aws)
    result = call(mcp_server, "elasticache_validate_user_auth", VALIDATE_ARGUMENTS)
    assert result["ok"] is True and result["error"] is None
    assert result["user_name"] == USER_NAME and result["user_in_cache_user_group"] is True
    assert result["endpoint"] == f"{CACHE_ITEM['Endpoint']['Address']}:6379"
    host, port, connection = redis["connections"][0]
    assert (host, port) == (CACHE_ITEM["Endpoint"]["Address"], 6379) and connection.closed
    assert connection.sent == ElastiCacheInspectionAPI.resp_command("AUTH", USER_NAME, PASSWORD)
    assert redis["secret_names"] == [SECRET]
    assert PASSWORD not in json.dumps(result)


@pytest.mark.unit
def test_validate_user_auth_wrong_password(aws: StubbedAWS, mcp_server: MCPServer, redis: dict[str, Any]) -> None:
    add_cache_and_user(aws, {**USER_ITEM, "UserGroupIds": []})
    redis["reply"] = b"-WRONGPASS invalid username-password pair or user is disabled.\r\n"
    result = call(mcp_server, "elasticache_validate_user_auth", VALIDATE_ARGUMENTS)
    assert result["ok"] is False and result["error"].startswith("WRONGPASS")
    assert result["user_in_cache_user_group"] is False


@pytest.mark.unit
def test_validate_user_auth_password_never_in_error(aws: StubbedAWS, mcp_server: MCPServer,
                                                    redis: dict[str, Any]) -> None:
    add_cache_and_user(aws)
    redis["reply"] = f"-ERR unexpected {PASSWORD}\r\n".encode()
    result = call(mcp_server, "elasticache_validate_user_auth", VALIDATE_ARGUMENTS)
    assert result["ok"] is False and PASSWORD not in json.dumps(result)


@pytest.mark.unit
def test_validate_user_auth_connection_error(aws: StubbedAWS, mcp_server: MCPServer, redis: dict[str, Any]) -> None:
    add_cache_and_user(aws)
    redis["error"] = TimeoutError("timed out")
    result = call(mcp_server, "elasticache_validate_user_auth", VALIDATE_ARGUMENTS)
    assert result["ok"] is False and result["error"] == "Connection failed: TimeoutError: timed out"


@pytest.mark.unit
def test_validate_user_auth_json_secret(aws: StubbedAWS, mcp_server: MCPServer, redis: dict[str, Any]) -> None:
    redis["secret"] = json.dumps({"username": USER_NAME, "password": PASSWORD})
    text = call_error(mcp_server, "elasticache_validate_user_auth", VALIDATE_ARGUMENTS)
    assert "pass the key of the password as secret_key" in text and PASSWORD not in text
    text = call_error(mcp_server, "elasticache_validate_user_auth", {**VALIDATE_ARGUMENTS, "secret_key": "token"})
    assert "no string key token" in text and PASSWORD not in text
    add_cache_and_user(aws)
    result = call(mcp_server, "elasticache_validate_user_auth", {**VALIDATE_ARGUMENTS, "secret_key": "password"})
    assert result["ok"] is True
    assert redis["connections"][0][2].sent == ElastiCacheInspectionAPI.resp_command("AUTH", USER_NAME, PASSWORD)


# ---- Secrets Manager ----

@pytest.mark.unit
def test_secretsmanager_describe_secret(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("secretsmanager", "describe_secret", {
        "ARN": arn("secretsmanager", f"secret:{SECRET}-AbCdEf"), "Name": SECRET, "LastChangedDate": NOW,
        "LastAccessedDate": datetime.datetime(2026, 12, 16, tzinfo=datetime.timezone.utc),
        "VersionIdsToStages": {VERSION_ID: ["AWSCURRENT"]}, "RotationEnabled": False},
            expected_params={"SecretId": SECRET})
    result = call(mcp_server, "secretsmanager_describe_secret", {"secret_name": SECRET})
    assert result["last_changed_date"] == "2026-12-16T10:00:00Z"
    assert result["last_accessed_date"] == "2026-12-16T00:00:00Z"
    assert result["version_ids_to_stages"] == {VERSION_ID: ["AWSCURRENT"]}


# ---- ECS write ----

SERVICE_ITEM = {"serviceName": SERVICE, "clusterArn": arn("ecs", f"cluster/{CLUSTER}"), "desiredCount": 2,
                "runningCount": 1, "pendingCount": 1, "events": []}


def add_service(aws: StubbedAWS, scalable_targets: list[dict[str, Any]]) -> None:
    aws.add("ecs", "describe_services", {"services": [copy.deepcopy(SERVICE_ITEM)], "failures": []},
            expected_params={"cluster": CLUSTER, "services": [SERVICE]})
    aws.add("application-autoscaling", "describe_scalable_targets", {"ScalableTargets": scalable_targets},
            expected_params={"ServiceNamespace": "ecs", "ResourceIds": [f"service/{CLUSTER}/{SERVICE}"]})
    aws.add("ecs", "update_service", {"service": {**SERVICE_ITEM, "desiredCount": 0}},
            expected_params={"cluster": SERVICE_ITEM["clusterArn"], "service": SERVICE, "desiredCount": 0})


@pytest.mark.unit
def test_ecs_set_desired_count(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    add_service(aws, [])
    result = call(mcp_server, "ecs_set_desired_count", {"cluster_name": CLUSTER, "service_name": SERVICE,
                                                        "desired_count": 0})
    assert result == {"cluster_name": CLUSTER, "service_name": SERVICE, "previous_desired_count": 2,
                      "desired_count": 0, "running_count": 1, "pending_count": 1, "scalable_target": None,
                      "warning": None}


@pytest.mark.unit
def test_ecs_set_desired_count_autoscaling_warning(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    add_service(aws, [{"ServiceNamespace": "ecs", "ResourceId": f"service/{CLUSTER}/{SERVICE}",
                       "ScalableDimension": "ecs:service:DesiredCount", "MinCapacity": 1, "MaxCapacity": 4,
                       "RoleARN": arn("iam", "role/role-horey"), "CreationTime": NOW}])
    result = call(mcp_server, "ecs_set_desired_count", {"cluster_name": CLUSTER, "service_name": SERVICE,
                                                        "desired_count": 0})
    assert result["scalable_target"]["min_capacity"] == 1 and "1-4" in result["warning"]


@pytest.mark.unit
def test_ecs_set_desired_count_invalid(mcp_server: MCPServer) -> None:
    assert "desired_count must be an integer" in call_error(
        mcp_server, "ecs_set_desired_count", {"cluster_name": CLUSTER, "service_name": SERVICE, "desired_count": -1})


@pytest.mark.unit
def test_ecs_set_desired_count_is_destructive(mcp_server: MCPServer) -> None:
    tool = next(tool for tool in asyncio.run(mcp_server.list_tools())
                if tool.name == "infrastructure_api_ecs_set_desired_count")
    assert tool.annotations.read_only_hint is False and tool.annotations.destructive_hint is True
