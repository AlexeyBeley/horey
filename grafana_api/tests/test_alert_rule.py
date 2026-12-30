"""
Testing horey.grafana_api AlertRule and the alert rule expression builders. Offline, no Grafana needed.
"""

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

import pytest

from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.grafana_object import GrafanaObject

# pylint: disable= missing-function-docstring

DATASOURCE = {"uid": "ds-horey", "type": "grafana-postgresql-datasource"}
QUERY = "SELECT COUNT(*) AS value FROM table_horey WHERE $__timeFilter(time)"
EXPRESSION_DATASOURCE = {"type": "__expr__", "uid": "__expr__"}

# The complete AlertRule create request from the requirements (3.10).
RULE: dict[str, Any] = {
    "apiVersion": "rules.alerting.grafana.app/v1beta1",
    "kind": "AlertRule",
    "metadata": {
        "name": "rule-horey-1",
        "annotations": {"grafana.app/folder": "folder-horey", "alerting.grafana.app/allow-group-writes": "true"},
        "labels": {"grafana.com/group": "group-horey", "grafana.com/group-index": "0"},
    },
    "spec": {
        "title": "Rule Horey 1 - no results",
        "trigger": {"interval": "5m"},
        "for": "0s",
        "noDataState": "Ok",
        "execErrState": "Error",
        "labels": {"severity": "critical"},
        "annotations": {"summary": "No results for target-horey"},
        "notificationSettings": {"type": "SimplifiedRouting", "receiver": "contact-point-horey"},
        "expressions": {
            "A": {"datasourceUID": "ds-horey", "relativeTimeRange": {"from": "10m", "to": "0s"},
                  "model": {"refId": "A", "datasource": {"type": "grafana-postgresql-datasource", "uid": "ds-horey"},
                            "rawSql": QUERY, "format": "table", "rawQuery": True, "editorMode": "code"}},
            "B": {"datasourceUID": "__expr__",
                  "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "last",
                            "settings": {"mode": "replaceNN", "replaceWithValue": 0},
                            "datasource": {"type": "__expr__", "uid": "__expr__"}}},
            "C": {"datasourceUID": "__expr__", "source": True,
                  "model": {"refId": "C", "type": "threshold", "expression": "B",
                            "conditions": [{"evaluator": {"type": "lt", "params": [1]}}],
                            "datasource": {"type": "__expr__", "uid": "__expr__"}}},
        },
    },
}


def rule_dict() -> dict[str, Any]:
    return copy.deepcopy(RULE)


def server_copy() -> dict[str, Any]:
    """
    RULE as the server returns it: server metadata and status, the folder label, durations in another form,
    defaults added to the expression models and notificationSettings.
    """

    ret = rule_dict()
    ret["metadata"].update({"uid": "uid-horey-1", "resourceVersion": "42", "generation": 3, "namespace": "default",
                            "creationTimestamp": "2026-01-01T00:00:00Z", "managedFields": [{"manager": "manager-horey"}]})
    ret["metadata"]["labels"]["grafana.app/folder"] = "folder-horey"
    ret["metadata"]["annotations"]["grafana.com/provenance"] = "api"
    del ret["metadata"]["annotations"]["alerting.grafana.app/allow-group-writes"]
    ret["spec"]["trigger"]["interval"] = "300s"
    ret["spec"]["paused"] = False
    for expression in ret["spec"]["expressions"].values():
        expression["model"].update({"intervalMs": 1000, "maxDataPoints": 43200})
    ret["status"] = {"health": "ok"}
    return ret


DELETE = object()


def change(*path: str | int, value: Any = DELETE) -> Callable[[dict[str, Any]], None]:
    """
    Function setting (or deleting) the value at the path (dict keys, list indexes) of a rule dict.
    """

    def mutate(dict_src: dict[str, Any]) -> None:
        parent: Any = dict_src
        for key in path[:-1]:
            parent = parent[key]
        if value is DELETE:
            del parent[path[-1]]
        else:
            parent[path[-1]] = value

    return mutate


@pytest.mark.unit
@pytest.mark.parametrize("value, milliseconds", [("0", 0), ("0s", 0), ("1m", 60000), ("1h30m", 5400000),
                                                 ("1d", 86400000), ("1w", 604800000), ("1y", 31536000000),
                                                 ("500ms", 500), ("1m30s500ms", 90500)])
def test_parse_duration(value: str, milliseconds: int) -> None:
    assert AlertRule.parse_duration(value) == milliseconds


@pytest.mark.unit
def test_parse_duration_same_value_in_another_form() -> None:
    assert AlertRule.parse_duration("60s") == AlertRule.parse_duration("1m") == 60000
    assert AlertRule.parse_duration("300s") == AlertRule.parse_duration("5m")


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", "5", "1m1h", "-1m", "abc", "1.5m", "1M", "5m\n", None, 5])
def test_parse_duration_invalid(value: Any) -> None:
    with pytest.raises(ValueError, match="Invalid duration"):
        AlertRule.parse_duration(value)


@pytest.mark.unit
def test_generate_uid_short() -> None:
    assert GrafanaObject.generate_uid("Folder Horey") == "folder-horey"
    assert AlertRule.generate_uid("Folder Horey", "Rule 1") == "folder-horey-rule-1"


@pytest.mark.unit
def test_generate_uid_sanitizes() -> None:
    assert GrafanaObject.generate_uid("  Target_Horey/№1 !! ") == "target-horey-1"
    assert GrafanaObject.generate_uid("--org-horey--", "REPO.horey") == "org-horey-repo-horey"


@pytest.mark.unit
def test_generate_uid_truncates_deterministically() -> None:
    full = "-".join(["target-horey"] * 6)
    uid = GrafanaObject.generate_uid(*["Target Horey"] * 6)
    assert uid == GrafanaObject.generate_uid(*["Target Horey"] * 6)
    assert len(uid) <= 40
    assert re.fullmatch(r"^[a-z0-9][a-z0-9-]{0,39}$", uid)
    assert uid == f"{full[:31].rstrip('-')}-{hashlib.sha256(full.encode('utf-8')).hexdigest()[:8]}"
    # Same 31 character prefix, different input: different uid.
    assert GrafanaObject.generate_uid(*["Target Horey"] * 7) != uid


@pytest.mark.unit
@pytest.mark.parametrize("parts", [(), ("",), ("!!! ---",), ("№",)])
def test_generate_uid_empty_raises(parts: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="Can not generate a uid"):
        GrafanaObject.generate_uid(*parts)


@pytest.mark.unit
def test_validate_valid_rule() -> None:
    AlertRule(rule_dict()).validate()


@pytest.mark.unit
@pytest.mark.parametrize("mutate", [
    change("metadata", "labels", value={}),  # ungrouped
    change("spec", "notificationSettings", value={"receiver": "contact-point-horey"}),  # type missing
    change("spec", "notificationSettings", value={"type": "NamedRoutingTree", "routingTree": "tree-horey"}),
    change("spec", "notificationSettings", value={"type": "SimplifiedRouting", "receiver": "contact-point-horey",
                                                  "groupWait": "30s", "repeatInterval": "4h"}),
    change("spec", "notificationSettings"),
    change("spec", "for"),
    change("spec", "keepFiringFor", value="10m"),
    change("spec", "trigger", "interval", value="1m30s"),
    change("spec", "expressions", "A", "relativeTimeRange", value={"from": "1d", "to": "10m"}),
    change("spec", "expressions", "B", "datasourceUID"),
    change("spec", "expressions", "A", "relativeTimeRange", value={"from": "10m0s", "to": "0s"}),
], ids=["ungrouped", "type missing", "named routing tree", "group durations", "no notification settings",
        "no for", "keep firing for", "interval 90s", "range 1d-10m", "server copy expression", "go duration format"])
def test_validate_valid_variants(mutate: Callable[[dict[str, Any]], None]) -> None:
    dict_src = rule_dict()
    mutate(dict_src)
    AlertRule(dict_src).validate()


VALIDATION_ERRORS = [
    ("name missing", change("metadata", "name"), "metadata.name is required"),
    ("name too long", change("metadata", "name", value="r" * 41), "metadata.name is longer than 40 characters"),
    ("name characters", change("metadata", "name", value="rule horey"), "metadata.name must match"),
    ("folder missing", change("metadata", "annotations", "grafana.app/folder"), "folder uid annotation 'grafana.app/folder' is required"),
    ("folder empty", change("metadata", "annotations", "grafana.app/folder", value=""), "folder uid annotation 'grafana.app/folder' is required"),
    ("group index missing", change("metadata", "labels", "grafana.com/group-index"), "must be set together"),
    ("group missing", change("metadata", "labels", "grafana.com/group"), "must be set together"),
    ("group empty", change("metadata", "labels", "grafana.com/group", value=""), "group label 'grafana.com/group' must not be empty"),
    ("group too long", change("metadata", "labels", "grafana.com/group", value="g" * 191), "is longer than 190 characters"),
    ("group index not int", change("metadata", "labels", "grafana.com/group-index", value="first"), "must be an integer string"),
    ("allow group writes", change("metadata", "annotations", "alerting.grafana.app/allow-group-writes"),
     "annotation 'alerting.grafana.app/allow-group-writes' must be 'true' when a group is set"),
    ("title empty", change("spec", "title", value=""), "spec.title is required"),
    ("title too long", change("spec", "title", value="t" * 191), "spec.title is longer than 190 characters"),
    ("trigger missing", change("spec", "trigger"), "spec.trigger.interval is required"),
    ("interval invalid", change("spec", "trigger", "interval", value="5 minutes"), "spec.trigger.interval: Invalid duration"),
    ("interval zero", change("spec", "trigger", "interval", value="0s"), "spec.trigger.interval must be more than 0"),
    ("interval not multiple", change("spec", "trigger", "interval", value="15s"), "a multiple of 10s, got '15s'"),
    ("for invalid", change("spec", "for", value="1x"), "spec.for: Invalid duration"),
    ("keep firing for negative", change("spec", "keepFiringFor", value="-1m"), "spec.keepFiringFor: Invalid duration"),
    ("no data state case", change("spec", "noDataState", value="OK"), "spec.noDataState must be one of"),
    ("no data state missing", change("spec", "noDataState"), "spec.noDataState must be one of"),
    ("exec err state", change("spec", "execErrState", value="OK"), "spec.execErrState must be one of"),
    ("exec err state missing", change("spec", "execErrState"), "spec.execErrState must be one of"),
    ("reserved label __", change("spec", "labels", "__name__", value="name-horey"), "spec.labels uses reserved keys ['__name__']"),
    ("reserved label folder", change("spec", "labels", "grafana_folder", value="folder-horey"), "spec.labels uses reserved keys ['grafana_folder']"),
    ("label not string", change("spec", "labels", "severity", value=5), "spec.labels must be a dict of strings"),
    ("expressions empty", change("spec", "expressions", value={}), "spec.expressions must be a non-empty dict"),
    ("no source", change("spec", "expressions", "C", "source"), "exactly one expression must have source: true"),
    ("two sources", change("spec", "expressions", "B", "source", value=True), "exactly one expression must have source: true"),
    ("model missing", change("spec", "expressions", "B", "model"), "spec.expressions.B.model must be a dict"),
    ("range missing", change("spec", "expressions", "A", "relativeTimeRange"),
     "spec.expressions.A.relativeTimeRange is required for data source queries"),
    ("range from not greater", change("spec", "expressions", "A", "relativeTimeRange", "to", value="10m"),
     "spec.expressions.A.relativeTimeRange.from must be greater than to"),
    ("range invalid", change("spec", "expressions", "A", "relativeTimeRange", "from", value="ten"),
     "spec.expressions.A.relativeTimeRange.from: Invalid duration"),
    ("notification type", change("spec", "notificationSettings", "type", value="Simplified"),
     "spec.notificationSettings.type must be one of"),
    ("receiver missing", change("spec", "notificationSettings", "receiver"),
     "spec.notificationSettings.receiver is required for SimplifiedRouting"),
    ("receiver missing no type", change("spec", "notificationSettings", value={"receiver": ""}),
     "spec.notificationSettings.receiver is required for SimplifiedRouting"),
    ("routing tree missing", change("spec", "notificationSettings", value={"type": "NamedRoutingTree"}),
     "spec.notificationSettings.routingTree is required for NamedRoutingTree"),
    ("group wait invalid", change("spec", "notificationSettings", "groupWait", value="soon"),
     "spec.notificationSettings.groupWait: Invalid duration"),
]


@pytest.mark.unit
@pytest.mark.parametrize("mutate, message", [case[1:] for case in VALIDATION_ERRORS], ids=[case[0] for case in VALIDATION_ERRORS])
def test_validate_errors(mutate: Callable[[dict[str, Any]], None], message: str) -> None:
    dict_src = rule_dict()
    mutate(dict_src)
    with pytest.raises(ValueError, match=re.escape(message)) as error_info:
        AlertRule(dict_src).validate()
    assert str(error_info.value).startswith("Alert rule '")


@pytest.mark.unit
def test_validate_error_names_the_rule() -> None:
    dict_src = rule_dict()
    dict_src["spec"]["noDataState"] = "OK"
    with pytest.raises(ValueError) as error_info:
        AlertRule(dict_src).validate()
    assert str(error_info.value) == ("Alert rule 'rule-horey-1' (title 'Rule Horey 1 - no results') is invalid: spec.noDataState "
                                     "must be one of ('NoData', 'Ok', 'Alerting', 'KeepLast'), got 'OK'")


@pytest.mark.unit
def test_properties() -> None:
    rule = AlertRule(server_copy())
    assert (rule.name, rule.title, rule.folder_uid, rule.group, rule.group_index, rule.resource_version) == \
        ("rule-horey-1", "Rule Horey 1 - no results", "folder-horey", "group-horey", 0, "42")
    empty = AlertRule()
    assert (empty.metadata, empty.spec, empty.name, empty.folder_uid, empty.group, empty.group_index,
            empty.resource_version) == ({}, {}, None, None, None, None, None)


@pytest.mark.unit
def test_rule_does_not_share_the_source_dict() -> None:
    dict_src = rule_dict()
    rule = AlertRule(dict_src)
    rule.set_group("group-horey-2", 1)
    assert dict_src["metadata"]["labels"]["grafana.com/group"] == "group-horey"


@pytest.mark.unit
def test_setters_create_missing_maps() -> None:
    rule = AlertRule({"metadata": {"name": "rule-horey-1"}, "spec": {}})
    rule.set_folder_uid("folder-horey")
    rule.set_group("group-horey", 3)
    assert rule.metadata == {"name": "rule-horey-1",
                             "annotations": {"grafana.app/folder": "folder-horey",
                                             "alerting.grafana.app/allow-group-writes": "true"},
                             "labels": {"grafana.com/group": "group-horey", "grafana.com/group-index": "3"}}
    assert (rule.folder_uid, rule.group, rule.group_index) == ("folder-horey", "group-horey", 3)


@pytest.mark.unit
def test_generate_create_request_strips_server_metadata_and_status() -> None:
    rule = AlertRule(server_copy())
    request = rule.generate_create_request()
    assert request["apiVersion"] == "rules.alerting.grafana.app/v1beta1"
    assert request["kind"] == "AlertRule"
    assert set(request) == {"apiVersion", "kind", "metadata", "spec"}
    assert set(request["metadata"]) == {"name", "annotations", "labels"}
    assert "grafana.com/provenance" not in request["metadata"]["annotations"]
    assert request["spec"] == rule.spec
    assert request["spec"] is not rule.spec


@pytest.mark.unit
def test_generate_create_request_after_set_group() -> None:
    rule = AlertRule({"metadata": {"name": "rule-horey-1"}, "spec": copy.deepcopy(RULE["spec"])})
    rule.set_folder_uid("folder-horey")
    rule.set_group("group-horey", 0)
    assert rule.generate_create_request() == RULE


@pytest.mark.unit
def test_generate_update_request() -> None:
    desired = AlertRule(rule_dict())
    desired.metadata["annotations"]["note-horey"] = "desired"
    desired.spec["title"] = "Rule Horey 1 - renamed"
    current_dict = server_copy()
    current_dict["metadata"]["annotations"]["note-horey"] = "server"
    request = desired.generate_update_request(AlertRule(current_dict))
    metadata = request["metadata"]
    assert metadata["name"] == "rule-horey-1"
    assert metadata["resourceVersion"] == "42"
    assert metadata["annotations"] == {"grafana.app/folder": "folder-horey", "grafana.com/provenance": "api",
                                       "note-horey": "desired", "alerting.grafana.app/allow-group-writes": "true"}
    assert metadata["labels"] == {"grafana.com/group": "group-horey", "grafana.com/group-index": "0",
                                  "grafana.app/folder": "folder-horey"}
    assert set(metadata) == {"name", "annotations", "labels", "resourceVersion"}
    assert "status" not in request
    # The desired spec does not set "paused": the server's value is kept.
    assert request["spec"] == {**desired.spec, "paused": False}


@pytest.mark.unit
def test_manual_pause_is_kept() -> None:
    current_dict = server_copy()
    current_dict["spec"]["paused"] = True
    desired = AlertRule(rule_dict())
    assert "paused" not in desired.spec
    assert desired.get_differences(AlertRule(current_dict)) == []
    desired.spec["title"] = "Rule Horey 1 - renamed"
    assert desired.get_differences(AlertRule(current_dict)) == ["spec.title"]
    request = desired.generate_update_request(AlertRule(current_dict))
    assert request["spec"]["paused"] is True
    assert "paused" not in desired.spec, "the desired rule is not changed"


@pytest.mark.unit
def test_explicit_paused_wins() -> None:
    current_dict = server_copy()
    current_dict["spec"]["paused"] = True
    desired = AlertRule(rule_dict())
    desired.spec["paused"] = False
    assert desired.get_differences(AlertRule(current_dict)) == ["spec.paused"]
    assert desired.generate_update_request(AlertRule(current_dict))["spec"]["paused"] is False


@pytest.mark.unit
def test_trigger_interval_compared_only_for_ungrouped_rules() -> None:
    current_dict = server_copy()
    current_dict["spec"]["trigger"]["interval"] = "1m"
    # Grouped: the group owns the interval (GrafanaAPI.provision_alert_rule_group_interval).
    assert AlertRule(rule_dict()).get_differences(AlertRule(current_dict)) == []
    desired_dict = rule_dict()
    for dict_src in [desired_dict, current_dict]:
        for key in ["grafana.com/group", "grafana.com/group-index"]:
            del dict_src["metadata"]["labels"][key]
    assert AlertRule(desired_dict).get_differences(AlertRule(current_dict)) == ["spec.trigger.interval"]


@pytest.mark.unit
def test_generate_update_request_never_sets_provenance() -> None:
    desired_dict = rule_dict()
    desired_dict["metadata"]["annotations"]["grafana.com/provenance"] = "file"
    request = AlertRule(desired_dict).generate_update_request(AlertRule(server_copy()))
    assert request["metadata"]["annotations"]["grafana.com/provenance"] == "api"


@pytest.mark.unit
def test_server_copy_is_equal() -> None:
    assert AlertRule(rule_dict()).get_differences(AlertRule(server_copy())) == []
    assert AlertRule(rule_dict()).is_equal(AlertRule(server_copy()))


@pytest.mark.unit
@pytest.mark.parametrize("mutate_desired, mutate_current", [
    (None, change("spec", "trigger", "interval", value="300s")),
    (None, change("spec", "expressions", "A", "model", "intervalMs", value=1000)),
    (None, change("spec", "expressions", "C", "model", "maxDataPoints", value=43200)),
    (None, change("metadata", "labels", "grafana.app/folder", value="folder-horey")),
    (None, change("spec", "paused", value=False)),
    (change("spec", "notificationSettings", "type"), None),
    (change("spec", "for"), None),
    (None, change("spec", "expressions", "C", "relativeTimeRange", value={"from": "0s", "to": "0s"})),
    (None, change("spec", "expressions", "B", "model", "settings", "replaceWithValue", value=0.0)),
    (None, change("spec", "expressions", "B", "queryType", value="")),
    (None, change("metadata", "annotations", "alerting.grafana.app/allow-group-writes")),
    (None, change("spec", "expressions", "B", "datasourceUID")),
    (None, change("spec", "expressions", "C", "datasourceUID", value="-100")),
    (None, change("spec", "expressions", "A", "relativeTimeRange", value={"from": "10m0s", "to": "0s"})),
    (None, change("spec", "for")),
    (None, change("metadata", "annotations", "grafana.com/provenance", value="")),
], ids=["300s vs 5m", "intervalMs added", "maxDataPoints added", "folder label added", "paused false vs missing",
        "notification type added", "for 0s vs missing", "zero range on server expression", "0 vs 0.0",
        "query type empty", "allow group writes not stored", "expression datasourceUID omitted",
        "legacy expression uid", "go duration format", "for 0s dropped by the server", "empty provenance added"])
def test_is_equal_ignores_server_mutations(mutate_desired: Callable[[dict[str, Any]], None] | None,
                                           mutate_current: Callable[[dict[str, Any]], None] | None) -> None:
    desired, current = rule_dict(), rule_dict()
    for mutate, dict_src in [(mutate_desired, desired), (mutate_current, current)]:
        if mutate is not None:
            mutate(dict_src)
    assert AlertRule(desired).get_differences(AlertRule(current)) == []


@pytest.mark.unit
@pytest.mark.parametrize("mutate_desired, mutate_current, path", [
    (None, change("spec", "expressions", "A", "model", "rawSql", value="SELECT 1"), "spec.expressions.A.model.rawSql"),
    (None, change("spec", "labels", "team", value="team-horey"), "spec.labels.team"),
    (None, change("spec", "notificationSettings", "receiver", value="contact-point-horey-2"),
     "spec.notificationSettings.receiver"),
    (change("spec", "expressions", "D", value=GrafanaAPI.build_alert_math_expression("D", "$B > 0")), None,
     "spec.expressions.D"),
    (None, change("spec", "expressions", "A", "relativeTimeRange", "from", value="15m"),
     "spec.expressions.A.relativeTimeRange.from"),
    (None, change("metadata", "labels", "grafana.com/group", value="group-horey-2"), "metadata.labels.grafana.com/group"),
    (None, change("metadata", "labels", "grafana.com/group-index", value="1"), "metadata.labels.grafana.com/group-index"),
    (None, change("metadata", "annotations", "grafana.app/folder", value="folder-horey-2"),
     "metadata.annotations.grafana.app/folder"),
    (None, change("spec", "title", value="Rule Horey 1"), "spec.title"),
    (None, change("spec", "noDataState", value="NoData"), "spec.noDataState"),
    (change("spec", "paused", value=False), change("spec", "paused", value=True), "spec.paused"),
    (None, change("spec", "for", value="5m"), "spec.for"),
    (None, change("spec", "annotations", "summary", value="Other"), "spec.annotations.summary"),
    (None, change("spec", "expressions", "C", "source"), "spec.expressions.C.source"),
    (None, change("spec", "expressions", "C", "model", "conditions", value=[]), "spec.expressions.C.model.conditions"),
    (None, change("spec", "expressions", "C", "model", "conditions", 0, "evaluator", "params", 0, value=True),
     "spec.expressions.C.model.conditions[0].evaluator.params[0]"),
    (None, change("spec", "expressions", "A", "model", "rawQuery", value=1), "spec.expressions.A.model.rawQuery"),
    (None, change("spec", "notificationSettings"), "spec.notificationSettings"),
    (change("spec", "notificationSettings", "groupWait", value="30s"), None, "spec.notificationSettings.groupWait"),
    (change("spec", "panelRef", value={"dashboardUID": "dashboard-horey", "panelID": 1}), None, "spec.panelRef"),
    (change("spec", "missingSeriesEvalsToResolve", value=2), None, "spec.missingSeriesEvalsToResolve"),
    (None, change("spec", "expressions", "B", "datasourceUID", value="ds-horey"), "spec.expressions.B.datasourceUID"),
], ids=["rawSql", "removed spec label", "receiver", "added expression", "relative time range", "group", "group index",
        "folder", "title", "no data state", "paused", "for", "annotation", "source", "list length", "bool vs number",
        "bool vs int", "notification settings removed", "group wait", "panel ref", "missing series evals",
        "expression became a query"])
def test_get_differences(mutate_desired: Callable[[dict[str, Any]], None] | None,
                         mutate_current: Callable[[dict[str, Any]], None] | None, path: str) -> None:
    desired, current = rule_dict(), rule_dict()
    for mutate, dict_src in [(mutate_desired, desired), (mutate_current, current)]:
        if mutate is not None:
            mutate(dict_src)
    assert AlertRule(desired).get_differences(AlertRule(current)) == [path]
    assert not AlertRule(desired).is_equal(AlertRule(current))


@pytest.mark.unit
def test_build_alert_query_expression() -> None:
    assert GrafanaAPI.build_alert_query_expression(DATASOURCE, QUERY, "A", "10m") == {
        "datasourceUID": "ds-horey", "relativeTimeRange": {"from": "10m", "to": "0s"},
        "model": {"refId": "A", "datasource": {"uid": "ds-horey", "type": "grafana-postgresql-datasource"},
                  "rawSql": QUERY, "format": "table", "rawQuery": True, "editorMode": "code"}}
    assert GrafanaAPI.build_alert_query_expression(DATASOURCE, QUERY, "D", "1d", relative_time_to="10m",
                                                   extra={"format": "time_series"}, source=True) == {
        "datasourceUID": "ds-horey", "relativeTimeRange": {"from": "1d", "to": "10m"}, "source": True,
        "model": {"refId": "D", "datasource": {"uid": "ds-horey", "type": "grafana-postgresql-datasource"},
                  "rawSql": QUERY, "format": "time_series", "rawQuery": True, "editorMode": "code"}}


@pytest.mark.unit
@pytest.mark.parametrize("relative_time_from, relative_time_to", [("10m", "10m"), ("5m", "10m"), ("0s", "0s")])
def test_build_alert_query_expression_from_not_greater_raises(relative_time_from: str, relative_time_to: str) -> None:
    with pytest.raises(ValueError, match="must be greater than"):
        GrafanaAPI.build_alert_query_expression(DATASOURCE, QUERY, "A", relative_time_from, relative_time_to=relative_time_to)


@pytest.mark.unit
def test_build_alert_reduce_expression() -> None:
    assert GrafanaAPI.build_alert_reduce_expression("B", "A") == {
        "datasourceUID": "__expr__",
        "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "last",
                  "settings": {"mode": "replaceNN", "replaceWithValue": 0}, "datasource": EXPRESSION_DATASOURCE}}
    assert GrafanaAPI.build_alert_reduce_expression("B", "A", reducer="max", mode="dropNN", source=True) == {
        "datasourceUID": "__expr__", "source": True,
        "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "max", "settings": {"mode": "dropNN"},
                  "datasource": EXPRESSION_DATASOURCE}}
    assert GrafanaAPI.build_alert_reduce_expression("B", "A", reducer="count", mode=None) == {
        "datasourceUID": "__expr__",
        "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "count", "datasource": EXPRESSION_DATASOURCE}}


@pytest.mark.unit
@pytest.mark.parametrize("arguments, message", [({"reducer": "median"}, "reducer must be one of"),
                                                ({"mode": "strict"}, "mode must be one of")])
def test_build_alert_reduce_expression_invalid(arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        GrafanaAPI.build_alert_reduce_expression("B", "A", **arguments)


@pytest.mark.unit
def test_build_alert_math_expression() -> None:
    assert GrafanaAPI.build_alert_math_expression("E", "$B < 1 && $D > 0", source=True) == {
        "datasourceUID": "__expr__", "source": True,
        "model": {"refId": "E", "type": "math", "expression": "$B < 1 && $D > 0", "datasource": EXPRESSION_DATASOURCE}}
    assert "source" not in GrafanaAPI.build_alert_math_expression("E", "$B > 0")


@pytest.mark.unit
def test_build_alert_threshold_expression() -> None:
    assert GrafanaAPI.build_alert_threshold_expression("C", "B", "lt", [1], source=True) == {
        "datasourceUID": "__expr__", "source": True,
        "model": {"refId": "C", "type": "threshold", "expression": "B",
                  "conditions": [{"evaluator": {"type": "lt", "params": [1]}}], "datasource": EXPRESSION_DATASOURCE}}
    assert GrafanaAPI.build_alert_threshold_expression("C", "B", "within_range_included", [1, 2.5])["model"]["conditions"] == \
        [{"evaluator": {"type": "within_range_included", "params": [1, 2.5]}}]


@pytest.mark.unit
@pytest.mark.parametrize("evaluator_type, params, message", [
    ("between", [1], "evaluator_type must be one of"),
    ("gt", [], "needs 1 number"),
    ("gt", [1, 2], "needs 1 number"),
    ("within_range", [1], "needs 2 number"),
    ("outside_range", [1, 2, 3], "needs 2 number"),
    ("gt", [True], "needs 1 number"),
    ("gt", ["1"], "needs 1 number"),
])
def test_build_alert_threshold_expression_invalid(evaluator_type: str, params: list[Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        GrafanaAPI.build_alert_threshold_expression("C", "B", evaluator_type, params)


# A live Grafana 13.4.0 GET response for the rule live_rule_horey_2() created, sanitized with horey placeholders.
LIVE_RESPONSE_PATH = Path(__file__).parent / "alert_rule_response_v1beta1.json"


def live_rule_horey_2() -> AlertRule:
    rule = AlertRule({"metadata": {"name": "rule-horey-2"}, "spec": {
        "title": "Rule Horey 2", "paused": True, "trigger": {"interval": "1m"}, "for": "0s", "noDataState": "Ok",
        "execErrState": "Error", "labels": {"severity": "critical"}, "annotations": {"summary": "No results for target-horey"},
        "expressions": {"A": GrafanaAPI.build_alert_query_expression(DATASOURCE, "SELECT 1 AS value", "A", "10m"),
                        "B": GrafanaAPI.build_alert_reduce_expression("B", "A"),
                        "C": GrafanaAPI.build_alert_threshold_expression("C", "B", "lt", [1], source=True)}}})
    rule.set_folder_uid("folder-horey-alert-rules-test")
    rule.set_group("group-horey", 1)
    return rule


def live_response() -> dict[str, Any]:
    return json.loads(LIVE_RESPONSE_PATH.read_text(encoding="utf-8"))


@pytest.mark.unit
def test_live_response_is_equal_to_the_desired_rule() -> None:
    assert live_rule_horey_2().get_differences(AlertRule(live_response())) == []


@pytest.mark.unit
def test_live_response_as_the_desired_rule() -> None:
    # provision_alert_rule replaces the desired rule with the server copy: re-provisioning it must work.
    rule = AlertRule(live_response())
    rule.set_group(rule.group, rule.group_index)
    rule.validate()
    assert rule.is_equal(AlertRule(live_response()))


@pytest.mark.unit
def test_live_response_update_request() -> None:
    desired = live_rule_horey_2()
    desired.spec["title"] = "Rule Horey 2 renamed"
    current = AlertRule(live_response())
    assert desired.get_differences(current) == ["spec.title"]
    metadata = desired.generate_update_request(current)["metadata"]
    assert metadata["resourceVersion"] == "1"
    assert metadata["annotations"]["grafana.com/provenance"] == ""
    assert metadata["annotations"]["alerting.grafana.app/allow-group-writes"] == "true"
    assert metadata["labels"] == {"grafana.app/folder": "folder-horey-alert-rules-test", "grafana.com/group": "group-horey",
                                  "grafana.com/group-index": "1"}


@pytest.mark.unit
def test_builders_compose_the_example_rule() -> None:
    expressions = {"A": GrafanaAPI.build_alert_query_expression(DATASOURCE, QUERY, "A", "10m"),
                   "B": GrafanaAPI.build_alert_reduce_expression("B", "A"),
                   "C": GrafanaAPI.build_alert_threshold_expression("C", "B", "lt", [1], source=True)}
    assert expressions == RULE["spec"]["expressions"]
    rule = AlertRule({"metadata": {"name": "rule-horey-1"}, "spec": {**copy.deepcopy(RULE["spec"]), "expressions": expressions}})
    rule.set_folder_uid("folder-horey")
    rule.set_group("group-horey", 0)
    rule.validate()
    assert rule.generate_create_request() == RULE
