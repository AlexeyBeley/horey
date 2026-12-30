"""
Inspection tools, P4: Amazon OpenSearch Service domains through the AWS control plane - domains, configuration, change
progress, update durations (CloudTrail calls joined to DescribeDomainChangeProgress, the latest change, the upgrade
history), upgrades, health, nodes, maintenance, scheduled actions, dry runs, versions, Auto-Tune - and the AWS/ES
CloudWatch metrics. AWS stubbed with botocore Stubber.
"""

import asyncio
import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from botocore.stub import ANY
from inspection_stubs import NOW, StubbedAWS, call, call_error, fixture_aws, fixture_mcp_server  # pylint: disable= unused-import
from mcp.server.mcpserver import MCPServer

from horey.aws_api.aws_api import AWSAPI
from horey.aws_api.aws_clients.aws_api_error import AWSAPIError
from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.inspection_apis import FORBIDDEN_IAM_ACTIONS, get_read_only_iam_policy
from horey.infrastructure_api.opensearch_inspection_api import OpenSearchInspectionAPI

# pylint: disable= missing-function-docstring, too-many-arguments, too-many-positional-arguments

DOMAIN = "domain-horey"
OTHER_DOMAIN = "domain-other-horey"
ACCOUNT_ID = "123456789012"
DOMAIN_ARN = f"arn:aws:es:us-east-1:{ACCOUNT_ID}:domain/{DOMAIN}"
# ChangeId and DryRunId are GUIDs in the service model: 36 characters.
CHANGE_ID = "change-id-horey-00000000000000000001"
CHANGE_ID_2 = "change-id-horey-00000000000000000002"
DRY_RUN_ID = "dry-run-id-horey-0000000000000000001"
PRINCIPAL = f"arn:aws:sts::{ACCOUNT_ID}:assumed-role/role-horey/user-horey"
ACCESS_KEY_ID = "ASIAEXAMPLEHOREY0000"
OTHER_REGION = "eu-west-1"
POLICY_FILE_PATH = Path(__file__).parent.parent / "docs" / "aws_read_only_inspection_policy.json"
ACCESS_POLICIES = json.dumps({"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT_ID}:role/role-horey"}, "Action": "es:ESHttp*",
     "Resource": f"{DOMAIN_ARN}/*"}]})
ADVANCED_OPTIONS = {"rest.action.multi.allow_explicit_index": "true", "override_main_response_version": "false",
                    "indices.fielddata.cache.size": "20"}
START = NOW - datetime.timedelta(hours=2)
LAST_STAGE = datetime.timedelta(hours=1, minutes=23, seconds=5)

OPENSEARCH_TOOLS = ["opensearch_list_domains", "opensearch_describe_domain", "opensearch_get_change_progress",
                    "opensearch_get_upgrade_history", "opensearch_get_update_durations",
                    "opensearch_describe_domain_config", "opensearch_describe_domain_health",
                    "opensearch_describe_domain_nodes", "opensearch_list_scheduled_actions",
                    "opensearch_list_domain_maintenances", "opensearch_get_domain_maintenance_status",
                    "opensearch_get_dry_run_progress", "opensearch_list_versions",
                    "opensearch_get_compatible_versions", "opensearch_describe_domain_auto_tunes",
                    "opensearch_list_domain_packages", "opensearch_get_domain_metrics"]
OPENSEARCH_ACTIONS = ["es:DescribeDomain", "es:DescribeDomainAutoTunes", "es:DescribeDomainChangeProgress",
                      "es:DescribeDomainConfig", "es:DescribeDomainHealth", "es:DescribeDomainNodes",
                      "es:DescribeDomains", "es:DescribeDryRunProgress", "es:GetCompatibleVersions",
                      "es:GetDomainMaintenanceStatus", "es:GetUpgradeHistory", "es:GetUpgradeStatus",
                      "es:ListDomainMaintenances", "es:ListDomainNames", "es:ListPackagesForDomain",
                      "es:ListScheduledActions", "es:ListVersions"]
DATA_PLANE_ACTIONS = ["es:ESHttpGet", "es:ESHttpPost", "es:ESHttpPut", "es:ESHttpDelete", "es:ESHttpHead",
                      "es:ESHttpPatch", "es:ESCrossClusterGet"]

# Tool: (minimal arguments, the first opensearch operation, its error code when the resource does not exist).
TOOLS = {
    "opensearch_list_domains": ({}, "list_domain_names", "ValidationException"),
    "opensearch_describe_domain": ({"domain_name": DOMAIN}, "describe_domain", "ResourceNotFoundException"),
    "opensearch_get_change_progress": ({"domain_name": DOMAIN}, "describe_domain_change_progress",
                                       "ResourceNotFoundException"),
    "opensearch_get_upgrade_history": ({"domain_name": DOMAIN}, "get_upgrade_history", "ResourceNotFoundException"),
    "opensearch_get_update_durations": ({"domain_name": DOMAIN}, "describe_domain", "ResourceNotFoundException"),
    "opensearch_describe_domain_config": ({"domain_name": DOMAIN}, "describe_domain_config",
                                          "ResourceNotFoundException"),
    "opensearch_describe_domain_health": ({"domain_name": DOMAIN}, "describe_domain_health",
                                          "ResourceNotFoundException"),
    "opensearch_describe_domain_nodes": ({"domain_name": DOMAIN}, "describe_domain_nodes",
                                         "ResourceNotFoundException"),
    "opensearch_list_scheduled_actions": ({"domain_name": DOMAIN}, "list_scheduled_actions",
                                          "ResourceNotFoundException"),
    "opensearch_list_domain_maintenances": ({"domain_name": DOMAIN}, "list_domain_maintenances",
                                            "ResourceNotFoundException"),
    "opensearch_get_domain_maintenance_status": ({"domain_name": DOMAIN, "maintenance_id": "maintenance-id-horey"},
                                                 "get_domain_maintenance_status", "ResourceNotFoundException"),
    "opensearch_get_dry_run_progress": ({"domain_name": DOMAIN}, "describe_dry_run_progress",
                                        "ResourceNotFoundException"),
    "opensearch_list_versions": ({}, "list_versions", "ValidationException"),
    "opensearch_get_compatible_versions": ({"domain_name": DOMAIN}, "get_compatible_versions",
                                           "ResourceNotFoundException"),
    "opensearch_describe_domain_auto_tunes": ({"domain_name": DOMAIN}, "describe_domain_auto_tunes",
                                              "ResourceNotFoundException"),
    "opensearch_list_domain_packages": ({"domain_name": DOMAIN}, "list_packages_for_domain",
                                        "ResourceNotFoundException"),
    "opensearch_get_domain_metrics": ({"domain_name": DOMAIN}, "describe_domain", "ResourceNotFoundException"),
}


def iso(value: datetime.datetime) -> str:
    return value.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def upgrade_history_item(index: int) -> dict[str, Any]:
    return {"UpgradeName": f"upgrade-horey-{index}", "StartTimestamp": NOW - datetime.timedelta(days=index),
            "UpgradeStatus": "SUCCEEDED", "StepsList": []}


def scheduled_action(index: int) -> dict[str, Any]:
    return {"Id": f"action-id-horey-{index}", "Type": "SERVICE_SOFTWARE_UPDATE", "Severity": "LOW",
            "ScheduledTime": int(NOW.timestamp() * 1000) - index * 1000, "Status": "COMPLETED"}


def maintenance(index: int) -> dict[str, Any]:
    return {"MaintenanceId": f"maintenance-id-horey-{index}", "DomainName": DOMAIN, "Action": "REBOOT_NODE",
            "Status": "COMPLETED", "CreatedAt": NOW - datetime.timedelta(hours=index),
            "UpdatedAt": NOW - datetime.timedelta(hours=index) + datetime.timedelta(minutes=5)}


def auto_tune(index: int) -> dict[str, Any]:
    return {"AutoTuneType": "SCHEDULED_ACTION", "AutoTuneDetails": {"ScheduledAutoTuneDetails": {
        "Date": NOW - datetime.timedelta(days=index), "ActionType": "JVM_HEAP_SIZE_TUNING",
        "Action": "action-horey", "Severity": "LOW"}}}


def version(index: int) -> str:
    return f"OpenSearch_2.{index}"


def package(index: int) -> dict[str, Any]:
    return {"PackageID": f"F{index:011d}", "PackageName": f"package-horey-{index}", "PackageType": "TXT-DICTIONARY",
            "LastUpdated": NOW - datetime.timedelta(days=index), "DomainName": DOMAIN, "DomainPackageStatus": "ACTIVE",
            "PackageVersion": "v1", "ReferencePath": f"analyzers/F{index:011d}"}


# List tool: (operation, response list key, item factory, takes domain_name).
LIST_TOOLS = {
    "opensearch_get_upgrade_history": ("get_upgrade_history", "UpgradeHistories", upgrade_history_item, True),
    "opensearch_list_scheduled_actions": ("list_scheduled_actions", "ScheduledActions", scheduled_action, True),
    "opensearch_list_domain_maintenances": ("list_domain_maintenances", "DomainMaintenances", maintenance, True),
    "opensearch_describe_domain_auto_tunes": ("describe_domain_auto_tunes", "AutoTunes", auto_tune, True),
    "opensearch_list_versions": ("list_versions", "Versions", version, False),
    "opensearch_list_domain_packages": ("list_packages_for_domain", "DomainPackageDetailsList", package, True),
}


def domain_status(**values: Any) -> dict[str, Any]:
    status = {
        "DomainId": f"{ACCOUNT_ID}/{DOMAIN}", "DomainName": DOMAIN, "ARN": DOMAIN_ARN, "Created": True,
        "Deleted": False, "Processing": False, "UpgradeProcessing": False, "EngineVersion": "OpenSearch_2.11",
        "Endpoint": "search-domain-horey.us-east-1.es.amazonaws.com", "DomainProcessingStatus": "Active",
        "ClusterConfig": {"InstanceType": "r6g.large.search", "InstanceCount": 3, "DedicatedMasterEnabled": True,
                          "DedicatedMasterType": "m6g.large.search", "DedicatedMasterCount": 3,
                          "ZoneAwarenessEnabled": True, "ZoneAwarenessConfig": {"AvailabilityZoneCount": 3},
                          "WarmEnabled": False, "ColdStorageOptions": {"Enabled": False},
                          "NodeOptions": [{"NodeType": "coordinator", "NodeConfig": {"Enabled": False}}]},
        "EBSOptions": {"EBSEnabled": True, "VolumeType": "gp3", "VolumeSize": 100},
        "AccessPolicies": ACCESS_POLICIES, "AdvancedOptions": dict(ADVANCED_OPTIONS),
        "AdvancedSecurityOptions": {"Enabled": True, "InternalUserDatabaseEnabled": True,
                                    "AnonymousAuthEnabled": False},
        "ServiceSoftwareOptions": {"CurrentVersion": "OpenSearch_2_11_R20260101", "NewVersion": "",
                                   "UpdateAvailable": False, "Cancellable": False, "UpdateStatus": "COMPLETED",
                                   "Description": "There is no software update available for this domain.",
                                   "AutomatedUpdateDate": NOW, "OptionalDeployment": True},
        "SoftwareUpdateOptions": {"AutoSoftwareUpdateEnabled": False},
        "OffPeakWindowOptions": {"Enabled": True, "OffPeakWindow": {"WindowStartTime": {"Hours": 2, "Minutes": 0}}},
        "AutoTuneOptions": {"State": "ENABLED", "UseOffPeakWindow": True}}
    status.update(values)
    return status


def change_progress(status: str, start: datetime.datetime, last_updated: datetime.datetime | None,
                    stages: list[dict[str, Any]], change_id: str = CHANGE_ID,
                    initiated_by: str = "CUSTOMER") -> dict[str, Any]:
    progress = {"ChangeId": change_id, "StartTime": start, "Status": status, "PendingProperties": [],
                "CompletedProperties": ["ClusterConfig"], "TotalNumberOfStages": len(stages),
                "ChangeProgressStages": stages,
                "ConfigChangeStatus": "Completed" if status == "COMPLETED" else "ApplyingChanges",
                "InitiatedBy": initiated_by}
    if last_updated is not None:
        progress["LastUpdatedTime"] = last_updated
    return progress


def blue_green_stages(start: datetime.datetime) -> list[dict[str, Any]]:
    """
    Out of order on purpose: the timeline sorts them by LastUpdated.
    """

    return [{"Name": "Deleting older resources", "Status": "COMPLETED", "Description": "description-horey",
             "LastUpdated": start + LAST_STAGE},
            {"Name": "Validation", "Status": "COMPLETED", "Description": "description-horey",
             "LastUpdated": start + datetime.timedelta(minutes=1)},
            {"Name": "Copying shards to new nodes", "Status": "COMPLETED", "Description": "description-horey",
             "LastUpdated": start + datetime.timedelta(minutes=50)},
            {"Name": "Creating a new environment", "Status": "COMPLETED", "Description": "description-horey",
             "LastUpdated": start + datetime.timedelta(minutes=5)}]


def update_response(change_id: str) -> dict[str, Any]:
    """
    CloudTrail responseElements of UpdateDomainConfig.
    """

    return {"domainConfig": {"clusterConfig": {"options": {"instanceType": "r6g.xlarge.search"}},
                             "changeProgressDetails": {"changeId": change_id, "message": "message-horey"}}}


def cloudtrail_event(event_id: str, event_name: str, event_time: datetime.datetime,
                     request: dict[str, Any] | None = None, response: dict[str, Any] | None = None,
                     error_code: str | None = None, principal: str = PRINCIPAL,
                     domain_name: str = DOMAIN) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "eventID": event_id, "eventName": event_name, "eventSource": "es.amazonaws.com", "readOnly": False,
        "userIdentity": {"type": "AssumedRole", "arn": principal, "accessKeyId": ACCESS_KEY_ID},
        "awsRegion": "us-east-1", "requestParameters": {"domainName": domain_name, **(request or {})},
        "responseElements": response}
    if error_code:
        payload.update({"errorCode": error_code, "errorMessage": "User: role-horey is not authorized"})
    return {"EventId": event_id, "EventName": event_name, "ReadOnly": "false", "AccessKeyId": ACCESS_KEY_ID,
            "EventTime": event_time, "EventSource": "es.amazonaws.com", "Username": "user-horey", "Resources": [],
            "CloudTrailEvent": json.dumps(payload)}


def add_update_durations(aws: StubbedAWS, domain: dict[str, Any] | None = None,
                         events: list[dict[str, Any]] | None = None, upgrades: list[dict[str, Any]] | None = None,
                         progresses: list[dict[str, Any]] | None = None) -> None:
    """
    The calls of opensearch_get_update_durations, in order: DescribeDomain, one CloudTrail lookup per update event name
    (events newest first), GetUpgradeHistory, DescribeDomainChangeProgress per change id, newest first.
    """

    aws.add("opensearch", "describe_domain", {"DomainStatus": domain or domain_status()},
            expected_params={"DomainName": DOMAIN})
    for event_name in OpenSearchInspectionAPI.UPDATE_EVENT_NAMES:
        aws.add("cloudtrail", "lookup_events",
                {"Events": [event for event in events or [] if event["EventName"] == event_name]},
                expected_params={"StartTime": ANY, "EndTime": ANY, "MaxResults": 50, "LookupAttributes": [
                    {"AttributeKey": "EventName", "AttributeValue": event_name}]})
    aws.add("opensearch", "get_upgrade_history", {"UpgradeHistories": upgrades or []},
            expected_params={"DomainName": DOMAIN})
    for progress in progresses or []:
        aws.add("opensearch", "describe_domain_change_progress", {"ChangeProgressStatus": progress},
                expected_params={"DomainName": DOMAIN, "ChangeId": progress["ChangeId"]})


@pytest.fixture(name="frozen_now")
def fixture_frozen_now(monkeypatch: pytest.MonkeyPatch) -> datetime.datetime:
    """
    OpenSearchInspectionAPI.now frozen at NOW: running changes are measured until it.
    """

    monkeypatch.setattr(OpenSearchInspectionAPI, "now", staticmethod(lambda: NOW))
    return NOW


@pytest.fixture(name="real_now")
def fixture_real_now(monkeypatch: pytest.MonkeyPatch) -> datetime.datetime:
    """
    OpenSearchInspectionAPI.now frozen at the current time. The update durations tests cannot use NOW: CloudTrail
    lookups accept only the last 90 days of the real clock.
    """

    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    monkeypatch.setattr(OpenSearchInspectionAPI, "now", staticmethod(lambda: now))
    return now


# ---- every tool ----

@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_not_found(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, operation, code = TOOLS[tool_name]
    aws.error("opensearch", operation, code, "Domain not found: domain-horey", 409 if "NotFound" in code else 400)
    text = call_error(mcp_server, tool_name, arguments)
    assert code in text and "Domain not found: domain-horey" in text
    if "NotFound" in code:
        assert f"{code} (not_found)" in text


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_access_denied(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments, operation, _ = TOOLS[tool_name]
    aws.error("opensearch", operation, "AccessDeniedException", "User: role-horey is not authorized", 403)
    assert "AccessDeniedException (access_denied)" in call_error(mcp_server, tool_name, arguments)


@pytest.mark.unit
def test_not_found_is_aws_api_error_not_found(aws: StubbedAWS) -> None:
    aws.error("opensearch", "describe_domain", "ResourceNotFoundException", "Domain not found: domain-horey", 409)
    api = OpenSearchInspectionAPI(SimpleNamespace(aws_api=AWSAPI(), region=Region.get_region("us-east-1")))
    with pytest.raises(AWSAPIError) as error_info:
        api.describe_domain(DOMAIN)
    assert error_info.value.is_not_found and error_info.value.code == "ResourceNotFoundException"


def add_pages(aws: StubbedAWS, tool_name: str) -> None:
    operation, key, item, by_domain = LIST_TOOLS[tool_name]
    request = {"DomainName": DOMAIN} if by_domain else {}
    aws.add("opensearch", operation, {key: [item(1)], "NextToken": "token-horey"}, expected_params=request)
    aws.add("opensearch", operation, {key: [item(2)]}, expected_params={**request, "NextToken": "token-horey"})
    if tool_name == "opensearch_get_upgrade_history":
        aws.add("opensearch", "get_upgrade_status", {}, expected_params=request)


@pytest.mark.unit
@pytest.mark.parametrize("tool_name", sorted(LIST_TOOLS))
def test_list_pages_limit_and_truncated(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str) -> None:
    arguments = {"domain_name": DOMAIN} if LIST_TOOLS[tool_name][3] else {}
    add_pages(aws, tool_name)
    result = call(mcp_server, tool_name, {**arguments, "limit": 0})
    assert result["count"] == 2 and result["truncated"] is False
    add_pages(aws, tool_name)
    result = call(mcp_server, tool_name, {**arguments, "limit": -3})
    assert result["count"] == 1 and result["truncated"] is True


# ---- domains ----

@pytest.mark.unit
def test_list_domains(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    names = [f"domain-horey-{index}" for index in range(7)]
    aws.add("opensearch", "list_domain_names", {"DomainNames": [{"DomainName": name, "EngineType": "OpenSearch"}
                                                                for name in reversed(names + ["search-other"])]},
            expected_params={"EngineType": "OpenSearch"})
    aws.add("opensearch", "describe_domains", {"DomainStatusList": [domain_status(DomainName=name)
                                                                    for name in names[:5]]},
            expected_params={"DomainNames": names[:5]})
    aws.add("opensearch", "describe_domains", {"DomainStatusList": [domain_status(DomainName=names[5])]},
            expected_params={"DomainNames": names[5:6]})
    result = call(mcp_server, "opensearch_list_domains", {"name_contains": "DOMAIN-HOREY", "engine_type": "opensearch",
                                                          "limit": 6})
    assert result["count"] == 6 and result["truncated"] is True and result["region"] == "us-east-1"
    domain = result["items"][0]
    assert [item["domain_name"] for item in result["items"]] == names[:6]
    assert domain["cluster_config"] == {"instance_type": "r6g.large.search", "instance_count": 3,
                                        "dedicated_master_enabled": True, "dedicated_master_type": "m6g.large.search",
                                        "dedicated_master_count": 3, "zone_awareness_enabled": True,
                                        "zone_awareness_config": {"availability_zone_count": 3},
                                        "warm_enabled": False, "cold_storage_options": {"enabled": False}}
    assert domain["service_software_options"]["update_status"] == "COMPLETED"
    assert domain["service_software_options"]["automated_update_date"] == iso(NOW)
    assert domain["domain_processing_status"] == "Active" and domain["upgrade_processing"] is False
    assert domain["endpoint"] == "search-domain-horey.us-east-1.es.amazonaws.com"
    assert "access_policies" not in domain and "ebs_options" not in domain


@pytest.mark.unit
def test_list_domains_invalid_engine_type(mcp_server: MCPServer) -> None:
    assert "engine_type must be one of OpenSearch, Elasticsearch" in call_error(
        mcp_server, "opensearch_list_domains", {"engine_type": "solr"})


@pytest.mark.unit
def test_describe_domain_passes_policies_and_options_and_redacts_modifying_values(aws: StubbedAWS,
                                                                                    mcp_server: MCPServer) -> None:
    modifying = [{"Name": "AdvancedSecurityOptions", "ActiveValue": json.dumps({"Enabled": False}),
                  "PendingValue": json.dumps({"Enabled": True, "MasterUserOptions": {
                      "MasterUserName": "user-horey", "MasterUserPassword": "password-value-horey"}}),
                  "ValueType": "STRINGIFIED_JSON"},
                 {"Name": "ClusterConfig.InstanceType", "ActiveValue": "r6g.large.search",
                  "PendingValue": "r6g.xlarge.search", "ValueType": "PLAIN_TEXT"}]
    aws.add("opensearch", "describe_domain", {"DomainStatus": domain_status(
        ModifyingProperties=modifying, Processing=True, DomainProcessingStatus="Modifying")},
            expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_describe_domain", {"domain_name": DOMAIN})
    assert result["access_policies"] == ACCESS_POLICIES
    assert result["advanced_options"] == ADVANCED_OPTIONS
    assert result["advanced_security_options"] == {"enabled": True, "internal_user_database_enabled": True,
                                                   "anonymous_auth_enabled": False}
    assert result["domain_processing_status"] == "Modifying" and result["processing"] is True
    assert result["off_peak_window_options"]["off_peak_window"]["window_start_time"] == {"hours": 2, "minutes": 0}
    security, instance_type = result["modifying_properties"]
    assert security["active_value"] == json.dumps({"Enabled": False})
    assert json.loads(security["pending_value"])["MasterUserOptions"] == {"MasterUserName": "user-horey",
                                                                          "MasterUserPassword": "***redacted***"}
    assert instance_type == {"name": "ClusterConfig.InstanceType", "active_value": "r6g.large.search",
                             "pending_value": "r6g.xlarge.search", "value_type": "PLAIN_TEXT"}
    assert "password-value-horey" not in json.dumps(result)


@pytest.mark.unit
def test_describe_domain_response_has_no_master_password() -> None:
    client = boto3.client("opensearch", region_name="us-east-1", aws_access_key_id="testing",
                          aws_secret_access_key="testing")
    status_shape = client.meta.service_model.operation_model("DescribeDomain").output_shape.members["DomainStatus"]
    security_shape = status_shape.members["AdvancedSecurityOptions"]
    assert "MasterUserOptions" not in security_shape.members
    assert not [name for name in security_shape.members if "password" in name.lower()]


@pytest.mark.unit
def test_describe_domain_config(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    def option_status(days: int, state: str = "Active") -> dict[str, Any]:
        return {"CreationDate": NOW - datetime.timedelta(days=300), "UpdateDate": NOW - datetime.timedelta(days=days),
                "UpdateVersion": 7, "State": state, "PendingDeletion": False}

    config = {"EngineVersion": {"Options": "OpenSearch_2.11", "Status": option_status(10)},
              "ClusterConfig": {"Options": {"InstanceType": "r6g.large.search", "InstanceCount": 3},
                                "Status": option_status(1, "Processing")},
              "AccessPolicies": {"Options": ACCESS_POLICIES, "Status": option_status(30)},
              "AdvancedOptions": {"Options": dict(ADVANCED_OPTIONS), "Status": option_status(20)},
              "ChangeProgressDetails": {"ChangeId": CHANGE_ID, "InitiatedBy": "CUSTOMER",
                                        "ConfigChangeStatus": "ApplyingChanges"}}
    aws.add("opensearch", "describe_domain_config", {"DomainConfig": config}, expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_describe_domain_config", {"domain_name": DOMAIN, "summary": False})
    assert result["domain_config"]["cluster_config"] == {
        "options": {"instance_type": "r6g.large.search", "instance_count": 3},
        "status": {"creation_date": iso(NOW - datetime.timedelta(days=300)),
                   "update_date": iso(NOW - datetime.timedelta(days=1)), "update_version": 7, "state": "Processing",
                   "pending_deletion": False}}
    assert result["domain_config"]["engine_version"]["options"] == "OpenSearch_2.11"
    assert result["domain_config"]["access_policies"]["options"] == ACCESS_POLICIES
    assert result["domain_config"]["advanced_options"]["options"] == ADVANCED_OPTIONS
    assert result["domain_config"]["change_progress_details"]["change_id"] == CHANGE_ID
    assert [option["option"] for option in result["recently_updated"]] == ["cluster_config", "engine_version",
                                                                          "advanced_options", "access_policies"]
    assert result["recently_updated"][0]["state"] == "Processing"


@pytest.mark.unit
def test_describe_domain_health(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("opensearch", "describe_domain_health", {
        "DomainState": "Active", "ClusterHealth": "Yellow", "DataNodeCount": "3", "MasterEligibleNodeCount": "3",
        "MasterNode": "Available", "TotalShards": "40", "TotalUnAssignedShards": "2",
        "EnvironmentInformation": [{"AvailabilityZoneInformation": [
            {"AvailabilityZoneName": "us-east-1a", "ZoneStatus": "Active", "ConfiguredDataNodeCount": "1",
             "AvailableDataNodeCount": "1", "TotalShards": "14", "TotalUnAssignedShards": "1"}]}]},
            expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_describe_domain_health", {"domain_name": DOMAIN})
    assert result["cluster_health"] == "Yellow" and result["total_un_assigned_shards"] == "2"
    assert result["environment_information"][0]["availability_zone_information"][0]["zone_status"] == "Active"


@pytest.mark.unit
def test_describe_domain_nodes(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    def node(index: int, node_type: str, zone: str) -> dict[str, Any]:
        return {"NodeId": f"node-id-horey-{index}", "NodeType": node_type, "AvailabilityZone": zone,
                "InstanceType": "r6g.large.search", "NodeStatus": "Active", "StorageType": "EBS",
                "StorageVolumeType": "gp3", "StorageSize": "100"}

    zones = ["us-east-1a", "us-east-1b", "us-east-1c"]
    nodes = [node(index, "Data", zones[index % 3]) for index in range(6)] + \
            [node(6 + index, "Master", zones[index]) for index in range(3)]
    aws.add("opensearch", "describe_domain_nodes", {"DomainNodesStatusList": nodes},
            expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_describe_domain_nodes", {"domain_name": DOMAIN, "limit": 4})
    assert result["count"] == 4 and result["truncated"] is True
    assert result["items"][0] == {"node_id": "node-id-horey-0", "node_type": "Data", "availability_zone": "us-east-1a",
                                  "instance_type": "r6g.large.search", "node_status": "Active", "storage_type": "EBS",
                                  "storage_volume_type": "gp3", "storage_size": "100"}
    assert result["node_counts"] == {"total": 9, "node_type": {"data": 6, "master": 3}, "node_status": {"active": 9},
                                     "availability_zone": {"us-east-1a": 3, "us-east-1b": 3, "us-east-1c": 3}}


# ---- change progress ----

@pytest.mark.unit
def test_change_progress_completed(aws: StubbedAWS, mcp_server: MCPServer, frozen_now: datetime.datetime) -> None:
    del frozen_now
    aws.add("opensearch", "describe_domain_change_progress", {"ChangeProgressStatus": change_progress(
        "COMPLETED", START, START + LAST_STAGE, blue_green_stages(START))},
            expected_params={"DomainName": DOMAIN, "ChangeId": CHANGE_ID})
    result = call(mcp_server, "opensearch_get_change_progress", {"domain_name": DOMAIN, "change_id": CHANGE_ID})
    assert result["status"] == "COMPLETED" and result["initiated_by"] == "CUSTOMER"
    assert result["start_time"] == iso(START) and result["end_time"] == iso(START + LAST_STAGE)
    assert result["duration_seconds"] == 4985 and result["duration_human"] == "1h 23m 05s"
    assert result["in_progress"] is False and result["reason"] is None and result["blue_green"] is True
    timeline = result["stage_timeline"]
    assert [stage["name"] for stage in timeline] == ["Validation", "Creating a new environment",
                                                     "Copying shards to new nodes", "Deleting older resources"]
    assert [stage["elapsed_from_start_seconds"] for stage in timeline] == [60, 300, 3000, 4985]
    assert [stage["seconds_since_previous_stage"] for stage in timeline] == [60, 240, 2700, 1985]
    assert all(stage["approximate"] is True for stage in timeline)
    assert result["change_progress_stages"][0]["name"] == "Deleting older resources"


@pytest.mark.unit
def test_change_progress_in_progress(aws: StubbedAWS, mcp_server: MCPServer, frozen_now: datetime.datetime) -> None:
    stages = [{"Name": "Validation", "Status": "COMPLETED", "LastUpdated": START + datetime.timedelta(minutes=1)},
              {"Name": "Deleting older resources", "Status": "PENDING"},
              {"Name": "Copying shards to new nodes", "Status": "PROCESSING",
               "LastUpdated": START + datetime.timedelta(minutes=30)}]
    aws.add("opensearch", "describe_domain_change_progress", {"ChangeProgressStatus": change_progress(
        "PROCESSING", START, START + datetime.timedelta(minutes=30), stages)}, expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_get_change_progress", {"domain_name": DOMAIN})
    assert result["in_progress"] is True and result["end_time"] == iso(frozen_now)
    assert result["duration_seconds"] == 7200 and result["duration_human"] == "2h 00m 00s"
    timeline = result["stage_timeline"]
    assert [stage["name"] for stage in timeline] == ["Validation", "Copying shards to new nodes",
                                                     "Deleting older resources"]
    assert timeline[1]["seconds_since_previous_stage"] == 1740
    assert timeline[2]["elapsed_from_start_seconds"] is None and timeline[2]["approximate"] is True


@pytest.mark.unit
def test_change_progress_failed_dynamic_update(aws: StubbedAWS, mcp_server: MCPServer,
                                               frozen_now: datetime.datetime) -> None:
    del frozen_now
    stages = [{"Name": "Validation", "Status": "COMPLETED", "LastUpdated": START + datetime.timedelta(minutes=2)},
              {"Name": "Applying dynamic update", "Status": "FAILED",
               "LastUpdated": START + datetime.timedelta(minutes=10)}]
    aws.add("opensearch", "describe_domain_change_progress", {"ChangeProgressStatus": change_progress(
        "FAILED", START, START + datetime.timedelta(minutes=10), stages)}, expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_get_change_progress", {"domain_name": DOMAIN})
    assert result["status"] == "FAILED" and result["in_progress"] is False
    assert result["duration_seconds"] == 600 and result["duration_human"] == "10m 00s"
    assert result["blue_green"] is False


@pytest.mark.unit
def test_change_progress_without_stages(aws: StubbedAWS, mcp_server: MCPServer, frozen_now: datetime.datetime) -> None:
    del frozen_now
    aws.add("opensearch", "describe_domain_change_progress", {"ChangeProgressStatus": change_progress(
        "COMPLETED", START, START + datetime.timedelta(seconds=42), [])}, expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_get_change_progress", {"domain_name": DOMAIN})
    assert result["duration_seconds"] == 42 and result["duration_human"] == "42s"
    assert result["stage_timeline"] == [] and result["blue_green"] is None

    aws.add("opensearch", "describe_domain_change_progress", {}, expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_get_change_progress", {"domain_name": DOMAIN})
    assert result["change_id"] is None and result["duration_seconds"] is None
    assert result["reason"] == "AWS returned no change progress"


# ---- upgrades ----

@pytest.mark.unit
def test_upgrade_history_end_time_unknown_unless_running(aws: StubbedAWS, mcp_server: MCPServer,
                                                         frozen_now: datetime.datetime) -> None:
    steps = [{"UpgradeStep": step, "UpgradeStepStatus": "SUCCEEDED", "Issues": [], "ProgressPercent": 100.0}
             for step in ("PRE_UPGRADE_CHECK", "SNAPSHOT", "UPGRADE")]
    finished = {"UpgradeName": "upgrade-horey-1", "StartTimestamp": NOW - datetime.timedelta(days=10),
                "UpgradeStatus": "SUCCEEDED", "StepsList": steps}
    running = {"UpgradeName": "upgrade-horey-2", "StartTimestamp": NOW - datetime.timedelta(minutes=45),
               "UpgradeStatus": "IN_PROGRESS", "StepsList": [
                   steps[0], {"UpgradeStep": "SNAPSHOT", "UpgradeStepStatus": "IN_PROGRESS", "ProgressPercent": 40.0}]}
    aws.add("opensearch", "get_upgrade_history", {"UpgradeHistories": [finished, running]},
            expected_params={"DomainName": DOMAIN})
    aws.add("opensearch", "get_upgrade_status", {"UpgradeStep": "SNAPSHOT", "StepStatus": "IN_PROGRESS",
                                                 "UpgradeName": "upgrade-horey-2"},
            expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_get_upgrade_history", {"domain_name": DOMAIN})
    newest, oldest = result["items"]
    assert newest["upgrade_name"] == "upgrade-horey-2" and newest["in_progress"] is True
    assert newest["duration_seconds"] == 2700 and newest["end_time"] == iso(frozen_now)
    assert oldest["duration_seconds"] is None and oldest["duration_human"] is None and oldest["end_time"] is None
    assert oldest["reason"] == OpenSearchInspectionAPI.NO_UPGRADE_END_REASON and oldest["in_progress"] is False
    assert oldest["start_time"] == oldest["start_timestamp"] == iso(NOW - datetime.timedelta(days=10))
    assert oldest["steps_list"][2] == {"upgrade_step": "UPGRADE", "upgrade_step_status": "SUCCEEDED", "issues": [],
                                       "progress_percent": 100.0}
    assert result["current_upgrade_status"] == {"upgrade_step": "SNAPSHOT", "step_status": "IN_PROGRESS",
                                                "upgrade_name": "upgrade-horey-2"}


@pytest.mark.unit
def test_upgrade_history_without_upgrade_status(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("opensearch", "get_upgrade_history", {"UpgradeHistories": []}, expected_params={"DomainName": DOMAIN})
    aws.error("opensearch", "get_upgrade_status", "ResourceNotFoundException", "No upgrade found", 409)
    result = call(mcp_server, "opensearch_get_upgrade_history", {"domain_name": DOMAIN})
    assert result["count"] == 0 and result["current_upgrade_status"] is None


# ---- update durations ----

@pytest.mark.unit
def test_update_durations_joins_cloudtrail_to_change_progress(aws: StubbedAWS, mcp_server: MCPServer,
                                                              real_now: datetime.datetime) -> None:
    called = real_now - datetime.timedelta(hours=3)
    start = called + datetime.timedelta(seconds=2)
    events = [cloudtrail_event("event-id-horey-4", "UpdateDomainConfig", called + datetime.timedelta(minutes=30),
                               request={"clusterConfig": {}}, error_code="AccessDeniedException"),
              cloudtrail_event("event-id-horey-3", "UpdateDomainConfig", called + datetime.timedelta(minutes=20),
                               request={"dryRun": True, "clusterConfig": {}}),
              cloudtrail_event("event-id-horey-2", "UpdateDomainConfig", called + datetime.timedelta(minutes=10),
                               response=update_response(CHANGE_ID_2), domain_name=OTHER_DOMAIN),
              cloudtrail_event("event-id-horey-1", "UpdateDomainConfig", called,
                               request={"clusterConfig": {"instanceType": "r6g.xlarge.search"},
                                        "ebsOptions": {"volumeSize": 200}},
                               response=update_response(CHANGE_ID))]
    latest = {"ChangeId": CHANGE_ID, "ConfigChangeStatus": "Completed", "InitiatedBy": "CUSTOMER", "StartTime": start,
              "LastUpdatedTime": start + LAST_STAGE}
    add_update_durations(aws, domain_status(ChangeProgressDetails=latest), events, progresses=[
        change_progress("COMPLETED", start, start + LAST_STAGE, blue_green_stages(start))])
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN})
    assert result["count"] == 1 and result["truncated"] is False and result["region"] == "us-east-1"
    assert result["window"] == {"start_time": iso(real_now - datetime.timedelta(days=30)), "end_time": iso(real_now)}
    assert result["cloudtrail_window"] == result["window"] and result["cloudtrail_window_clamped"] is False
    assert result["notes"] == [] and result["domain_processing_status"] == "Active"
    assert result["items"][0] == {
        "change_id": CHANGE_ID, "source": "cloudtrail", "sources": ["cloudtrail", "describe_domain"],
        "matched_by_time": False, "event_name": "UpdateDomainConfig", "initiated_by": "CUSTOMER",
        "principal": PRINCIPAL, "requested_properties": ["clusterConfig", "ebsOptions"], "target_version": None,
        "status": "COMPLETED", "start_time": iso(start), "end_time": iso(start + LAST_STAGE),
        "duration_seconds": 4985, "duration_human": "1h 23m 05s", "in_progress": False, "reason": None,
        "config_change_status": "Completed", "blue_green": True, "completed_properties": ["ClusterConfig"],
        "pending_properties": [], "event_time": iso(called), "event_id": "event-id-horey-1", "upgrade": None}
    assert result["skipped_events"] == [
        {"event_name": "UpdateDomainConfig", "event_time": iso(called + datetime.timedelta(minutes=30)),
         "event_id": "event-id-horey-4", "principal": PRINCIPAL,
         "reason": "The call failed: AccessDeniedException: User: role-horey is not authorized"},
        {"event_name": "UpdateDomainConfig", "event_time": iso(called + datetime.timedelta(minutes=20)),
         "event_id": "event-id-horey-3", "principal": PRINCIPAL, "reason": "Dry run: nothing was changed"}]
    assert ACCESS_KEY_ID not in json.dumps(result)


@pytest.mark.unit
def test_update_durations_event_without_change_id(aws: StubbedAWS, mcp_server: MCPServer,
                                                  real_now: datetime.datetime) -> None:
    called = real_now - datetime.timedelta(days=2)
    add_update_durations(aws, events=[cloudtrail_event(
        "event-id-horey-1", "StartServiceSoftwareUpdate", called, request={"scheduleAt": "NOW"},
        response={"serviceSoftwareOptions": {"updateStatus": "PENDING_UPDATE"}})])
    item = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN})["items"][0]
    assert item["change_id"] is None and item["event_name"] == "StartServiceSoftwareUpdate"
    assert item["start_time"] == iso(called) and item["end_time"] is None and item["status"] is None
    assert item["duration_seconds"] is None and item["duration_human"] is None and item["in_progress"] is None
    assert item["reason"] == "no change id in CloudTrail event"
    assert item["requested_properties"] == ["scheduleAt"] and item["source"] == "cloudtrail"


@pytest.mark.unit
def test_update_durations_service_initiated_change(aws: StubbedAWS, mcp_server: MCPServer,
                                                   real_now: datetime.datetime) -> None:
    start = real_now - datetime.timedelta(hours=1)
    latest = {"ChangeId": CHANGE_ID_2, "ConfigChangeStatus": "ApplyingChanges", "InitiatedBy": "SERVICE",
              "StartTime": start, "LastUpdatedTime": start + datetime.timedelta(minutes=10)}
    domain = domain_status(ChangeProgressDetails=latest, Processing=True, DomainProcessingStatus="UpdatingServiceSoftware")
    add_update_durations(aws, domain, progresses=[change_progress(
        "PROCESSING", start, start + datetime.timedelta(minutes=10), blue_green_stages(start)[1:2],
        change_id=CHANGE_ID_2, initiated_by="SERVICE")])
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN})
    item = result["items"][0]
    assert item["change_id"] == CHANGE_ID_2 and item["initiated_by"] == "SERVICE"
    assert item["source"] == "describe_domain" and item["event_name"] is None and item["principal"] is None
    assert item["in_progress"] is True and item["status"] == "PROCESSING"
    assert item["duration_seconds"] == 3600 and item["duration_human"] == "1h 00m 00s"
    assert item["end_time"] == iso(real_now) and item["blue_green"] is False
    assert result["domain_processing_status"] == "UpdatingServiceSoftware" and result["processing"] is True

    # Dropped before its change progress is read.
    add_update_durations(aws, domain)
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN,
                                                                  "include_service_initiated": False})
    assert result["count"] == 0


@pytest.mark.unit
def test_update_durations_one_item_per_change_id(aws: StubbedAWS, mcp_server: MCPServer,
                                                 real_now: datetime.datetime) -> None:
    called = real_now - datetime.timedelta(hours=2)
    events = [cloudtrail_event("event-id-horey-2", "UpdateDomainConfig", called + datetime.timedelta(minutes=2),
                               request={"accessPolicies": "{}"}, response=update_response(CHANGE_ID)),
              cloudtrail_event("event-id-horey-1", "UpdateDomainConfig", called, request={"clusterConfig": {}},
                               response=update_response(CHANGE_ID))]
    add_update_durations(aws, events=events, progresses=[
        change_progress("COMPLETED", called, called + datetime.timedelta(minutes=40), [])])
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN})
    assert result["count"] == 1
    assert result["items"][0]["event_id"] == "event-id-horey-1"
    assert result["items"][0]["requested_properties"] == ["clusterConfig"]


@pytest.mark.unit
def test_update_durations_merges_the_records_of_one_update_by_time(aws: StubbedAWS, mcp_server: MCPServer,
                                                                   real_now: datetime.datetime) -> None:
    upgrade_called = real_now - datetime.timedelta(days=5)
    software_called = real_now - datetime.timedelta(days=1)
    software_start = software_called + datetime.timedelta(seconds=30)
    upgrade_start = upgrade_called + datetime.timedelta(seconds=5)
    events = [cloudtrail_event("event-id-horey-2", "StartServiceSoftwareUpdate", software_called,
                               response={"serviceSoftwareOptions": {"updateStatus": "PENDING_UPDATE"}}),
              cloudtrail_event("event-id-horey-1", "UpgradeDomain", upgrade_called,
                               request={"targetVersion": "OpenSearch_2.13", "performCheckOnly": False},
                               response={"domainName": DOMAIN, "targetVersion": "OpenSearch_2.13",
                                         "changeProgressDetails": {"changeId": CHANGE_ID}})]
    latest = {"ChangeId": CHANGE_ID_2, "InitiatedBy": "CUSTOMER", "StartTime": software_start,
              "ConfigChangeStatus": "Completed", "LastUpdatedTime": software_start + datetime.timedelta(minutes=25)}
    upgrades = [{"UpgradeName": "upgrade-horey-2", "StartTimestamp": upgrade_called + datetime.timedelta(seconds=20),
                 "UpgradeStatus": "SUCCEEDED", "StepsList": []},
                {"UpgradeName": "upgrade-horey-1", "StartTimestamp": real_now - datetime.timedelta(days=20),
                 "UpgradeStatus": "SUCCEEDED", "StepsList": []}]
    add_update_durations(aws, domain_status(ChangeProgressDetails=latest), events, upgrades, progresses=[
        change_progress("COMPLETED", software_start, software_start + datetime.timedelta(minutes=25), [],
                        change_id=CHANGE_ID_2),
        change_progress("COMPLETED", upgrade_start, upgrade_start + datetime.timedelta(hours=2), [])])
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN})
    software, upgrade, old_upgrade = result["items"]
    assert software["change_id"] == CHANGE_ID_2 and software["event_name"] == "StartServiceSoftwareUpdate"
    assert software["matched_by_time"] is True and software["sources"] == ["cloudtrail", "describe_domain"]
    assert software["principal"] == PRINCIPAL and software["duration_seconds"] == 1500
    assert upgrade["change_id"] == CHANGE_ID and upgrade["target_version"] == "OpenSearch_2.13"
    assert upgrade["matched_by_time"] is True and upgrade["sources"] == ["cloudtrail", "upgrade_history"]
    assert upgrade["upgrade"]["upgrade_name"] == "upgrade-horey-2" and upgrade["duration_human"] == "2h 00m 00s"
    assert old_upgrade["source"] == "upgrade_history" and old_upgrade["upgrade"]["upgrade_name"] == "upgrade-horey-1"
    assert old_upgrade["duration_seconds"] is None
    assert old_upgrade["reason"] == OpenSearchInspectionAPI.NO_UPGRADE_END_REASON


@pytest.mark.unit
def test_update_durations_clamps_the_cloudtrail_window(aws: StubbedAWS, mcp_server: MCPServer,
                                                       real_now: datetime.datetime) -> None:
    add_update_durations(aws, upgrades=[{"UpgradeName": "upgrade-horey-1", "UpgradeStatus": "SUCCEEDED",
                                         "StartTimestamp": real_now - datetime.timedelta(days=100), "StepsList": []}])
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN, "start_time": "120d"})
    assert result["cloudtrail_window_clamped"] is True
    assert result["window"] == {"start_time": iso(real_now - datetime.timedelta(days=120)), "end_time": iso(real_now)}
    assert result["cloudtrail_window"] == {"start_time": iso(real_now - datetime.timedelta(days=90)),
                                           "end_time": iso(real_now)}
    assert "90 days" in result["notes"][0]
    assert [item["source"] for item in result["items"]] == ["upgrade_history"]


@pytest.mark.unit
def test_update_durations_window_older_than_cloudtrail_keeps(aws: StubbedAWS, mcp_server: MCPServer,
                                                             real_now: datetime.datetime) -> None:
    del real_now
    aws.add("opensearch", "describe_domain", {"DomainStatus": domain_status()}, expected_params={"DomainName": DOMAIN})
    aws.add("opensearch", "get_upgrade_history", {"UpgradeHistories": []}, expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN, "start_time": "200d",
                                                                  "end_time": "100d"})
    assert result["cloudtrail_window"] is None and result["cloudtrail_window_clamped"] is True
    assert result["count"] == 0


@pytest.mark.unit
def test_update_durations_limit(aws: StubbedAWS, mcp_server: MCPServer, real_now: datetime.datetime) -> None:
    called = real_now - datetime.timedelta(hours=5)
    events = [cloudtrail_event("event-id-horey-2", "UpdateDomainConfig", called + datetime.timedelta(hours=1),
                               response=update_response(CHANGE_ID_2)),
              cloudtrail_event("event-id-horey-1", "UpdateDomainConfig", called, response=update_response(CHANGE_ID))]
    add_update_durations(aws, events=events, progresses=[change_progress(
        "COMPLETED", called + datetime.timedelta(hours=1), called + datetime.timedelta(hours=2), [],
        change_id=CHANGE_ID_2)])
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN, "limit": 1})
    assert result["count"] == 1 and result["truncated"] is True and result["items"][0]["change_id"] == CHANGE_ID_2


@pytest.mark.unit
def test_update_durations_change_progress_not_found(aws: StubbedAWS, mcp_server: MCPServer,
                                                    real_now: datetime.datetime) -> None:
    called = real_now - datetime.timedelta(days=60)
    add_update_durations(aws, events=[cloudtrail_event("event-id-horey-1", "UpdateDomainConfig", called,
                                                       response=update_response(CHANGE_ID))])
    aws.error("opensearch", "describe_domain_change_progress", "ResourceNotFoundException", "Change not found", 409)
    item = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN,
                                                                "start_time": "75d"})["items"][0]
    assert item["change_id"] == CHANGE_ID and item["duration_seconds"] is None and item["start_time"] == iso(called)
    assert item["reason"].startswith("DescribeDomainChangeProgress failed: ResourceNotFoundException (not_found)")


@pytest.mark.unit
def test_update_durations_invalid_window(mcp_server: MCPServer) -> None:
    assert "must be before end_time" in call_error(mcp_server, "opensearch_get_update_durations", {
        "domain_name": DOMAIN, "start_time": "1d", "end_time": "2d"})


# ---- redaction ----

@pytest.mark.unit
def test_update_durations_redacts_principal_and_never_returns_request_values(aws: StubbedAWS, mcp_server: MCPServer,
                                                                             real_now: datetime.datetime) -> None:
    called = real_now - datetime.timedelta(hours=1)
    request = {"advancedSecurityOptions": {"masterUserOptions": {"masterUserName": "user-horey",
                                                                 "masterUserPassword": "password-value-horey"}},
               "accessPolicies": "token=token-value-horey"}
    principal = f"arn:aws:sts::{ACCOUNT_ID}:assumed-role/role-horey/{ACCESS_KEY_ID}"
    add_update_durations(aws, events=[cloudtrail_event("event-id-horey-1", "UpdateDomainConfig", called, request=request,
                                                       response=update_response(CHANGE_ID), principal=principal)],
                         progresses=[change_progress("COMPLETED", called, called + datetime.timedelta(minutes=5), [])])
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN})
    item = result["items"][0]
    assert item["requested_properties"] == ["accessPolicies", "advancedSecurityOptions"]
    assert item["principal"] == f"arn:aws:sts::{ACCOUNT_ID}:assumed-role/role-horey/***redacted***"
    dumped = json.dumps(result)
    for secret in ["password-value-horey", "token-value-horey", ACCESS_KEY_ID]:
        assert secret not in dumped


# ---- region ----

@pytest.mark.unit
def test_region_override(aws: StubbedAWS, mcp_server: MCPServer, real_now: datetime.datetime) -> None:
    del real_now
    aws.add("opensearch", "describe_domain", {"DomainStatus": domain_status()}, expected_params={"DomainName": DOMAIN})
    call(mcp_server, "opensearch_describe_domain", {"domain_name": DOMAIN, "region": OTHER_REGION})
    assert [region for service, region in aws.regions if service == "opensearch"] == [OTHER_REGION]

    aws.regions.clear()
    add_update_durations(aws)
    result = call(mcp_server, "opensearch_get_update_durations", {"domain_name": DOMAIN, "region": OTHER_REGION})
    assert result["region"] == OTHER_REGION
    assert set(aws.regions) == {("opensearch", OTHER_REGION), ("cloudtrail", OTHER_REGION)}


# ---- maintenance, scheduled actions, dry runs, versions ----

@pytest.mark.unit
def test_list_scheduled_actions(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    now_ms = int(NOW.timestamp() * 1000)
    aws.add("opensearch", "list_scheduled_actions", {"ScheduledActions": [
        {"Id": "action-id-horey-1", "Type": "SERVICE_SOFTWARE_UPDATE", "Severity": "HIGH",
         "ScheduledTime": now_ms - 86400000, "ScheduledBy": "SYSTEM", "Status": "COMPLETED", "Mandatory": True,
         "Cancellable": False, "Description": "description-horey"},
        {"Id": "action-id-horey-2", "Type": "JVM_HEAP_SIZE_TUNING", "Severity": "LOW",
         "ScheduledTime": now_ms + 86400000, "ScheduledBy": "SYSTEM", "Status": "PENDING_UPDATE"}]},
            expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_list_scheduled_actions", {"domain_name": DOMAIN})
    assert [item["id"] for item in result["items"]] == ["action-id-horey-2", "action-id-horey-1"]
    assert result["items"][0]["scheduled_time_iso"] == iso(NOW + datetime.timedelta(days=1))
    assert result["items"][1]["scheduled_time"] == now_ms - 86400000


@pytest.mark.unit
def test_list_domain_maintenances(aws: StubbedAWS, mcp_server: MCPServer, frozen_now: datetime.datetime) -> None:
    del frozen_now
    created = NOW - datetime.timedelta(hours=3)
    aws.add("opensearch", "list_domain_maintenances", {"DomainMaintenances": [
        {"MaintenanceId": "maintenance-id-horey-1", "DomainName": DOMAIN, "Action": "REBOOT_NODE",
         "NodeId": "node-id-horey-1", "Status": "COMPLETED", "CreatedAt": created,
         "UpdatedAt": created + datetime.timedelta(minutes=7, seconds=5)},
        {"MaintenanceId": "maintenance-id-horey-2", "DomainName": DOMAIN, "Action": "REBOOT_NODE",
         "NodeId": "node-id-horey-2", "Status": "IN_PROGRESS", "CreatedAt": NOW - datetime.timedelta(minutes=10),
         "UpdatedAt": NOW - datetime.timedelta(minutes=9)}]},
            expected_params={"DomainName": DOMAIN, "Action": "REBOOT_NODE"})
    result = call(mcp_server, "opensearch_list_domain_maintenances", {"domain_name": DOMAIN, "action": "reboot_node"})
    running, finished = result["items"]
    assert running["maintenance_id"] == "maintenance-id-horey-2" and running["in_progress"] is True
    assert running["duration_seconds"] == 600 and running["end_time"] == iso(NOW)
    assert finished["in_progress"] is False and finished["duration_human"] == "7m 05s"
    assert "status must be one of" in call_error(mcp_server, "opensearch_list_domain_maintenances",
                                                 {"domain_name": DOMAIN, "status": "done"})


@pytest.mark.unit
def test_get_domain_maintenance_status(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("opensearch", "get_domain_maintenance_status", {
        "Status": "FAILED", "StatusMessage": "message-horey", "NodeId": "node-id-horey-1", "Action": "REBOOT_NODE",
        "CreatedAt": NOW - datetime.timedelta(hours=1), "UpdatedAt": NOW - datetime.timedelta(minutes=30)},
            expected_params={"DomainName": DOMAIN, "MaintenanceId": "maintenance-id-horey-1"})
    result = call(mcp_server, "opensearch_get_domain_maintenance_status", {"domain_name": DOMAIN,
                                                                           "maintenance_id": "maintenance-id-horey-1"})
    assert result["maintenance_id"] == "maintenance-id-horey-1" and result["status"] == "FAILED"
    assert result["duration_seconds"] == 1800 and result["in_progress"] is False


@pytest.mark.unit
def test_get_dry_run_progress(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    modifying = [{"Name": "AdvancedSecurityOptions", "PendingValue": json.dumps(
        {"MasterUserOptions": {"MasterUserPassword": "password-value-horey"}}), "ValueType": "STRINGIFIED_JSON"}]
    aws.add("opensearch", "describe_dry_run_progress", {
        "DryRunProgressStatus": {"DryRunId": DRY_RUN_ID, "DryRunStatus": "succeeded",
                                 "CreationDate": "2026-12-16T09:00:00Z", "UpdateDate": "2026-12-16T09:01:00Z"},
        "DryRunConfig": domain_status(ModifyingProperties=modifying),
        "DryRunResults": {"DeploymentType": "Blue/Green", "Message": "message-horey"}},
            expected_params={"DomainName": DOMAIN, "DryRunId": DRY_RUN_ID, "LoadDryRunConfig": True})
    result = call(mcp_server, "opensearch_get_dry_run_progress", {"domain_name": DOMAIN, "dry_run_id": DRY_RUN_ID,
                                                                  "load_dry_run_config": True})
    assert result["blue_green"] is True and result["dry_run_results"]["deployment_type"] == "Blue/Green"
    assert result["dry_run_config"]["domain_name"] == DOMAIN and "password-value-horey" not in json.dumps(result)

    aws.add("opensearch", "describe_dry_run_progress", {"DryRunResults": {"DeploymentType": "Undetermined"}},
            expected_params={"DomainName": DOMAIN})
    assert call(mcp_server, "opensearch_get_dry_run_progress", {"domain_name": DOMAIN})["blue_green"] is None


@pytest.mark.unit
def test_get_compatible_versions(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("opensearch", "get_compatible_versions", {"CompatibleVersions": [
        {"SourceVersion": "OpenSearch_2.11", "TargetVersions": ["OpenSearch_2.13", "OpenSearch_2.15"]}]},
            expected_params={"DomainName": DOMAIN})
    assert call(mcp_server, "opensearch_get_compatible_versions", {"domain_name": DOMAIN}) == {"compatible_versions": [
        {"source_version": "OpenSearch_2.11", "target_versions": ["OpenSearch_2.13", "OpenSearch_2.15"]}]}
    aws.add("opensearch", "get_compatible_versions", {"CompatibleVersions": []}, expected_params={})
    assert call(mcp_server, "opensearch_get_compatible_versions")["compatible_versions"] == []


@pytest.mark.unit
def test_describe_domain_auto_tunes(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("opensearch", "describe_domain_auto_tunes", {"AutoTunes": [auto_tune(3), auto_tune(1)]},
            expected_params={"DomainName": DOMAIN})
    result = call(mcp_server, "opensearch_describe_domain_auto_tunes", {"domain_name": DOMAIN})
    assert [item["auto_tune_details"]["scheduled_auto_tune_details"]["date"] for item in result["items"]] == [
        iso(NOW - datetime.timedelta(days=1)), iso(NOW - datetime.timedelta(days=3))]


# ---- CloudWatch AWS/ES metrics ----

@pytest.mark.unit
def test_cloudwatch_get_metric_data_aws_es_dimensions(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    start = NOW - datetime.timedelta(hours=1)
    dimensions = {"DomainName": DOMAIN, "ClientId": ACCOUNT_ID}
    aws.add("cloudwatch", "get_metric_data", {"MetricDataResults": [
        {"Id": "m1", "Label": "ClusterStatus.red", "StatusCode": "Complete", "Timestamps": [start], "Values": [0.0]}]},
            expected_params={"MetricDataQueries": [{"Id": "m1", "ReturnData": True, "MetricStat": {
                "Metric": {"Namespace": "AWS/ES", "MetricName": "ClusterStatus.red",
                           "Dimensions": [{"Name": "DomainName", "Value": DOMAIN},
                                          {"Name": "ClientId", "Value": ACCOUNT_ID}]},
                "Period": 60, "Stat": "Maximum"}}], "StartTime": start, "EndTime": NOW,
                "ScanBy": "TimestampAscending", "MaxDatapoints": 1440})
    result = call(mcp_server, "cloudwatch_get_metric_data", {
        "namespace": "AWS/ES", "metric_name": "ClusterStatus.red", "dimensions": dimensions, "stat": "Maximum",
        "period": 60, "start_time": iso(start), "end_time": iso(NOW), "region": OTHER_REGION})
    assert result["dimensions"] == dimensions
    assert result["datapoints"] == [{"timestamp": iso(start), "value": 0.0}]
    assert [region for service, region in aws.regions if service == "cloudwatch"] == [OTHER_REGION]
    tool = next(tool for tool in asyncio.run(mcp_server.list_tools())
                if tool.name == "infrastructure_api_cloudwatch_get_metric_data")
    assert "AWS/ES" in tool.description and "ClientId" in tool.description


# ---- IAM policy and registration ----

@pytest.mark.unit
def test_iam_policy_has_only_the_opensearch_read_actions() -> None:
    policy = get_read_only_iam_policy()
    actions = {action for statement in policy["Statement"] for action in statement["Action"]}
    assert sorted(action for action in actions if action.startswith("es:")) == OPENSEARCH_ACTIONS
    assert all(action.split(":")[1].startswith(("Describe", "List", "Get")) for action in OPENSEARCH_ACTIONS)
    assert set(DATA_PLANE_ACTIONS) <= set(FORBIDDEN_IAM_ACTIONS)
    assert not actions & set(FORBIDDEN_IAM_ACTIONS)
    assert "cloudtrail:LookupEvents" in actions
    assert json.loads(POLICY_FILE_PATH.read_text()) == policy, \
        "Regenerate: python -m horey.infrastructure_api.inspection_apis > docs/aws_read_only_inspection_policy.json"


@pytest.mark.unit
def test_iam_policy_refuses_opensearch_data_plane_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(OpenSearchInspectionAPI, "AWS_OPERATIONS", {"opensearch": {
        **OpenSearchInspectionAPI.AWS_OPERATIONS["opensearch"], "describe_domain": "es:ESHttpGet"}})
    with pytest.raises(ValueError, match="Forbidden action es:ESHttpGet"):
        get_read_only_iam_policy()


@pytest.mark.unit
def test_opensearch_tools_registered_read_only(mcp_server: MCPServer) -> None:
    tools = {tool.name.removeprefix("infrastructure_api_"): tool for tool in asyncio.run(mcp_server.list_tools())}
    assert sorted(name for name in tools if name.startswith("opensearch_")) == sorted(OPENSEARCH_TOOLS)
    for name in OPENSEARCH_TOOLS:
        tool = tools[name]
        assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False, name
        properties = list(tool.input_schema["properties"])
        assert properties[-2:] == ["region", "configuration_name"], name
        assert "opensearch_api_" in tool.description or "OpenSearch" in tool.description, name
