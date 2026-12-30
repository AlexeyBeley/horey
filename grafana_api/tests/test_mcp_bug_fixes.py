"""
Testing the fixes of the bugs a live smoke test of the horey.grafana_api MCP tools found: rule level routing (B1),
CloudWatch Logs log group names (B2), saved variable values that are not options (B3), refIds whose frames have no rows
(B4), long variable value lists and error hints (B5), the rule uid of alert annotations (B6). Offline, through the
fixtures of test_mcp_debugging_tools.
"""

import copy
import json
from typing import Any

import pytest
from test_mcp_debugging_tools import (  # pylint: disable= unused-import
    ALERT_RULES_PATH,
    CLOUDWATCH_DATASOURCE,
    CW_RESOURCES,
    DATASOURCES,
    DATASOURCES_PATH,
    DS_QUERY,
    ECS_DASHBOARD,
    LOG_GROUP_ARNS,
    RECEIVERS_PATH,
    ROUTING_TREES,
    TIME_INTERVALS,
    TIME_SERIES,
    call,
    call_error,
    fixture_http,
    fixture_mcp_server,
    frame,
)
from mcp.server.mcpserver import MCPServer

from horey.grafana_api.mcp_formatting import summarize_evaluation, summarize_panel_data
from horey.snapshot_contract.output import MAX_OUTPUT_CHARACTERS

# pylint: disable= missing-function-docstring

FOLDERS_PATH = "/apis/folder.grafana.app/v1/namespaces/default/folders"
SIMPLIFIED_PATH = ["(contact point set on the rule: simplified routing)"]
STALE_WARNING = ("service: the saved value 'service-horey-stale' is not an option of the variable; used ['service-horey-1'] "
                 "(the first option) as Grafana does. Pass variables={'service': [...]} to choose, see get_variable_options")


def routing_rule(notification_settings: dict[str, Any] | None, labels: dict[str, str] | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {"title": "Rule Horey", "trigger": {"interval": "1m"}, "labels": labels or {"team": "horey"},
                            "expressions": {"A": {"source": True, "model": {"type": "math", "expression": "1 == 1",
                                                                            "datasource": {"type": "__expr__", "uid": "__expr__"}}}}}
    if notification_settings is not None:
        spec["notificationSettings"] = notification_settings
    return {"apiVersion": "rules.alerting.grafana.app/v1beta1", "kind": "AlertRule",
            "metadata": {"name": "rule-horey", "annotations": {"grafana.app/folder": "folder-horey"}}, "spec": spec}


def routing_http(http: dict[str, Any], rule: dict[str, Any] | None = None) -> None:
    http["get"]["/routingtrees"] = ROUTING_TREES
    http["get"]["/timeintervals"] = TIME_INTERVALS
    http["get"][f"{FOLDERS_PATH}/folder-horey"] = {"metadata": {"name": "folder-horey"}, "spec": {"title": "Folder Horey"}}
    if rule is not None:
        http["get"][f"{ALERT_RULES_PATH}/rule-horey"] = rule


# B1: rule level routing.

@pytest.mark.unit
def test_get_notification_policies_simplified_routing_with_settings(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http, routing_rule({"type": "SimplifiedRouting", "receiver": "contact-point-horey-direct", "groupBy": ["team", "alertname"],
                                     "repeatInterval": "1h", "muteTimeIntervals": ["mute-horey-weekend"]}))
    result = call(mcp_server, "get_notification_policies", rule_uid="rule-horey", labels={"instance": "instance-horey"})
    assert result["routing"] == "simplified"
    assert result["labels_used"] == {"team": "horey", "alertname": "Rule Horey", "grafana_folder": "Folder Horey", "instance": "instance-horey"}
    assert result["matched_routes"] == [{"path": SIMPLIFIED_PATH, "receiver": "contact-point-horey-direct",
                                         "group_by": ["grafana_folder", "alertname", "team"], "group_wait": "30s", "group_interval": "5m",
                                         "repeat_interval": "1h", "continue": False, "mute_time_intervals": ["mute-horey-weekend"],
                                         "active_time_intervals": []}]
    assert [interval["name"] for interval in result["time_intervals"]] == ["mute-horey-weekend"]
    assert result["rule"]["notification_settings"]["receiver"] == "contact-point-horey-direct"
    assert any("the notification policy tree is not used for this rule's alerts" in note for note in result["notes"])


@pytest.mark.unit
def test_get_notification_policies_simplified_routing_defaults(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http, routing_rule({"receiver": "contact-point-horey-direct"}))
    result = call(mcp_server, "get_notification_policies", rule_uid="rule-horey")
    # Unset: group_by grafana_folder, alertname; the timings of the default root (group_wait 30s set there), else defaults.
    assert result["matched_routes"] == [{"path": SIMPLIFIED_PATH, "receiver": "contact-point-horey-direct",
                                         "group_by": ["grafana_folder", "alertname"], "group_wait": "30s", "group_interval": "5m",
                                         "repeat_interval": "4h", "continue": False, "mute_time_intervals": [], "active_time_intervals": []}]


@pytest.mark.unit
def test_get_notification_policies_rule_without_settings(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http, routing_rule(None, labels={"team": "other-horey"}))
    result = call(mcp_server, "get_notification_policies", rule_uid="rule-horey", labels={"team": "horey"})
    assert result["routing"] == "notification_policies"
    assert result["labels_used"] == {"team": "horey", "alertname": "Rule Horey", "grafana_folder": "Folder Horey"}
    assert [route["path"] for route in result["matched_routes"]] == [["(default policy)", "team=horey"]]
    assert result["matched_routes"][0]["receiver"] == "contact-point-horey-team"
    assert "notes" not in result


@pytest.mark.unit
def test_get_notification_policies_named_routing_tree(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http, routing_rule({"type": "NamedRoutingTree", "routingTree": "tree-horey-2"}))
    result = call(mcp_server, "get_notification_policies", rule_uid="rule-horey")
    assert (result["routing"], result["tree_name"], result["other_trees"]) == ("named_tree", "tree-horey-2", ["user-defined"])
    # group_by inherited from the default root, the timings are Alertmanager's defaults.
    assert result["matched_routes"] == [{"path": ["(routing tree tree-horey-2)"], "receiver": "contact-point-horey-2",
                                         "group_by": ["alertname"], "group_wait": "30s", "group_interval": "5m", "repeat_interval": "4h",
                                         "continue": False, "mute_time_intervals": [], "active_time_intervals": []}]


@pytest.mark.unit
def test_get_notification_policies_tree_name(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http)
    result = call(mcp_server, "get_notification_policies", tree_name="tree-horey-2")
    assert (result["routing"], result["tree"]["receiver"]) == ("named_tree", "contact-point-horey-2")
    assert "matched_routes" not in result
    error = call_error(mcp_server, "get_notification_policies", tree_name="tree-horey-missing")
    assert "Routing tree 'tree-horey-missing' not found, the routing trees: ['user-defined', 'tree-horey-2']" in error


@pytest.mark.unit
def test_get_notification_policies_receiver_label(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http)
    result = call(mcp_server, "get_notification_policies", labels={"__grafana_receiver__": "contact-point-horey-direct", "team": "horey"})
    assert result["routing"] == "simplified"
    assert result["matched_routes"][0]["receiver"] == "contact-point-horey-direct"
    assert result["matched_routes"][0]["path"] == SIMPLIFIED_PATH


@pytest.mark.unit
def test_get_notification_policies_unknown_rule(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http)
    error = call_error(mcp_server, "get_notification_policies", rule_uid="rule-horey-missing")
    assert "Alert rule not found: rule-horey-missing, get the uids with list_alert_rules" in error


@pytest.mark.unit
def test_get_notification_policies_labels_note_simplified_rules(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    routing_http(http)
    http["get"][RECEIVERS_PATH] = {"items": [
        {"metadata": {"name": "uid-horey-1", "annotations": {"grafana.com/inUse/rules": "18", "grafana.com/inUse/routes": "0"}},
         "spec": {"title": "contact-point-horey-direct", "integrations": []}},
        {"metadata": {"name": "uid-horey-2", "annotations": {"grafana.com/inUse/rules": "2"}},
         "spec": {"title": "contact-point-horey-team", "integrations": []}}]}
    result = call(mcp_server, "get_notification_policies", labels={"team": "horey"})
    assert result["routing"] == "notification_policies"
    assert result["notes"] == ["20 alert rules set their contact point directly (simplified routing) and bypass this tree: pass rule_uid "
                               "to see how a rule's alerts are routed"]


# B2: CloudWatch Logs log group names.

@pytest.mark.unit
def test_query_datasource_log_group_name_arn_is_converted(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/datasources/uid/cw-horey"] = CLOUDWATCH_DATASOURCE
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [frame("logs", ("count", "number", [1928]))]}}}
    arn_gov = "arn:aws-us-gov:logs:us-gov-west-1:123456789012:log-group:/ecs/service-horey-gov"
    call(mcp_server, "query_datasource", datasource_uid="cw-horey", query="",
         extra={"queryMode": "Logs", "expression": "stats count(*)", "region": "us-east-1",
                "logGroups": [{"arn": LOG_GROUP_ARNS[0] + ":*", "name": LOG_GROUP_ARNS[0] + ":*"},
                              {"arn": LOG_GROUP_ARNS[0] + ":*", "name": LOG_GROUP_ARNS[0] + ":*"},
                              {"arn": arn_gov, "name": ""}, {"arn": "/ecs/service-horey", "name": "/ecs/service-horey"}]})
    assert http["posts"][0][1]["queries"][0]["logGroups"] == [
        {"arn": LOG_GROUP_ARNS[0] + ":*", "name": "/ecs/horey-1"}, {"arn": arn_gov, "name": "/ecs/service-horey-gov"},
        {"arn": "/ecs/service-horey", "name": "/ecs/service-horey"}]


@pytest.mark.unit
def test_get_panel_data_log_groups_selected_arns_send_names(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = ECS_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["get"][f"{CW_RESOURCES}/log-groups"] = [{"value": {"arn": arn + ":*", "name": arn.rsplit(":", 1)[-1]}} for arn in LOG_GROUP_ARNS]
    http["post"][DS_QUERY] = {"results": {"A": {"error": "logGroupNames contains more than 100 log groups", "status": 400}}}
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=3,
                  variables={"log_group": [arn + ":*" for arn in LOG_GROUP_ARNS]})
    sent = http["posts"][-1][1]["queries"][0]["logGroups"]
    assert sent == [{"arn": arn + ":*", "name": arn.rsplit(":", 1)[-1]} for arn in LOG_GROUP_ARNS]
    # B2c: the echoed query shows the normalized entries; B5c: the hint names the variable.
    assert result["queries"]["A"]["logGroups"] == sent
    assert result["results"]["A"]["hint"] == ("2 log groups were sent, from the variable $log_group: pass fewer, "
                                              "variables={'log_group': [...]}, see get_variable_options")


# B3: saved variable values that are not options.

def ecs_http(http: dict[str, Any], services: Any = None) -> None:
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = ECS_DASHBOARD
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["get"][f"{CW_RESOURCES}/dimension-values"] = services if services is not None else \
        [{"text": "service-horey-1", "value": "service-horey-1"}, {"text": "service-horey-2", "value": "service-horey-2"}]
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [TIME_SERIES]}}}


@pytest.mark.unit
def test_get_panel_data_stale_saved_value_uses_grafana_fallback(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    ecs_http(http)
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=1)
    assert http["posts"][-1][1]["queries"][0]["dimensions"]["ServiceName"] == ["service-horey-1"]
    assert result["resolved_variables"] == {"service": ["service-horey-1"]}
    assert result["warnings"] == [STALE_WARNING]
    options = call(mcp_server, "get_variable_options", dashboard_uid="dashboard-horey-ecs", name="service")
    assert (options["current_is_valid"], options["fallback_value"]) == (False, ["service-horey-1"])


@pytest.mark.unit
def test_get_panel_data_all_without_include_all_takes_first_option(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    dashboard = copy.deepcopy(ECS_DASHBOARD)
    log_group = dashboard["dashboard"]["templating"]["list"][1]
    log_group.update({"multi": False, "includeAll": False})
    http["get"]["/api/dashboards/uid/dashboard-horey-ecs"] = dashboard
    http["get"][DATASOURCES_PATH] = DATASOURCES
    http["get"][f"{CW_RESOURCES}/log-groups"] = [{"value": {"arn": arn, "name": arn.rsplit(":", 1)[-1]}} for arn in LOG_GROUP_ARNS]
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [frame("logs", ("@message", "string", ["line-horey"]))]}}}
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=3)
    assert http["posts"][-1][1]["queries"][0]["logGroups"] == [{"arn": LOG_GROUP_ARNS[0], "name": "/ecs/horey-1"}]
    assert result["resolved_variables"] == {"log_group": LOG_GROUP_ARNS[0]}
    assert result["warnings"] == [f"log_group: the saved value $__all (All), but the variable has no include All option; used "
                                  f"'{LOG_GROUP_ARNS[0]}' (the first option) as Grafana does. Pass variables={{'log_group': [...]}} "
                                  f"to choose, see get_variable_options"]


@pytest.mark.unit
def test_get_panel_data_override_not_an_option_is_kept(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    ecs_http(http)
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=1,
                  variables={"service": ["service-horey-1", "service-horey-9"]})
    assert http["posts"][-1][1]["queries"][0]["dimensions"]["ServiceName"] == ["service-horey-1", "service-horey-9"]
    assert result["warnings"] == ["service: ['service-horey-9'] passed in variables is not among the variable's options: used as "
                                  "passed, see get_variable_options"]


@pytest.mark.unit
def test_get_panel_data_option_lookup_failure_keeps_saved_value(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    ecs_http(http, services=(500, {"message": "error-horey"}))
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=1)
    assert http["posts"][-1][1]["queries"][0]["dimensions"]["ServiceName"] == ["service-horey-stale"]
    assert len(result["warnings"]) == 1
    assert result["warnings"][0].startswith("service: the saved value 'service-horey-stale' could not be checked against the variable's "
                                            "options (")


# B4: refIds whose frames have no rows.

EMPTY_FRAME = {"schema": {"name": "CPUUtilization", "fields": [
    {"name": "Time", "type": "time"}, {"name": "Value", "type": "number", "labels": {"ServiceName": "service-horey-stale"}}]},
    "data": {"values": [[], []]}}


@pytest.mark.unit
def test_get_panel_data_frames_without_rows_are_no_data(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    ecs_http(http)
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [EMPTY_FRAME]}}}
    result = call(mcp_server, "get_panel_data", dashboard_uid="dashboard-horey-ecs", panel_id=1,
                  variables={"service": "service-horey-1"})
    assert result["no_data_ref_ids"] == ["A"] and result["results"] == {}
    assert result["empty_series"] == {"A": ["ServiceName=service-horey-stale"]}
    assert result["queries"]["A"]["dimensions"] == {"ServiceName": ["service-horey-1"], "ClusterName": "cluster-horey"}


@pytest.mark.unit
def test_query_datasources_empty_and_non_empty_frames(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/datasources/uid/cw-horey"] = CLOUDWATCH_DATASOURCE
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [EMPTY_FRAME, TIME_SERIES]}, "B": {"frames": [EMPTY_FRAME]},
                                          "C": {"frames": [EMPTY_FRAME], "error": "error-horey", "status": 400}}}
    result = call(mcp_server, "query_datasources", queries=[{"ref_id": ref_id, "datasource_uid": "cw-horey", "query": ""}
                                                            for ref_id in "ABC"])
    assert set(result["results"]) == {"A", "C"}, "a mix of empty and non empty frames is data, an error wins"
    assert result["results"]["C"]["error"] == "error-horey"
    assert (result["no_data_ref_ids"], result["empty_series"]) == (["B"], {"B": ["ServiceName=service-horey-stale"]})
    single = call(mcp_server, "query_datasource", datasource_uid="cw-horey", query="")
    assert (single["results"], single["no_data_ref_ids"]) == ({"A": single["results"]["A"]}, [])
    http["post"][DS_QUERY] = {"results": {"A": {"frames": [EMPTY_FRAME]}}}
    single = call(mcp_server, "query_datasource", datasource_uid="cw-horey", query="")
    assert (single["results"], single["no_data_ref_ids"]) == ({}, ["A"])


@pytest.mark.unit
def test_evaluate_alert_rule_input_without_rows_note() -> None:
    evaluation = {"definition": {"uid": "rule-horey", "title": "Rule Horey", "condition": "B", "no_data_state": "NoData",
                                 "exec_err_state": "Error", "paused": False,
                                 "data": [{"refId": "A", "datasourceUid": "cw-horey"}, {"refId": "B", "datasourceUid": "__expr__"}]},
                  "response": {"results": {"A": {"frames": [EMPTY_FRAME]}, "B": {"frames": []}}}, "evaluated_at": "2026-01-01T12:00:00Z"}
    notes = summarize_evaluation(evaluation)["notes"]
    assert "The query A returned no rows: when the condition gets no data the rule's no data state 'NoData' applies" in notes


# B5: long value lists, the size, error hints.

def panel_details(resolved: dict[str, Any], error: str | None = None, log_groups: int = 0) -> dict[str, Any]:
    query = {"refId": "A", "queryMode": "Logs", "expression": "fields @message", "datasource": {"uid": "cw-horey", "type": "cloudwatch"},
             "logGroups": [{"arn": f"arn:aws:logs:us-east-1:123456789012:log-group:/ecs/horey-{index}", "name": f"/ecs/horey-{index}"}
                           for index in range(log_groups)]}
    result = {"error": error, "status": 400} if error else {"frames": [TIME_SERIES]}
    return {"panel": {"id": 3, "title": "Logs", "type": "logs", "datasource": {"uid": "cw-horey", "type": "cloudwatch"},
                      "targets": [{"refId": "A", "queryMode": "Logs", "logGroups": [{"arn": "$log_group", "name": "$log_group"}]}]},
            "queries": [query], "response": {"results": {"A": result}}, "resolved_variables": resolved, "warnings": []}


@pytest.mark.unit
def test_resolved_variables_long_lists_are_truncated() -> None:
    values = [f"value-horey-{index}" for index in range(11)]
    summary = summarize_panel_data(panel_details({"many": values, "ten": values[:10], "one": "value-horey"}), 100, False)
    assert summary["resolved_variables"] == {"many": {"count": 11, "values": values[:10], "truncated": True}, "ten": values[:10],
                                             "one": "value-horey"}


@pytest.mark.unit
def test_panel_data_stays_under_the_size_limit() -> None:
    values = [f"arn:aws:logs:us-east-1:123456789012:log-group:/ecs/horey-{index}" for index in range(500)]
    details = panel_details({"log_group": values}, error="logGroupNames contains more than 100 log groups", log_groups=500)
    summary = summarize_panel_data(details, 100, True)
    assert len(json.dumps(summary)) <= MAX_OUTPUT_CHARACTERS
    assert summary["resolved_variables"]["log_group"]["count"] == 500
    assert summary["results"]["A"]["hint"] == ("500 log groups were sent, from the variable $log_group: pass fewer, "
                                               "variables={'log_group': [...]}, see get_variable_options")
    assert summary["truncated"] is True


@pytest.mark.unit
def test_log_group_constraint_error_hint() -> None:
    details = panel_details({}, error="Value at 'logGroupNames' failed to satisfy constraint", log_groups=2)
    assert summarize_panel_data(details, 100, False)["results"]["A"]["hint"].startswith("2 log groups were sent, from the variable $log_group")
    other = panel_details({}, error="error-horey")
    assert "hint" not in summarize_panel_data(other, 100, False)["results"]["A"]


# B6: the rule uid of alert annotations.

@pytest.mark.unit
def test_list_annotations_rule_uid(mcp_server: MCPServer, http: dict[str, Any]) -> None:
    http["get"]["/api/annotations"] = [
        {"id": 1, "time": 1767225600000, "alertId": 7, "alertUID": "rule-horey-1", "alertName": "", "newState": "Alerting",
         "prevState": "Normal", "text": "Rule Horey 1"},
        {"id": 2, "time": 1767225600000, "alertId": 8, "alertUID": "!orphaned_alert_rule", "newState": "Normal", "prevState": "Alerting"},
        {"id": 3, "time": 1767225600000, "alertId": 9, "newState": "Alerting", "prevState": "Normal"},
        {"id": 4, "time": 1767225600000, "alertId": 10, "newState": "Normal", "prevState": "Alerting"},
        {"id": 5, "time": 1767225600000, "alertId": 0, "text": "Deploy horey", "tags": ["deploy"]}]
    http["get"]["/api/v1/provisioning/alert-rules"] = [{"id": 9, "uid": "rule-horey-9", "title": "Rule Horey 9"}]
    result = call(mcp_server, "list_annotations")
    alerts = [annotation.get("alert") for annotation in result["annotations"]]
    assert alerts == [{"new_state": "Alerting", "prev_state": "Normal", "alert_id": 7, "rule_uid": "rule-horey-1"},
                      {"new_state": "Normal", "prev_state": "Alerting", "alert_id": 8, "rule_uid": None, "rule_deleted": True},
                      {"new_state": "Alerting", "prev_state": "Normal", "alert_id": 9, "rule_uid": "rule-horey-9"},
                      {"new_state": "Normal", "prev_state": "Alerting", "alert_id": 10, "rule_uid": None, "rule_deleted": True},
                      None]
    assert result["annotations"][4]["type"] == "annotation"
    assert len([get for get in http["gets"] if get[0].endswith("/api/v1/provisioning/alert-rules")]) == 1, "one rule listing"
