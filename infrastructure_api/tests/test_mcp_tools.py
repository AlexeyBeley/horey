"""
Testing horey.infrastructure_api MCP secrets, CloudWatch Logs and EC2 tools, AWS mocked.
"""

import asyncio
import datetime
import json
import stat
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from horey.aws_api.aws_api import AWSAPI
from horey.aws_api.aws_clients.cloud_watch_logs_client import CloudWatchLogsClient
from horey.aws_api.aws_clients.ec2_client import EC2Client
from horey.aws_api.aws_clients.ssm_client import SSMClient
from horey.aws_api.aws_services_entities.ec2_instance import EC2Instance
from horey.aws_api.aws_services_entities.ec2_security_group import EC2SecurityGroup
from horey.aws_api.aws_services_entities.managed_prefix_list import ManagedPrefixList
from horey.aws_api.aws_services_entities.vpc_flow_log import VPCFlowLog
from horey.aws_api.base_entities.region import Region
from horey.deployer.remote_deployer import RemoteDeployer
from horey.github_api.github_api import GithubAPI
from horey.infrastructure_api.cicd_api import S3StorageService
from horey.infrastructure_api.cicd_api_configuration_policy import CICDAPIConfigurationPolicy
from horey.infrastructure_api.environment_api import EnvironmentAPI
from horey.infrastructure_api.mcp_tools import MCP_TOOLS_CLASSES, register_mcp_tools
from horey.infrastructure_api.mcp_tools.cloudwatch_api_mcp_tools import parse_time
from horey.infrastructure_api.mcp_tools.secrets_api_mcp_tools import write_private_file
from horey.jenkins_api.jenkins_api import JenkinsAPI
from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.provision_constructor.provision_constructor import ProvisionConstructor

# pylint: disable= missing-function-docstring, too-many-lines

SECRETS = {"secret-horey": "value-horey\n", "app-horey/db": '{"password": "password-horey"}'}


@pytest.fixture(name="secret_requests")
def fixture_secret_requests(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    requests: list[tuple[str, str]] = []

    def get_secret_value(_self: AWSAPI, secret_name: str, region: Any = None, ignore_missing: bool = False) -> str:
        assert not ignore_missing
        requests.append((secret_name, region.region_mark))
        if secret_name not in SECRETS:
            raise RuntimeError(f"ResourceNotFoundException: {secret_name}")
        return SECRETS[secret_name]

    monkeypatch.setattr(AWSAPI, "get_secret_value", get_secret_value)
    return requests


@pytest.fixture(name="mcp_server")
def fixture_mcp_server(tmp_path: Path, secret_requests: list[tuple[str, str]]) -> MCPServer:
    assert secret_requests == []
    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    for name, configuration in {"dev_horey": {"region": "us-west-2"},
                                "production_horey": {"region": "eu-west-1", "secrets_manager_region": "us-east-1"}
                                }.items():
        configuration["data_directory_path"] = str(tmp_path / "data" / name)
        (configurations_dir_path / f"infrastructure_api_configuration_{name}.json").write_text(json.dumps(configuration))

    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "infrastructure_api", configurations_dir_path))
    return mcp_server


def call(mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = asyncio.run(mcp_server.call_tool(f"infrastructure_api_{tool_name}", arguments))
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    assert result.structured_content is not None
    return result.structured_content


DEV = "infrastructure_api_configuration_dev_horey.json"
PRODUCTION = "infrastructure_api_configuration_production_horey.json"


@pytest.mark.unit
def test_get_secret_per_configuration_region(mcp_server: MCPServer, secret_requests: list[tuple[str, str]]) -> None:
    assert call(mcp_server, "get_secret", {"secret_name": "secret-horey", "configuration_name": DEV}) == {
        "secret_name": "secret-horey", "region": "us-west-2", "value": "value-horey\n"}
    assert call(mcp_server, "get_secret", {"secret_name": "secret-horey", "configuration_name": PRODUCTION}
                )["region"] == "us-east-1"
    assert call(mcp_server, "get_secret", {"secret_name": "secret-horey", "configuration_name": DEV,
                                           "region": "eu-central-1"})["region"] == "eu-central-1"
    assert secret_requests == [("secret-horey", "us-west-2"), ("secret-horey", "us-east-1"),
                               ("secret-horey", "eu-central-1")]


@pytest.mark.unit
def test_get_secret_missing(mcp_server: MCPServer) -> None:
    with pytest.raises(ToolError, match="ResourceNotFoundException"):
        asyncio.run(mcp_server.call_tool("infrastructure_api_get_secret",
                                         {"secret_name": "missing-horey", "configuration_name": DEV}))


@pytest.mark.unit
def test_download_secret_file(mcp_server: MCPServer, tmp_path: Path) -> None:
    file_path = tmp_path / "secrets" / "nested" / "db.json"
    ret = call(mcp_server, "download_secret_file", {"secret_name": "app-horey/db", "file_path": str(file_path),
                                                    "configuration_name": DEV})
    assert "value" not in ret
    assert ret == {"secret_name": "app-horey/db", "region": "us-west-2", "file_path": str(file_path),
                   "size_bytes": len(SECRETS["app-horey/db"])}
    assert file_path.read_text() == SECRETS["app-horey/db"]
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o600
    assert list(file_path.parent.iterdir()) == [file_path]


@pytest.mark.unit
def test_download_secret_file_does_not_overwrite(mcp_server: MCPServer, tmp_path: Path,
                                                 secret_requests: list[tuple[str, str]]) -> None:
    file_path = tmp_path / "existing_horey"
    file_path.write_text("existing")
    arguments: dict[str, Any] = {"secret_name": "secret-horey", "file_path": str(file_path), "configuration_name": DEV}
    with pytest.raises(ToolError, match="exists, pass overwrite=True"):
        asyncio.run(mcp_server.call_tool("infrastructure_api_download_secret_file", arguments))
    assert file_path.read_text() == "existing"
    assert not secret_requests

    call(mcp_server, "download_secret_file", {**arguments, "overwrite": True})
    assert file_path.read_text() == "value-horey\n"
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o600


@pytest.mark.unit
def test_download_secret_file_relative_path(mcp_server: MCPServer, secret_requests: list[tuple[str, str]]) -> None:
    with pytest.raises(ToolError, match="Absolute file path expected"):
        asyncio.run(mcp_server.call_tool("infrastructure_api_download_secret_file", {
            "secret_name": "secret-horey", "file_path": "relative_horey", "configuration_name": DEV}))
    assert not secret_requests


@pytest.mark.unit
def test_secret_tools_annotations(mcp_server: MCPServer) -> None:
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    assert tools["infrastructure_api_get_secret"].annotations.read_only_hint is True
    download_annotations = tools["infrastructure_api_download_secret_file"].annotations
    assert download_annotations.read_only_hint is False
    assert download_annotations.destructive_hint is True


@pytest.mark.unit
def test_write_private_file_cleans_up_on_failure(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        write_private_file(tmp_path / "file_horey", None)  # type: ignore[arg-type]
    assert not list(tmp_path.iterdir())
    with pytest.raises(IsADirectoryError):
        write_private_file(tmp_path, "value-horey", overwrite=True)


class FakeLogsClient:
    """
    boto3 logs client replacement: two pages for every paginated call.
    """

    def __init__(self, region_mark: str) -> None:
        self.region_mark = region_mark
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.query_polls = 0

    def _page(self, name: str, request: dict[str, Any], key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        self.calls.append((name, dict(request)))
        if "nextToken" not in request:
            return {key: items[:1], "nextToken": "token-horey"}
        return {key: items[1:]}

    def describe_log_groups(self, **request: Any) -> dict[str, Any]:
        return self._page("describe_log_groups", request, "logGroups", [
            {"logGroupName": "/ecs/horey-1", "storedBytes": 10, "retentionInDays": 7, "creationTime": 0},
            {"logGroupName": "/ecs/horey-2", "storedBytes": 20}])

    def describe_log_streams(self, **request: Any) -> dict[str, Any]:
        return self._page("describe_log_streams", request, "logStreams", [
            {"logStreamName": "stream-horey-1", "lastEventTimestamp": 1767225600000},
            {"logStreamName": "stream-horey-2"}])

    def filter_log_events(self, **request: Any) -> dict[str, Any]:
        if request["logGroupName"] == "missing-horey":
            raise RuntimeError("ResourceNotFoundException: The specified log group does not exist.")
        return self._page("filter_log_events", request, "events", [
            {"timestamp": 1767225600000, "message": "ERROR horey one\n", "logStreamName": "stream-horey-1"},
            {"timestamp": 1767225601000, "message": "ERROR " + "x" * 50, "logStreamName": "stream-horey-2"}])

    def get_log_events(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("get_log_events", request))
        return {"events": [{"timestamp": 1767225600000, "message": "line horey"}]}

    def start_query(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("start_query", request))
        return {"queryId": "query-horey"}

    def get_query_results(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("get_query_results", request))
        self.query_polls += 1
        status = "Running" if self.query_polls == 1 else "Complete"
        return {"status": status, "statistics": {"recordsScanned": 2.0},
                "results": [[{"field": "@timestamp", "value": "2026-01-01 00:00:00.000"},
                             {"field": "@message", "value": "ERROR horey"},
                             {"field": "@ptr", "value": "ptr-horey"}]]}


@pytest.fixture(name="logs_client")
def fixture_logs_client(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeLogsClient]:
    clients: dict[str, FakeLogsClient] = {}

    def get_session_client(_self: Any, region: Any = None) -> FakeLogsClient:
        return clients.setdefault(region.region_mark, FakeLogsClient(region.region_mark))

    monkeypatch.setattr(CloudWatchLogsClient, "get_session_client", get_session_client)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    return clients


@pytest.mark.unit
def test_parse_time() -> None:
    now = datetime.datetime(2026, 1, 31, 12, 0, tzinfo=datetime.timezone.utc)
    assert parse_time("", now) == now
    assert parse_time("now", now) == now
    assert parse_time("15m", now) == now - datetime.timedelta(minutes=15)
    assert parse_time("2h", now) == now - datetime.timedelta(hours=2)
    assert parse_time("1w", now) == now - datetime.timedelta(days=7)
    assert parse_time("2026-01-30T10:00:00Z", now) == datetime.datetime(2026, 1, 30, 10, tzinfo=datetime.timezone.utc)
    assert parse_time("2026-01-30T12:00:00+02:00", now) == datetime.datetime(2026, 1, 30, 10,
                                                                             tzinfo=datetime.timezone.utc)
    assert parse_time("2026-01-30", now) == datetime.datetime(2026, 1, 30, tzinfo=datetime.timezone.utc)
    with pytest.raises(ValueError, match="duration"):
        parse_time("yesterday-horey", now)


@pytest.mark.unit
def test_list_log_groups_paginates_and_uses_region(mcp_server: MCPServer,
                                                   logs_client: dict[str, FakeLogsClient]) -> None:
    groups = call(mcp_server, "list_log_groups", {"name_prefix": "/ecs/", "configuration_name": PRODUCTION})["result"]
    assert [group["name"] for group in groups] == ["/ecs/horey-1", "/ecs/horey-2"]
    assert groups[0]["creation_time"] == "1970-01-01T00:00:00+00:00"
    # The environment region, not the secrets region.
    assert list(logs_client) == ["eu-west-1"]
    assert logs_client["eu-west-1"].calls[0] == ("describe_log_groups", {"limit": 50, "logGroupNamePrefix": "/ecs/"})

    assert len(call(mcp_server, "list_log_groups", {"limit": 1, "configuration_name": DEV,
                                                    "region": "us-east-2"})["result"]) == 1
    assert len(logs_client["us-east-2"].calls) == 1


@pytest.mark.unit
def test_list_log_streams_order(mcp_server: MCPServer, logs_client: dict[str, FakeLogsClient]) -> None:
    streams = call(mcp_server, "list_log_streams", {"log_group_name": "/ecs/horey-1",
                                                    "configuration_name": DEV})["result"]
    assert streams[0] == {"name": "stream-horey-1", "first_event_time": None,
                          "last_event_time": "2026-01-01T00:00:00+00:00", "last_ingestion_time": None}
    _, request = logs_client["us-west-2"].calls[0]
    assert request["orderBy"] == "LastEventTime" and request["descending"] is True

    call(mcp_server, "list_log_streams", {"log_group_name": "/ecs/horey-1", "name_prefix": "stream-",
                                          "configuration_name": DEV})
    _, request = logs_client["us-west-2"].calls[-2]
    assert request["orderBy"] == "LogStreamName" and "descending" not in request


@pytest.mark.unit
def test_filter_log_events(mcp_server: MCPServer, logs_client: dict[str, FakeLogsClient]) -> None:
    ret = call(mcp_server, "filter_log_events", {
        "log_group_name": "/ecs/horey-1", "filter_pattern": "ERROR", "start_time": "2026-01-01T00:00:00Z",
        "end_time": "2026-01-01T01:00:00Z", "max_message_chars": 20, "configuration_name": DEV})
    assert ret["complete"] is True
    assert ret["start_time"] == "2026-01-01T00:00:00+00:00"
    assert ret["events"][0] == {"timestamp": "2026-01-01T00:00:00+00:00", "message": "ERROR horey one",
                                "log_stream_name": "stream-horey-1"}
    assert ret["events"][1]["truncated"] is True
    assert len(ret["events"][1]["message"]) == 20
    _, request = logs_client["us-west-2"].calls[0]
    assert request == {"logGroupName": "/ecs/horey-1", "startTime": 1767225600000, "endTime": 1767229200000,
                       "limit": 100, "filterPattern": "ERROR"}

    limited = call(mcp_server, "filter_log_events", {"log_group_name": "/ecs/horey-1", "limit": 1,
                                                     "configuration_name": DEV})
    assert len(limited["events"]) == 1
    assert limited["complete"] is False


@pytest.mark.unit
def test_filter_log_events_errors(mcp_server: MCPServer, logs_client: dict[str, FakeLogsClient]) -> None:
    assert not logs_client
    for arguments, message in [
        ({"log_group_name": "missing-horey"}, "ResourceNotFoundException"),
        ({"log_group_name": "/ecs/horey-1", "start_time": "1h", "end_time": "2h"}, "must be before"),
        ({"log_group_name": "/ecs/horey-1", "log_stream_names": ["a"], "log_stream_name_prefix": "b"}, "not both"),
        ({"log_group_name": "/ecs/horey-1", "limit": 0}, "limit must be between"),
    ]:
        with pytest.raises(ToolError, match=message):
            asyncio.run(mcp_server.call_tool("infrastructure_api_filter_log_events",
                                             {**arguments, "configuration_name": DEV}))


@pytest.mark.unit
def test_get_log_stream_events_tail(mcp_server: MCPServer, logs_client: dict[str, FakeLogsClient]) -> None:
    events = call(mcp_server, "get_log_stream_events", {"log_group_name": "/ecs/horey-1",
                                                        "log_stream_name": "stream-horey-1", "limit": 5,
                                                        "configuration_name": DEV})["result"]
    assert events == [{"timestamp": "2026-01-01T00:00:00+00:00", "message": "line horey"}]
    assert logs_client["us-west-2"].calls[0] == ("get_log_events", {
        "logGroupName": "/ecs/horey-1", "logStreamName": "stream-horey-1", "limit": 5, "startFromHead": False})


@pytest.mark.unit
def test_run_insights_query(mcp_server: MCPServer, logs_client: dict[str, FakeLogsClient]) -> None:
    ret = call(mcp_server, "run_insights_query", {
        "log_group_names": ["/ecs/horey-1"], "query": "fields @timestamp, @message",
        "start_time": "2026-01-01T00:00:00Z", "end_time": "2026-01-01T01:00:00Z", "configuration_name": DEV})
    assert ret == {"query_id": "query-horey", "status": "Complete", "statistics": {"recordsScanned": 2.0},
                   "results": [{"@timestamp": "2026-01-01 00:00:00.000", "@message": "ERROR horey"}]}
    _, start_request = logs_client["us-west-2"].calls[0]
    assert start_request == {"logGroupNames": ["/ecs/horey-1"], "queryString": "fields @timestamp, @message",
                             "startTime": 1767225600, "endTime": 1767229200, "limit": 100}
    assert logs_client["us-west-2"].query_polls == 2


@pytest.mark.unit
@pytest.mark.usefixtures("logs_client")
def test_run_insights_query_no_wait(mcp_server: MCPServer) -> None:
    ret = call(mcp_server, "run_insights_query", {"log_group_names": ["/ecs/horey-1"], "query": "stats count(*)",
                                                  "wait_seconds": 0, "configuration_name": DEV})
    assert ret["status"] == "Running"
    ret = call(mcp_server, "get_insights_query_results", {"query_id": ret["query_id"], "configuration_name": DEV})
    assert ret["status"] == "Complete"
    with pytest.raises(ToolError, match="wait_seconds"):
        asyncio.run(mcp_server.call_tool("infrastructure_api_run_insights_query", {
            "log_group_names": ["/ecs/horey-1"], "query": "stats count(*)", "wait_seconds": 61,
            "configuration_name": DEV}))


def make_instance(name: str, state: str = "running") -> EC2Instance:
    instance = EC2Instance({"InstanceId": f"i-{name}", "State": {"Name": state}, "InstanceType": "t3a.small",
                            "PrivateIpAddress": "10.0.0.10", "SubnetId": "subnet-horey",
                            "Placement": {"AvailabilityZone": "us-west-2a"},
                            "SecurityGroups": [{"GroupId": "sg-horey", "GroupName": "sg_horey"}],
                            "Tags": [{"Key": "Name", "Value": name}]})
    instance.region = Region.get_region("us-west-2")
    return instance


def make_security_group(name: str) -> EC2SecurityGroup:
    security_group = EC2SecurityGroup({"GroupId": f"sg-{name}", "GroupName": name, "Description": "horey",
                                       "VpcId": "vpc-horey", "IpPermissions": [
                                           {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                                            "UserIdGroupPairs": [{"GroupId": "sg-bastion-horey"}]}],
                                       "IpPermissionsEgress": [{"IpProtocol": "-1",
                                                                "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]})
    security_group.region = Region.get_region("us-west-2")
    return security_group


class FakeEC2:
    """
    Records the aws_api calls EC2API makes.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.instances = [make_instance("instance-horey"), make_instance("runner-horey", "stopped")]


@pytest.fixture(name="fake_ec2")
def fixture_fake_ec2(monkeypatch: pytest.MonkeyPatch) -> FakeEC2:
    fake = FakeEC2()

    def get_region_instances(_self: Any, region: Any, filters: Any = None, update_info: bool = False) -> list[Any]:
        del region, update_info
        fake.calls.append(("get_region_instances", filters))
        name_filters = [item["Values"] for item in filters["Filters"] if item["Name"] == "tag:Name"]
        return [instance for instance in fake.instances
                if not name_filters or instance.get_tagname() in name_filters[0]
                or name_filters[0] == ["*-horey"]]

    def provision_ec2_instance(_self: Any, ec2_instance: Any, wait_until_active: bool = False) -> None:
        fake.calls.append(("provision_ec2_instance", {"wait_until_active": wait_until_active,
                                                      "tags": ec2_instance.tags,
                                                      "network_interfaces": ec2_instance.network_interfaces}))
        ec2_instance.id = "i-new-horey"
        ec2_instance.state = {"Name": "pending"}

    def provision_security_group(_self: Any, security_group: Any, provision_rules: bool = True) -> None:
        fake.calls.append(("provision_security_group", {"tags": security_group.tags,
                                                        "provision_rules": provision_rules}))

    monkeypatch.setattr(EnvironmentAPI, "vpc", property(lambda _self: SimpleNamespace(id="vpc-horey")))
    monkeypatch.setattr(EnvironmentAPI, "private_subnets", property(lambda _self: [
        SimpleNamespace(id="subnet-a-horey", availability_zone="us-west-2a", cidr_block="10.0.0.0/24"),
        SimpleNamespace(id="subnet-b-horey", availability_zone="us-west-2b", cidr_block="10.0.1.0/24")]))
    monkeypatch.setattr(EC2Client, "get_region_instances", get_region_instances)
    monkeypatch.setattr(EC2Client, "get_region_security_groups",
                        lambda _self, region, filters=None: [make_security_group(filters["Filters"][1]["Values"][0])])
    monkeypatch.setattr(EC2Client, "describe_instance_type_offerings_raw",
                        lambda _self, region, instance_type: [{"Location": "us-west-2b"}])
    monkeypatch.setattr(EC2Client, "start_instances",
                        lambda _self, instances: fake.calls.append(("start_instances", instances)))
    monkeypatch.setattr(EC2Client, "stop_instance", lambda _self, instance, asynchronous=False: fake.calls.append(
        ("stop_instance", asynchronous)))
    monkeypatch.setattr(EC2Client, "dispose_instance",
                        lambda _self, instance: fake.calls.append(("dispose_instance", instance.id)))
    monkeypatch.setattr(SSMClient, "get_region_parameter",
                        lambda _self, region, name: SimpleNamespace(value="ami-horey"))
    monkeypatch.setattr(EC2Client, "get_region_amis", lambda _self, region, custom_filters=None: [
        SimpleNamespace(id="ami-horey", name="ubuntu-horey", creation_date=None)])
    monkeypatch.setattr(AWSAPI, "provision_ec2_instance", provision_ec2_instance)
    monkeypatch.setattr(AWSAPI, "provision_security_group", provision_security_group)
    return fake


@pytest.fixture(name="tagged_mcp_server")
def fixture_tagged_mcp_server(tmp_path: Path) -> MCPServer:
    """
    Single configuration with environment tags.
    """

    (tmp_path / "infrastructure_api_configuration_dev_horey.json").write_text(json.dumps(
        {"region": "us-west-2", "data_directory_path": str(tmp_path / "data"),
         "tags": [{"Key": "env", "Value": "dev-horey"}]}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "infrastructure_api", tmp_path))
    return mcp_server


@pytest.mark.unit
def test_ec2_tools_annotations(tagged_mcp_server: MCPServer) -> None:
    tools = {tool.name.removeprefix("infrastructure_api_"): tool.annotations
             for tool in asyncio.run(tagged_mcp_server.list_tools()) if "ec2_" in tool.name}
    read_only = {name for name, annotations in tools.items() if annotations.read_only_hint}
    destructive = {name for name, annotations in tools.items() if annotations.destructive_hint}
    assert read_only == {"ec2_list_instances", "ec2_get_instance", "ec2_get_security_group",
                         "ec2_get_ubuntu_24_04_image", "ec2_get_private_subnets_offering_instance_type",
                         "ec2_list_flow_logs", "ec2_get_flow_log", "ec2_list_prefix_lists", "ec2_get_prefix_list"}
    assert destructive == {"ec2_stop_instance", "ec2_dispose_instance", "ec2_dispose_flow_log",
                           "ec2_provision_prefix_list", "ec2_dispose_prefix_list"}
    assert len(tools) == 22


@pytest.mark.unit
def test_ec2_list_and_get_instances(tagged_mcp_server: MCPServer, fake_ec2: FakeEC2) -> None:
    instances = call(tagged_mcp_server, "ec2_list_instances", {})["result"]
    assert [instance["name"] for instance in instances] == ["instance-horey", "runner-horey"]
    assert instances[0] == {"id": "i-instance-horey", "name": "instance-horey", "state": "running",
                            "instance_type": "t3a.small", "private_ip_address": "10.0.0.10",
                            "public_ip_address": None, "private_dns_name": None, "subnet_id": "subnet-horey",
                            "availability_zone": "us-west-2a", "image_id": None, "key_name": None,
                            "security_groups": [{"id": "sg-horey", "name": "sg_horey"}], "launch_time": None}
    assert fake_ec2.calls[0] == ("get_region_instances", {"Filters": [{"Name": "vpc-id", "Values": ["vpc-horey"]}]})

    stopped = call(tagged_mcp_server, "ec2_list_instances", {"states": ["stopped"]})["result"]
    assert [instance["name"] for instance in stopped] == ["runner-horey"]
    assert call(tagged_mcp_server, "ec2_get_instance", {"name": "instance-horey"})["id"] == "i-instance-horey"

    fake_ec2.instances.append(make_instance("instance-horey", "terminated"))
    with pytest.raises(ToolError, match="Expected to find single instance, found: 2"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_get_instance", {"name": "instance-horey"}))


@pytest.mark.unit
def test_ec2_get_security_group(tagged_mcp_server: MCPServer, fake_ec2: FakeEC2) -> None:
    assert fake_ec2
    group = call(tagged_mcp_server, "ec2_get_security_group", {"name": "sg_horey"})
    assert group["id"] == "sg-sg_horey"
    assert group["ingress"] == [{"protocol": "tcp", "from_port": 22, "to_port": 22, "cidrs": [], "prefix_lists": [],
                                 "security_groups": [{"id": "sg-bastion-horey", "description": None}]}]
    assert group["egress"][0]["protocol"] == "all"
    assert group["egress"][0]["cidrs"] == [{"cidr": "0.0.0.0/0", "description": None}]
    with pytest.raises(ToolError, match="Pass name or group_id"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_get_security_group", {}))


@pytest.mark.unit
def test_ec2_start_stop_dispose(tagged_mcp_server: MCPServer, fake_ec2: FakeEC2) -> None:
    call(tagged_mcp_server, "ec2_start_instance", {"name": "instance-horey"})
    assert "start_instances" not in [name for name, _ in fake_ec2.calls]  # running - no change
    call(tagged_mcp_server, "ec2_start_instance", {"name": "runner-horey"})
    assert [name for name, _ in fake_ec2.calls].count("start_instances") == 1

    assert call(tagged_mcp_server, "ec2_stop_instance", {"name": "instance-horey"})["name"] == "instance-horey"
    call(tagged_mcp_server, "ec2_stop_instance", {"name": "instance-horey", "wait": True})
    assert [value for name, value in fake_ec2.calls if name == "stop_instance"] == [True, False]

    call(tagged_mcp_server, "ec2_dispose_instance", {"name": "instance-horey"})
    call(tagged_mcp_server, "ec2_dispose_instance", {"name": "missing-horey"})
    assert [value for name, value in fake_ec2.calls if name == "dispose_instance"] == ["i-instance-horey"]
    with pytest.raises(ToolError, match="found: 0"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_dispose_instance",
                                                {"name": "missing-horey", "missing_ok": False}))


@pytest.mark.unit
def test_ec2_provision_does_not_accumulate_tags(tagged_mcp_server: MCPServer, fake_ec2: FakeEC2) -> None:
    for name in ["sg_one_horey", "sg_two_horey"]:
        call(tagged_mcp_server, "ec2_provision_security_group", {"name": name})
    provisioned = [value for name, value in fake_ec2.calls if name == "provision_security_group"]
    assert [value["tags"] for value in provisioned] == [
        [{"Key": "env", "Value": "dev-horey"}, {"Key": "Name", "Value": "sg_one_horey"}],
        [{"Key": "env", "Value": "dev-horey"}, {"Key": "Name", "Value": "sg_two_horey"}]]
    assert all(value["provision_rules"] is False for value in provisioned)


@pytest.mark.unit
def test_ec2_provision_ubuntu_instance(tagged_mcp_server: MCPServer, fake_ec2: FakeEC2) -> None:
    for wait in [False, True]:
        instance = call(tagged_mcp_server, "ec2_provision_ubuntu_24_04_instance", {
            "name": "runner-new-horey", "security_group_names": ["sg_horey"], "key_name": "key-horey",
            "instance_type": "t3a.small", "wait": wait})
        assert instance["id"] == "i-new-horey"
        assert instance["state"] == "pending"

    provisioned = [value for name, value in fake_ec2.calls if name == "provision_ec2_instance"]
    assert [value["wait_until_active"] for value in provisioned] == [False, True]
    assert provisioned[1]["tags"] == [{"Key": "env", "Value": "dev-horey"}, {"Key": "Name", "Value": "runner-new-horey"}]
    interface = provisioned[0]["network_interfaces"][0]
    assert interface["Groups"] == ["sg-sg_horey"]
    assert interface["SubnetId"] == "subnet-b-horey"  # the subnet whose zone offers the type
    assert interface["AssociatePublicIpAddress"] is False


@pytest.mark.unit
def test_ec2_read_helpers(tagged_mcp_server: MCPServer, fake_ec2: FakeEC2) -> None:
    assert fake_ec2
    assert call(tagged_mcp_server, "ec2_get_ubuntu_24_04_image", {})["id"] == "ami-horey"
    assert call(tagged_mcp_server, "ec2_get_private_subnets_offering_instance_type",
                {"instance_type": "t3a.small"})["result"] == [
        {"id": "subnet-b-horey", "availability_zone": "us-west-2b", "cidr_block": "10.0.1.0/24"}]


def make_flow_log(flow_log_id: str, resource_id: str = "vpc-horey",
                  log_destination_type: str = "cloud-watch-logs") -> VPCFlowLog:
    flow_log = VPCFlowLog({"FlowLogId": flow_log_id, "ResourceId": resource_id, "TrafficType": "ALL",
                           "LogDestinationType": log_destination_type, "LogGroupName": "log-group-horey",
                           "FlowLogStatus": "ACTIVE", "DeliverLogsStatus": "SUCCESS",
                           "MaxAggregationInterval": 600, "Tags": [{"Key": "Name", "Value": f"name-{flow_log_id}"}]})
    flow_log.region = Region.get_region("us-west-2")
    return flow_log


class FakeFlowLogs:
    """
    Flow logs, subnets and interfaces of the fake EC2, and the flow log calls EC2API makes.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.flow_logs = [make_flow_log("fl-vpc-horey"), make_flow_log("fl-subnet-horey", "subnet-a-horey", "s3"),
                          make_flow_log("fl-other-vpc-horey", "vpc-other-horey")]
        self.vpc_subnet_ids = ["subnet-a-horey", "subnet-b-horey"]
        self.vpc_interface_ids = ["eni-horey"]


def filter_values(filters_req: dict[str, Any], name: str) -> list[str] | None:
    for item in filters_req.get("Filters", []):
        if item["Name"] == name:
            return item["Values"]
    return None


@pytest.fixture(name="fake_flow_logs")
def fixture_fake_flow_logs(monkeypatch: pytest.MonkeyPatch, fake_ec2: FakeEC2) -> FakeFlowLogs:
    assert fake_ec2
    fake = FakeFlowLogs()

    def get_all_subnets(_self: Any, region: Any = None, filters_req: Any = None, update_info: bool = False) -> list:
        del region, update_info
        assert filter_values(filters_req, "vpc-id") == ["vpc-horey"]
        subnet_ids = filter_values(filters_req, "subnet-id") or fake.vpc_subnet_ids
        return [SimpleNamespace(id=subnet_id) for subnet_id in subnet_ids if subnet_id in fake.vpc_subnet_ids]

    def yield_network_interfaces(_self: Any, region: Any = None, update_info: bool = False,
                                 filters_req: Any = None) -> Any:
        del region, update_info
        assert filter_values(filters_req, "vpc-id") == ["vpc-horey"]
        for interface_id in filter_values(filters_req, "network-interface-id") or []:
            if interface_id in fake.vpc_interface_ids:
                yield SimpleNamespace(id=interface_id)

    def get_region_flow_logs(_self: Any, region: Any, update_info: bool = False, filters_req: Any = None) -> list:
        del region
        assert update_info
        fake.calls.append(("get_region_flow_logs", filters_req))
        if "FlowLogIds" in filters_req:
            return [flow_log for flow_log in fake.flow_logs if flow_log.id in filters_req["FlowLogIds"]]
        resource_ids = filter_values(filters_req, "resource-id")
        return [flow_log for flow_log in fake.flow_logs if flow_log.resource_id in resource_ids]

    def provision_flow_log(_self: Any, flow_log: VPCFlowLog) -> None:
        fake.calls.append(("provision_flow_log", flow_log.generate_create_request()))
        flow_log.id = "fl-new-horey"

    monkeypatch.setattr(EC2Client, "get_all_subnets", get_all_subnets)
    monkeypatch.setattr(EC2Client, "yield_network_interfaces", yield_network_interfaces)
    monkeypatch.setattr(EC2Client, "get_region_flow_logs", get_region_flow_logs)
    monkeypatch.setattr(EC2Client, "provision_flow_log", provision_flow_log)
    monkeypatch.setattr(EC2Client, "dispose_flow_logs", lambda _self, flow_logs: fake.calls.append(
        ("dispose_flow_logs", [flow_log.id for flow_log in flow_logs])))
    monkeypatch.setattr(EC2Client, "get_flow_logs_integration_template", lambda _self, flow_log, *args, **kwargs:
                        fake.calls.append(("get_flow_logs_integration_template", (flow_log.id, args, kwargs)))
                        or "https://horey.com/template-horey")
    return fake


@pytest.mark.unit
def test_ec2_list_and_get_flow_logs(tagged_mcp_server: MCPServer, fake_flow_logs: FakeFlowLogs) -> None:
    flow_logs = call(tagged_mcp_server, "ec2_list_flow_logs", {})["result"]
    assert [flow_log["id"] for flow_log in flow_logs] == ["fl-vpc-horey", "fl-subnet-horey"]
    assert fake_flow_logs.calls[0] == ("get_region_flow_logs", {"Filters": [
        {"Name": "resource-id", "Values": ["vpc-horey", "subnet-a-horey", "subnet-b-horey"]}]})
    assert flow_logs[0] == {"id": "fl-vpc-horey", "name": "name-fl-vpc-horey", "resource_id": "vpc-horey",
                            "traffic_type": "ALL", "log_destination_type": "cloud-watch-logs",
                            "log_destination": None, "log_group_name": "log-group-horey",
                            "deliver_logs_permission_arn": None, "flow_log_status": "ACTIVE",
                            "deliver_logs_status": "SUCCESS", "deliver_logs_error_message": None,
                            "log_format": None, "max_aggregation_interval": 600, "creation_time": None}

    subnet_flow_logs = call(tagged_mcp_server, "ec2_list_flow_logs", {"resource_ids": ["subnet-a-horey"]})["result"]
    assert [flow_log["id"] for flow_log in subnet_flow_logs] == ["fl-subnet-horey"]
    with pytest.raises(ToolError, match="is not the environment VPC"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_list_flow_logs",
                                                {"resource_ids": ["vpc-other-horey"]}))

    assert call(tagged_mcp_server, "ec2_get_flow_log", {"flow_log_id": "fl-vpc-horey"})["resource_id"] == "vpc-horey"
    with pytest.raises(ToolError, match="is not the environment VPC"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_get_flow_log",
                                                {"flow_log_id": "fl-other-vpc-horey"}))
    with pytest.raises(ToolError, match="found: 0"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_get_flow_log",
                                                {"flow_log_id": "fl-missing-horey"}))


@pytest.mark.unit
def test_ec2_provision_flow_log(tagged_mcp_server: MCPServer, fake_flow_logs: FakeFlowLogs) -> None:
    flow_log = call(tagged_mcp_server, "ec2_provision_flow_log", {
        "log_destination": "log-group-horey",
        "deliver_logs_permission_arn": "arn:aws:iam::123456789012:role/role-horey"})
    assert flow_log["id"] == "fl-new-horey"
    assert fake_flow_logs.calls[-1] == ("provision_flow_log", {
        "ResourceIds": ["vpc-horey"], "ResourceType": "VPC", "TrafficType": "ALL",
        "LogDestinationType": "cloud-watch-logs",
        "DeliverLogsPermissionArn": "arn:aws:iam::123456789012:role/role-horey", "MaxAggregationInterval": 600,
        "LogGroupName": "log-group-horey",
        "TagSpecifications": [{"ResourceType": "vpc-flow-log", "Tags": [
            {"Key": "env", "Value": "dev-horey"}, {"Key": "Name", "Value": "flow-log-vpc-horey-all"}]}]})

    call(tagged_mcp_server, "ec2_provision_flow_log", {
        "log_destination": "arn:aws:s3:::bucket-horey/flow-logs/", "log_destination_type": "s3",
        "resource_id": "eni-horey", "traffic_type": "reject", "max_aggregation_interval": 60, "name": "eni-horey-log",
        "log_format": "${srcaddr} ${dstaddr} ${action}"})
    request = fake_flow_logs.calls[-1][1]
    assert request["ResourceType"] == "NetworkInterface"
    assert request["TrafficType"] == "REJECT"
    assert request["LogDestination"] == "arn:aws:s3:::bucket-horey/flow-logs/"
    assert request["LogFormat"] == "${srcaddr} ${dstaddr} ${action}"
    assert request["TagSpecifications"][0]["Tags"][-1] == {"Key": "Name", "Value": "eni-horey-log"}

    for arguments, error in [
        ({"log_destination": "log-group-horey"}, "deliver_logs_permission_arn"),
        ({"log_destination": "bucket-horey", "log_destination_type": "s3"}, "must be an ARN"),
        ({"log_destination": "arn:aws:s3:::bucket-horey", "log_destination_type": "s3",
          "resource_id": "subnet-other-horey"}, "is not the environment VPC"),
        ({"log_destination": "arn:aws:s3:::bucket-horey", "log_destination_type": "s3",
          "traffic_type": "SOME"}, "traffic_type"),
        ({"log_destination": "arn:aws:s3:::bucket-horey", "log_destination_type": "s3",
          "max_aggregation_interval": 300}, "max_aggregation_interval"),
    ]:
        with pytest.raises(ToolError, match=error):
            asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_provision_flow_log", arguments))
    assert [name for name, _ in fake_flow_logs.calls].count("provision_flow_log") == 2


@pytest.mark.unit
def test_ec2_dispose_flow_log(tagged_mcp_server: MCPServer, fake_flow_logs: FakeFlowLogs) -> None:
    assert call(tagged_mcp_server, "ec2_dispose_flow_log", {"flow_log_id": "fl-vpc-horey"})["result"] == \
        "Flow log fl-vpc-horey deleted"
    assert call(tagged_mcp_server, "ec2_dispose_flow_log", {"flow_log_id": "fl-missing-horey"})["result"] == \
        "Flow log fl-missing-horey did not exist"
    with pytest.raises(ToolError, match="found: 0"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_dispose_flow_log",
                                                {"flow_log_id": "fl-missing-horey", "missing_ok": False}))
    with pytest.raises(ToolError, match="is not the environment VPC"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_dispose_flow_log",
                                                {"flow_log_id": "fl-other-vpc-horey"}))
    assert [value for name, value in fake_flow_logs.calls if name == "dispose_flow_logs"] == [["fl-vpc-horey"]]


@pytest.mark.unit
def test_ec2_get_flow_logs_integration_template(tagged_mcp_server: MCPServer, fake_flow_logs: FakeFlowLogs) -> None:
    result = call(tagged_mcp_server, "ec2_get_flow_logs_integration_template", {
        "flow_log_id": "fl-subnet-horey", "config_delivery_s3_destination_arn": "arn:aws:s3:::bucket-horey/cfn/",
        "integration_result_s3_destination_arn": "arn:aws:s3:::bucket-horey/athena/",
        "partition_load_frequency": "daily", "partition_start_date": "2026-01-01"})
    assert result == {"flow_log_id": "fl-subnet-horey", "template_url": "https://horey.com/template-horey"}
    flow_log_id, args, kwargs = fake_flow_logs.calls[-1][1]
    assert flow_log_id == "fl-subnet-horey"
    assert args == ("arn:aws:s3:::bucket-horey/cfn/", "arn:aws:s3:::bucket-horey/athena/")
    assert kwargs["partition_load_frequency"] == "daily"
    assert kwargs["partition_start_date"] == datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    assert kwargs["partition_end_date"] is None

    with pytest.raises(ToolError, match="Athena integration needs s3"):
        asyncio.run(tagged_mcp_server.call_tool("infrastructure_api_ec2_get_flow_logs_integration_template", {
            "flow_log_id": "fl-vpc-horey", "config_delivery_s3_destination_arn": "arn:aws:s3:::bucket-horey/cfn/",
            "integration_result_s3_destination_arn": "arn:aws:s3:::bucket-horey/athena/"}))


# pylint: disable= too-many-arguments, too-many-positional-arguments
def make_prefix_list(prefix_list_id: str, name: str, entries: list[tuple[str, str]], owner_id: str = "123456789012",
                     state: str = "create-complete", max_entries: int = 10,
                     associations: list[str] | None = None) -> ManagedPrefixList:
    prefix_list = ManagedPrefixList({
        "PrefixListId": prefix_list_id, "PrefixListName": name, "AddressFamily": "IPv4", "State": state,
        "PrefixListArn": f"arn:aws:ec2:us-west-2:{owner_id}:prefix-list/{prefix_list_id}", "MaxEntries": max_entries,
        "Version": 1, "OwnerId": owner_id})
    prefix_list.entries = [ManagedPrefixList.Entry({"Cidr": cidr, "Description": description})
                           for cidr, description in entries]
    prefix_list.associations = [ManagedPrefixList.Association({"ResourceId": resource_id,
                                                               "ResourceOwner": "123456789012"})
                                for resource_id in associations or []]
    return prefix_list


class FakePrefixLists:
    """
    Prefix lists of the fake EC2 region and the prefix list calls EC2API makes.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.prefix_lists = [
            make_prefix_list("pl-office-horey", "office-horey", [("10.0.0.0/16", "office-horey"),
                                                                  ("10.1.0.0/16", "vpn-horey")], max_entries=2),
            make_prefix_list("pl-used-horey", "used-horey", [("10.2.0.0/16", "used-horey")],
                             associations=["sg-horey"]),
            make_prefix_list("pl-s3-horey", "com.amazonaws.us-west-2.s3", [("52.0.0.0/8", "")], owner_id="AWS"),
            make_prefix_list("pl-deleted-horey", "deleted-horey", [], state="delete-complete")]

    def find(self, filters_req: dict[str, Any] | None) -> list[ManagedPrefixList]:
        names = filter_values(filters_req or {}, "prefix-list-name")
        ids = filter_values(filters_req or {}, "prefix-list-id")
        return [prefix_list for prefix_list in self.prefix_lists
                if (not names or prefix_list.name in names) and (not ids or prefix_list.id in ids)]


@pytest.fixture(name="fake_prefix_lists")
def fixture_fake_prefix_lists(monkeypatch: pytest.MonkeyPatch, fake_ec2: FakeEC2) -> FakePrefixLists:
    assert fake_ec2
    fake = FakePrefixLists()
    stored_entries = {prefix_list.id: prefix_list.entries for prefix_list in fake.prefix_lists}
    stored_associations = {prefix_list.id: prefix_list.associations for prefix_list in fake.prefix_lists}

    def get_region_managed_prefix_lists(_self: Any, region: Any, full_information: bool = True,
                                        custom_filters: Any = None) -> list:
        assert region.region_mark == "us-west-2"
        assert not full_information
        fake.calls.append(("get_region_managed_prefix_lists", custom_filters))
        return [ManagedPrefixList(prefix_list.dict_src) for prefix_list in fake.find(custom_filters)]

    def update_managed_prefix_list_full_information(_self: Any, prefix_list: ManagedPrefixList) -> None:
        prefix_list.entries = list(stored_entries[prefix_list.id])
        prefix_list.associations = list(stored_associations[prefix_list.id])

    def provision_managed_prefix_list(_self: Any, prefix_list: ManagedPrefixList, declarative: bool = False) -> None:
        fake.calls.append(("provision_managed_prefix_list", (prefix_list.generate_create_request(), declarative)))
        existing = fake.find({"Filters": [{"Name": "prefix-list-name", "Values": [prefix_list.name]}]})
        if not existing:
            created = make_prefix_list("pl-new-horey", prefix_list.name, [], max_entries=prefix_list.max_entries)
            fake.prefix_lists.append(created)
            stored_associations[created.id] = []
            existing = [created]
        prefix_list.id = existing[0].id
        entries = {} if declarative else {entry.cidr: entry.description for entry in stored_entries.get(prefix_list.id,
                                                                                                         [])}
        entries.update({entry.cidr: entry.description for entry in prefix_list.entries})
        stored_entries[prefix_list.id] = [ManagedPrefixList.Entry({"Cidr": cidr, "Description": description})
                                          for cidr, description in entries.items()]

    monkeypatch.setattr(EC2Client, "get_region_managed_prefix_lists", get_region_managed_prefix_lists)
    monkeypatch.setattr(EC2Client, "update_managed_prefix_list_full_information",
                        update_managed_prefix_list_full_information)
    monkeypatch.setattr(EC2Client, "provision_managed_prefix_list", provision_managed_prefix_list)
    monkeypatch.setattr(EC2Client, "dispose_managed_prefix_list", lambda _self, prefix_list: fake.calls.append(
        ("dispose_managed_prefix_list", prefix_list.id)))
    return fake


def call_tool_error(mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any], match: str) -> None:
    with pytest.raises(ToolError, match=match):
        asyncio.run(mcp_server.call_tool(f"infrastructure_api_{tool_name}", arguments))


@pytest.mark.unit
def test_ec2_list_prefix_lists(tagged_mcp_server: MCPServer, fake_prefix_lists: FakePrefixLists) -> None:
    prefix_lists = call(tagged_mcp_server, "ec2_list_prefix_lists", {})["result"]
    assert [prefix_list["id"] for prefix_list in prefix_lists] == ["pl-office-horey", "pl-used-horey", "pl-s3-horey"]
    assert prefix_lists[0] == {"id": "pl-office-horey", "name": "office-horey",
                               "arn": "arn:aws:ec2:us-west-2:123456789012:prefix-list/pl-office-horey",
                               "owner_id": "123456789012", "aws_managed": False, "address_family": "IPv4",
                               "max_entries": 2, "version": 1, "state": "create-complete", "state_message": None}
    assert prefix_lists[2]["aws_managed"]

    customer = call(tagged_mcp_server, "ec2_list_prefix_lists", {"include_aws_managed": False,
                                                                 "include_entries": True})["result"]
    assert [prefix_list["id"] for prefix_list in customer] == ["pl-office-horey", "pl-used-horey"]
    assert customer[1]["entries"] == [{"cidr": "10.2.0.0/16", "description": "used-horey"}]
    assert customer[1]["associations"] == [{"resource_id": "sg-horey", "resource_owner": "123456789012"}]

    call(tagged_mcp_server, "ec2_list_prefix_lists", {"name": "office-*"})
    assert fake_prefix_lists.calls[-1] == ("get_region_managed_prefix_lists",
                                           {"Filters": [{"Name": "prefix-list-name", "Values": ["office-*"]}]})


@pytest.mark.unit
def test_ec2_get_prefix_list(tagged_mcp_server: MCPServer, fake_prefix_lists: FakePrefixLists) -> None:
    by_name = call(tagged_mcp_server, "ec2_get_prefix_list", {"name": "office-horey"})
    assert by_name["entries"] == [{"cidr": "10.0.0.0/16", "description": "office-horey"},
                                  {"cidr": "10.1.0.0/16", "description": "vpn-horey"}]
    assert by_name["associations"] == []
    assert call(tagged_mcp_server, "ec2_get_prefix_list", {"prefix_list_id": "pl-used-horey"})["name"] == "used-horey"

    call_tool_error(tagged_mcp_server, "ec2_get_prefix_list", {"name": "deleted-horey"}, "found: 0")
    call_tool_error(tagged_mcp_server, "ec2_get_prefix_list", {}, "Set name or prefix_list_id")
    call_tool_error(tagged_mcp_server, "ec2_get_prefix_list", {"name": "office-horey",
                                                                "prefix_list_id": "pl-office-horey"},
                    "Set name or prefix_list_id")
    fake_prefix_lists.prefix_lists.append(make_prefix_list("pl-office-2-horey", "office-horey", []))
    call_tool_error(tagged_mcp_server, "ec2_get_prefix_list", {"name": "office-horey"}, "found: 2")


@pytest.mark.unit
def test_ec2_provision_prefix_list_creates(tagged_mcp_server: MCPServer, fake_prefix_lists: FakePrefixLists) -> None:
    prefix_list = call(tagged_mcp_server, "ec2_provision_prefix_list", {
        "name": "new-horey", "entries": [{"cidr": "10.5.0.0/16", "description": "new-horey"},
                                         {"cidr": "10.6.0.0/16"}]})
    assert prefix_list["id"] == "pl-new-horey"
    assert prefix_list["entries"] == [{"cidr": "10.5.0.0/16", "description": "new-horey"},
                                      {"cidr": "10.6.0.0/16", "description": None}]
    assert fake_prefix_lists.calls[-2] == ("provision_managed_prefix_list", ({
        "PrefixListName": "new-horey", "MaxEntries": 10, "AddressFamily": "IPv4",
        "Entries": [{"Cidr": "10.5.0.0/16", "Description": "new-horey"}, {"Cidr": "10.6.0.0/16"}],
        "TagSpecifications": [{"ResourceType": "prefix-list", "Tags": [{"Key": "env", "Value": "dev-horey"},
                                                                       {"Key": "Name", "Value": "new-horey"}]}]},
        False))


@pytest.mark.unit
@pytest.mark.parametrize("entries, address_family, match", [
    ([{"cidr": "10.0.0.1/16"}], "IPv4", "Invalid CIDR"),
    ([{"cidr": "2001:db8::/32"}], "IPv4", "is not IPv4"),
    ([{"cidr": "10.0.0.0/16"}, {"cidr": "10.0.0.0/16"}], "IPv4", "Duplicate CIDR"),
    ([{"cidr": "10.0.0.0/16", "comment": "horey"}], "IPv4", "optional 'description'"),
    ([{"cidr": "10.0.0.0/16", "description": "h" * 256}], "IPv4", "longer than 255"),
    ([{"cidr": "10.0.0.0/16"}], "IPv5", "address_family must be one of"),
])
def test_ec2_provision_prefix_list_invalid_entries(tagged_mcp_server: MCPServer, fake_prefix_lists: FakePrefixLists,
                                                   entries: list[dict[str, str]], address_family: str,
                                                   match: str) -> None:
    call_tool_error(tagged_mcp_server, "ec2_provision_prefix_list",
                    {"name": "new-horey", "entries": entries, "address_family": address_family}, match)
    assert not [name for name, _ in fake_prefix_lists.calls if name == "provision_managed_prefix_list"]


@pytest.mark.unit
def test_ec2_provision_prefix_list_existing(tagged_mcp_server: MCPServer, fake_prefix_lists: FakePrefixLists) -> None:
    # Additive: 2 existing + 1 new CIDR do not fit max_entries 2 - grown to 3.
    prefix_list = call(tagged_mcp_server, "ec2_provision_prefix_list", {
        "name": "office-horey", "entries": [{"cidr": "10.3.0.0/16", "description": "lab-horey"}]})
    assert [entry["cidr"] for entry in prefix_list["entries"]] == ["10.0.0.0/16", "10.1.0.0/16", "10.3.0.0/16"]
    request, declarative = [value for name, value in fake_prefix_lists.calls
                            if name == "provision_managed_prefix_list"][-1]
    assert (request["MaxEntries"], declarative) == (3, False)

    # Declarative: max_entries is never shrunk.
    prefix_list = call(tagged_mcp_server, "ec2_provision_prefix_list", {
        "name": "office-horey", "entries": [{"cidr": "10.0.0.0/16", "description": "office-horey"}],
        "declarative": True})
    assert prefix_list["entries"] == [{"cidr": "10.0.0.0/16", "description": "office-horey"}]
    request, declarative = [value for name, value in fake_prefix_lists.calls
                            if name == "provision_managed_prefix_list"][-1]
    assert (request["MaxEntries"], declarative) == (2, True)

    call_tool_error(tagged_mcp_server, "ec2_provision_prefix_list", {
        "name": "office-horey", "entries": [{"cidr": "10.0.0.0/16"}], "max_entries": 1},
                    "shrinking is not supported")
    call_tool_error(tagged_mcp_server, "ec2_provision_prefix_list", {
        "name": "office-horey", "entries": [{"cidr": "10.7.0.0/16"}, {"cidr": "10.8.0.0/16"},
                                            {"cidr": "10.9.0.0/16"}], "max_entries": 3},
                    "less than the number of resulting entries 4")
    call_tool_error(tagged_mcp_server, "ec2_provision_prefix_list", {
        "name": "com.amazonaws.us-west-2.s3", "entries": [{"cidr": "10.0.0.0/16"}]}, "AWS-managed")
    call_tool_error(tagged_mcp_server, "ec2_provision_prefix_list", {
        "name": "office-horey", "entries": [{"cidr": "2001:db8::/32"}], "address_family": "IPv6"},
                    "address family is IPv4")


@pytest.mark.unit
def test_ec2_dispose_prefix_list(tagged_mcp_server: MCPServer, fake_prefix_lists: FakePrefixLists) -> None:
    assert call(tagged_mcp_server, "ec2_dispose_prefix_list", {"name": "office-horey"})["result"] == \
        "Prefix list office-horey deleted"
    assert call(tagged_mcp_server, "ec2_dispose_prefix_list", {"prefix_list_id": "pl-missing-horey"})["result"] == \
        "Prefix list pl-missing-horey did not exist"
    call_tool_error(tagged_mcp_server, "ec2_dispose_prefix_list", {"name": "missing-horey", "missing_ok": False},
                    "found: 0")
    call_tool_error(tagged_mcp_server, "ec2_dispose_prefix_list", {"name": "used-horey"},
                    r"referenced by: \['sg-horey'\]")
    call_tool_error(tagged_mcp_server, "ec2_dispose_prefix_list", {"prefix_list_id": "pl-s3-horey"}, "AWS-managed")
    assert [value for name, value in fake_prefix_lists.calls
            if name == "dispose_managed_prefix_list"] == ["pl-office-horey"]


@pytest.mark.unit
def test_mcp_tools_classes(tmp_path: Path) -> None:
    """
    Every API class registers its own tools; all of them are wired into register_mcp_tools.
    """

    def tool_names(mcp_tools_class: Any) -> list[str]:
        registry = MCPToolsRegistry(MCPServer("horey"), "infrastructure_api", tmp_path)
        mcp_tools_class(registry, lambda configuration_name: None).register()
        return [name.removeprefix("infrastructure_api_") for name in registry.tool_names
                if name != "infrastructure_api_list_configurations"]

    by_class = {mcp_tools_class.__name__: tool_names(mcp_tools_class) for mcp_tools_class in MCP_TOOLS_CLASSES}
    assert by_class["EnvironmentAPIMCPTools"] == ["get_environment", "get_ecs_cluster", "get_load_balancer",
                                                  "get_load_balancer_target_groups", "list_cloudwatch_alarms",
                                                  "get_rds_cluster"]
    assert by_class["SecretsAPIMCPTools"] == ["get_secret", "download_secret_file"]
    assert by_class["CloudwatchAPIMCPTools"][0] == "get_cloudwatch_log_group"
    assert len(by_class["CloudwatchAPIMCPTools"]) == 7
    assert all(name.startswith("ec2_") for name in by_class["EC2APIMCPTools"])
    assert len(by_class["EC2APIMCPTools"]) == 22
    assert by_class["CICDAPIMCPTools"] == ["cicd_run_remote_provision_constructor", "cicd_get_jenkins_job_parameters",
                                           "cicd_get_github_workflow_run_parameters"]

    registry = MCPToolsRegistry(MCPServer("horey"), "infrastructure_api", tmp_path)
    register_mcp_tools(registry)
    assert len(registry.tool_names) == len(set(registry.tool_names)) == 1 + sum(map(len, by_class.values()))


@pytest.fixture(name="remote_provisions")
def fixture_remote_provisions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    """
    Records the targets and the system function calls instead of SSH.
    The SSH key secrets are written to tmp_path / "deployment".
    """

    provisions: list[dict[str, Any]] = []
    deployment_dir_path = tmp_path / "deployment"
    deployment_dir_path.mkdir()

    def get_remoter(_self: Any, target: Any, windows: bool = False, default_timeout: int = 0) -> Any:
        return SimpleNamespace(target=target, windows=windows, timeout=default_timeout)

    def provision_system_function_remote(_self: Any, remoter: Any, system_function_name: str, **kwargs: Any) -> bool:
        provisions.append({"remoter": remoter, "system_function_name": system_function_name, **kwargs})
        if kwargs.get("command") == "fail":
            raise RuntimeError("provisioning failed")
        return True

    def get_secret_file(_self: Any, secret_name: str, dir_path: Path, region: Any = None) -> None:
        provisions.append({"secret_file": secret_name, "region": region.region_mark})
        (dir_path / secret_name).write_text("key")

    monkeypatch.setattr(CICDAPIConfigurationPolicy, "deployment_directory", property(lambda _self: deployment_dir_path))
    monkeypatch.setattr(AWSAPI, "get_secret_file", get_secret_file)
    monkeypatch.setattr(RemoteDeployer, "get_remoter", get_remoter)
    monkeypatch.setattr(ProvisionConstructor, "provision_system_function_remote", provision_system_function_remote)
    return provisions


@pytest.mark.unit
def test_run_remote_provision_constructor_storage_service(mcp_server: MCPServer, fake_ec2: FakeEC2,
                                                          remote_provisions: list[dict[str, Any]]) -> None:
    fake_ec2.instances.append(make_instance("bastion-horey"))
    fake_ec2.instances[-1].public_ip_address = "1.2.3.4"
    fake_ec2.instances[-1].key_name = "bastion-key-horey"
    fake_ec2.instances[0].key_name = "key-horey"

    assert call(mcp_server, "cicd_run_remote_provision_constructor", {
        "instance_name": "instance-horey", "system_function_name": "crowdstrike",
        "parameters": {"action": "install_falcon_sensor"}, "bucket_name": "bucket-horey",
        "bucket_path_prefix": "/deployments/horey/", "bastion_names": ["bastion-horey"], "timeout_seconds": 60,
        "configuration_name": DEV}) == {"instance_name": "instance-horey", "address": "10.0.0.10",
                                        "system_function_name": "crowdstrike",
                                        "s3_deployment_uri": "s3://bucket-horey/deployments/horey",
                                        "preserve_status": True, "result": True}

    *secret_files, provision = remote_provisions
    assert secret_files == [{"secret_file": "key-horey", "region": "us-west-2"},
                            {"secret_file": "bastion-key-horey", "region": "us-west-2"}]
    assert provision["system_function_name"] == "crowdstrike"
    assert provision["action"] == "install_falcon_sensor"
    assert "s3_deployment_uri" not in provision
    storage_service = provision["storage_service"]
    assert isinstance(storage_service, S3StorageService)
    assert (storage_service.bucket.name, storage_service.base_path) == ("bucket-horey", "deployments/horey")
    target = provision["remoter"].target
    assert target.deployment_target_address == "10.0.0.10"
    assert [link.address for link in target.bastion_chain] == ["1.2.3.4"]
    assert provision["remoter"].timeout == 60


@pytest.mark.unit
def test_run_remote_provision_constructor_no_bucket(mcp_server: MCPServer, fake_ec2: FakeEC2,
                                                    remote_provisions: list[dict[str, Any]]) -> None:
    assert call(mcp_server, "cicd_run_remote_provision_constructor", {
        "instance_name": "instance-horey", "system_function_name": "raw", "parameters": {"command": "ls"},
        "ssh_key_secret_name": "key-horey", "configuration_name": DEV})["result"] is True
    assert remote_provisions[-1]["storage_service"] is None
    assert remote_provisions[-1]["command"] == "ls"


@pytest.mark.unit
@pytest.mark.parametrize("command", ["ls", "fail"])
def test_run_remote_provision_constructor_preserve_status(mcp_server: MCPServer, fake_ec2: FakeEC2,
                                                          remote_provisions: list[dict[str, Any]], tmp_path: Path,
                                                          command: str) -> None:
    """
    The stopped instance is started for the run and stopped after it; only the new key files are deleted.
    Also when the system function fails.
    """

    fake_ec2.instances.append(make_instance("bastion-horey"))
    fake_ec2.instances[-1].public_ip_address = "1.2.3.4"
    fake_ec2.instances[-1].key_name = "bastion-key-horey"
    existing_key_file_path = tmp_path / "deployment" / "bastion-key-horey"
    existing_key_file_path.write_text("existing key")

    arguments = {"instance_name": "runner-horey", "system_function_name": "raw", "parameters": {"command": command},
                 "ssh_key_secret_name": "key-horey", "bastion_names": ["bastion-horey"], "configuration_name": DEV}
    if command == "fail":
        with pytest.raises(ToolError, match="provisioning failed"):
            asyncio.run(mcp_server.call_tool("infrastructure_api_cicd_run_remote_provision_constructor", arguments))
    else:
        assert call(mcp_server, "cicd_run_remote_provision_constructor", arguments)["result"] is True

    assert [name for name, _ in fake_ec2.calls if name.endswith("_instances") or name == "stop_instance"][-2:] == [
        "start_instances", "stop_instance"]
    assert ("stop_instance", False) in fake_ec2.calls
    assert remote_provisions[-1]["command"] == command
    assert not (tmp_path / "deployment" / "key-horey").exists()
    assert existing_key_file_path.read_text() == "key"


@pytest.mark.unit
def test_run_remote_provision_constructor_running_instance(mcp_server: MCPServer, fake_ec2: FakeEC2,
                                                           remote_provisions: list[dict[str, Any]],
                                                           tmp_path: Path) -> None:
    (tmp_path / "deployment" / "key-horey").write_text("existing key")
    call(mcp_server, "cicd_run_remote_provision_constructor", {
        "instance_name": "instance-horey", "system_function_name": "raw", "parameters": {"command": "ls"},
        "ssh_key_secret_name": "key-horey", "configuration_name": DEV})
    assert not [name for name, _ in fake_ec2.calls if name in ("start_instances", "stop_instance")]
    assert remote_provisions[-1]["command"] == "ls"
    assert (tmp_path / "deployment" / "key-horey").exists()


@pytest.mark.unit
def test_run_remote_provision_constructor_no_preserve_status(mcp_server: MCPServer, fake_ec2: FakeEC2,
                                                             remote_provisions: list[dict[str, Any]],
                                                             tmp_path: Path) -> None:
    assert call(mcp_server, "cicd_run_remote_provision_constructor", {
        "instance_name": "runner-horey", "system_function_name": "raw", "parameters": {"command": "ls"},
        "ssh_key_secret_name": "key-horey", "preserve_status": False,
        "configuration_name": DEV})["preserve_status"] is False
    assert [name for name, _ in fake_ec2.calls if name in ("start_instances", "stop_instance")] == ["start_instances"]
    assert remote_provisions[-1]["command"] == "ls"
    assert (tmp_path / "deployment" / "key-horey").exists()


@pytest.mark.unit
@pytest.mark.parametrize("arguments, error", [
    ({"parameters": {"s3_deployment_uri": "s3://bucket-horey/"}}, "not accepted in parameters"),
    ({"bucket_name": "s3://bucket-horey"}, "bare bucket name"),
    ({"bucket_path_prefix": "deployments"}, "needs bucket_name"),
])
def test_run_remote_provision_constructor_errors(mcp_server: MCPServer, remote_provisions: list[dict[str, Any]],
                                                 arguments: dict[str, Any], error: str) -> None:
    with pytest.raises(ToolError, match=error):
        asyncio.run(mcp_server.call_tool("infrastructure_api_cicd_run_remote_provision_constructor", {
            "instance_name": "instance-horey", "system_function_name": "crowdstrike",
            "configuration_name": DEV, **arguments}))
    assert remote_provisions == []


CI_SECRETS = {
    "jenkins_api_configuration": json.dumps({"host": "https://jenkins.horey.com", "username": "user-horey",
                                             "token": "token-horey"}),
    "jenkins-other-horey": json.dumps({"host": "https://jenkins-other.horey.com", "username": "user-horey",
                                       "token": "token-horey"}),
    "github_api_configuration": json.dumps({"owner": "org-horey", "pat": "pat-horey"}),
    "not-json-horey": "token-horey",
    "unknown-key-horey": json.dumps({"hostname": "https://jenkins.horey.com"}),
}


@pytest.fixture(name="ci_requests")
def fixture_ci_requests(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """
    Secrets Manager and Jenkins / GitHub calls: (name, details).
    """

    requests: list[tuple[str, Any]] = []

    def get_secret_value(_self: AWSAPI, secret_name: str, region: Any = None, ignore_missing: bool = False) -> str:
        del ignore_missing
        requests.append(("secret", (secret_name, region.region_mark)))
        return CI_SECRETS[secret_name]

    def get_job_info(self: JenkinsAPI, job_name: str) -> dict[str, Any]:
        requests.append(("get_job_info", (self.configuration.host, job_name)))
        return {"property": [{"parameterDefinitions": [
            {"name": "BRANCH", "type": "StringParameterDefinition", "description": "Branch",
             "defaultParameterValue": {"value": "main"}}]}]}

    def get_build_parameters(self: JenkinsAPI, job_name: str, build_number: int) -> dict[str, Any]:
        requests.append(("get_build_parameters", (self.configuration.host, job_name, build_number)))
        return {"BRANCH": "branch-horey"}

    def get_workflow_run_step_input_parameters(self: GithubAPI, repo_name: str, run_id: int, job_name: Any = None,
                                               step_name: Any = None) -> list[dict[str, Any]]:
        requests.append(("get_workflow_run_step_input_parameters",
                         (self.configuration.owner, repo_name, run_id, job_name, step_name)))
        return [{"job_name": "build", "job_id": 7, "step_name": "Checkout", "step_number": 1,
                 "parameters": {"ref": "branch-horey"}}]

    monkeypatch.setattr(AWSAPI, "get_secret_value", get_secret_value)
    monkeypatch.setattr(JenkinsAPI, "get_job_info", get_job_info)
    monkeypatch.setattr(JenkinsAPI, "get_build_parameters", get_build_parameters)
    monkeypatch.setattr(GithubAPI, "get_workflow_run_step_input_parameters", get_workflow_run_step_input_parameters)
    return requests


@pytest.mark.unit
def test_cicd_get_jenkins_job_parameters(mcp_server: MCPServer, ci_requests: list[tuple[str, Any]]) -> None:
    assert call(mcp_server, "cicd_get_jenkins_job_parameters", {"job_name": "folder-horey/job-horey",
                                                                "configuration_name": PRODUCTION}) == {
        "job_name": "folder-horey/job-horey",
        "parameters": [{"name": "BRANCH", "type": "StringParameterDefinition", "default": "main",
                        "description": "Branch", "choices": None}]}
    assert ci_requests == [("secret", ("jenkins_api_configuration", "us-east-1")),
                           ("get_job_info", ("https://jenkins.horey.com", "folder-horey/job-horey"))]

    result = call(mcp_server, "cicd_get_jenkins_job_parameters", {
        "job_name": "job-horey", "build_number": 7, "jenkins_secret_name": "jenkins-other-horey",
        "configuration_name": DEV})
    assert (result["build_number"], result["build_parameters"]) == (7, {"BRANCH": "branch-horey"})
    assert ci_requests[-1] == ("get_build_parameters", ("https://jenkins-other.horey.com", "job-horey", 7))
    assert ("secret", ("jenkins-other-horey", "us-west-2")) in ci_requests


@pytest.mark.unit
@pytest.mark.parametrize("secret_name, match", [("not-json-horey", "must be a JSON object"),
                                                 ("unknown-key-horey", "No attribute found with name _hostname")])
def test_cicd_jenkins_secret_errors(mcp_server: MCPServer, ci_requests: list[tuple[str, Any]], secret_name: str,
                                    match: str) -> None:
    assert ci_requests == []
    with pytest.raises(ToolError, match=match) as error_info:
        asyncio.run(mcp_server.call_tool("infrastructure_api_cicd_get_jenkins_job_parameters", {
            "job_name": "job-horey", "jenkins_secret_name": secret_name, "configuration_name": DEV}))
    assert "token-horey" not in str(error_info.value)


@pytest.mark.unit
def test_cicd_get_github_workflow_run_parameters(mcp_server: MCPServer, ci_requests: list[tuple[str, Any]]) -> None:
    assert call(mcp_server, "cicd_get_github_workflow_run_parameters", {
        "repo_name": "repo-horey", "run_id": 42, "step_name": "Checkout", "configuration_name": DEV})["result"] == [
        {"job_name": "build", "job_id": 7, "step_name": "Checkout", "step_number": 1,
         "parameters": {"ref": "branch-horey"}}]
    assert ci_requests == [("secret", ("github_api_configuration", "us-west-2")),
                           ("get_workflow_run_step_input_parameters", ("org-horey", "repo-horey", 42, None,
                                                                       "Checkout"))]
