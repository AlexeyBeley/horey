"""
Testing horey.grafana_api TemplateVariables: variable values ($__all resolved) and the interpolation formatted for the
data source and the field. Offline: the resolver of query variables is a stub.
"""

from typing import Any

import pytest

from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.template_variables import (TemplateVariables, datasource_kind, log_group_name, normalize_cloudwatch_logs_query,
                                                  parse_custom_query, prometheus_regex_escape, regex_escape, validate_current)

# pylint: disable= missing-function-docstring

LOG_GROUP_ARNS = ["arn:aws:logs:us-east-1:123456789012:log-group:/ecs/horey-1",
                  "arn:aws:logs:us-east-1:123456789012:log-group:/ecs/horey-2"]


def dashboard(*variables: dict[str, Any]) -> dict[str, Any]:
    return {"templating": {"list": list(variables)}}


def query_variable(name: str, value: Any, **fields: Any) -> dict[str, Any]:
    return {"name": name, "type": "query", "multi": True, "includeAll": True, "current": {"text": value, "value": value},
            "datasource": {"uid": "cw-horey", "type": "cloudwatch"}, **fields}


class Resolver:
    """Stub resolver: options per variable name, counts the calls."""

    def __init__(self, options: dict[str, list[str]] | None = None, error: Exception | None = None) -> None:
        self.options = options or {}
        self.error = error
        self.calls: list[str] = []

    def __call__(self, model: dict[str, Any], template: TemplateVariables) -> list[dict[str, str]]:
        self.calls.append(model["name"])
        if self.error is not None:
            raise self.error
        return [{"text": value, "value": value} for value in self.options.get(model["name"], [])]


@pytest.mark.unit
@pytest.mark.parametrize("datasource_type, kind", [
    ("grafana-postgresql-datasource", "sql"), ("postgres", "sql"), ("mysql", "sql"), ("mssql", "sql"), ("influxdb", "influxdb"),
    ("prometheus", "prometheus"), ("loki", "prometheus"), ("cloudwatch", "cloudwatch"), ("elasticsearch", "glob"), (None, "glob")])
def test_datasource_kind(datasource_type: str | None, kind: str) -> None:
    assert datasource_kind(datasource_type) == kind


@pytest.mark.unit
def test_escaping() -> None:
    assert regex_escape("a.b/c(d)|e*") == "a\\.b\\/c\\(d\\)\\|e\\*"
    assert prometheus_regex_escape("a.b") == "a\\\\.b"
    assert prometheus_regex_escape("a\\b") == "a\\\\\\\\b"


@pytest.mark.unit
@pytest.mark.parametrize("kind, value, multi, expected", [
    ("sql", ["host-horey-1", "o'horey"], True, "'host-horey-1','o''horey'"),
    ("sql", "o'horey", True, "'o''horey'"),
    ("sql", "o'horey", False, "o''horey"),
    ("influxdb", ["a.horey", "b"], True, "(a\\.horey|b)"),
    ("influxdb", ["a.horey"], True, "a\\.horey"),
    ("influxdb", "a.horey", True, "a\\.horey"),
    ("influxdb", "a.horey", False, "a.horey"),
    ("prometheus", ["a.horey", "b"], True, "(a\\\\.horey|b)"),
    ("glob", ["a", "b"], True, "{a,b}"),
    ("glob", ["a"], True, "a"),
    ("cloudwatch", ["a", "b"], True, "{a,b}"),
], ids=["sql list", "sql multi string", "sql single", "influx list", "influx one of list", "influx multi string",
        "influx single", "prometheus list", "glob list", "glob one", "cloudwatch string field"])
def test_default_format(kind: str, value: Any, multi: bool, expected: str) -> None:
    template = TemplateVariables(dashboard({"name": "v", "type": "custom", "multi": multi, "current": {"value": "x"}}),
                                 overrides={"v": value})
    assert template.interpolate_string("$v", kind) == expected


@pytest.mark.unit
@pytest.mark.parametrize("syntax, expected", [
    ("${v:csv}", "a.b,o'c"), ("${v:pipe}", "a.b|o'c"), ("${v:regex}", "(a\\.b|o'c)"), ("${v:singlequote}", "'a.b','o\\'c'"),
    ("${v:sqlstring}", "'a.b','o''c'"), ("${v:json}", "[\"a.b\", \"o'c\"]"), ("${v:raw}", "a.b,o'c"), ("${v:text}", "a.b + o'c"),
    ("${v:queryparam}", "var-v=a.b&var-v=o%27c"), ("[[v:csv]]", "a.b,o'c"),
])
def test_format_modifiers(syntax: str, expected: str) -> None:
    template = TemplateVariables(overrides={"v": ["a.b", "o'c"]})
    assert template.interpolate_string(syntax, "influxdb") == expected
    assert not template.warnings


@pytest.mark.unit
def test_format_modifiers_single_values() -> None:
    template = TemplateVariables(dashboard({"name": "v", "type": "custom", "current": {"text": "Text Horey", "value": "a.b"}},
                                           {"name": "q", "type": "custom", "current": {"value": 'say "hi"'}}))
    assert template.interpolate_string("${v:regex} ${v:json} ${v:text} ${v:csv}", "glob") == "a\\.b \"a.b\" Text Horey a.b"
    assert template.interpolate_string("${q:doublequote}", "glob") == '"say \\"hi\\""'


@pytest.mark.unit
def test_unknown_modifier_uses_the_default_and_warns() -> None:
    template = TemplateVariables(overrides={"v": ["a", "b"]})
    assert template.interpolate_string("${v:date:YYYY}", "influxdb") == "(a|b)"
    assert template.warnings == ["Unknown format :date:YYYY of variable v: the data source default was used"]


@pytest.mark.unit
def test_builtins_unknown_names_and_field_paths_are_left() -> None:
    template = TemplateVariables(overrides={"host": "host-horey", "v": "x"})
    text = "$__interval ${__from} $timeFilter $hostname [[host]] ${host} ${v.field}"
    assert template.interpolate_string(text, "influxdb") == "$__interval ${__from} $timeFilter $hostname host-horey host-horey ${v.field}"
    assert template.warnings == ["Field path ${v.field} is not supported: left as it is"]
    assert template.used == {"host": "host-horey"}


@pytest.mark.unit
def test_cloudwatch_multi_value_dimension_becomes_a_list() -> None:
    # 1a: "(service-horey-1|service-horey-2)" made CloudWatch return no data.
    template = TemplateVariables(overrides={"service": ["service-horey-1", "service-horey-2"], "cluster": "cluster-horey"})
    target = {"refId": "A", "dimensions": {"ServiceName": "$service", "ClusterName": "${cluster}", "Other": "prefix-$cluster",
                                           "List": ["$service", "literal-horey"]}, "region": "us-east-1"}
    assert template.interpolate_target(target, "cloudwatch")["dimensions"] == {
        "ServiceName": ["service-horey-1", "service-horey-2"], "ClusterName": ["cluster-horey"], "Other": "prefix-cluster-horey",
        "List": ["service-horey-1", "service-horey-2", "literal-horey"]}
    assert target["dimensions"]["ServiceName"] == "$service", "the target is not changed"


@pytest.mark.unit
def test_cloudwatch_log_groups_all_are_expanded() -> None:
    # 1b: $__all of a query variable was sent as "()".
    resolver = Resolver({"log_group": LOG_GROUP_ARNS})
    template = TemplateVariables(dashboard(query_variable("log_group", "$__all")), resolver=resolver)
    target = {"refId": "A", "queryMode": "Logs", "expression": "fields @message", "region": "us-east-1",
              "logGroups": [{"arn": "$log_group", "name": "$log_group", "accountId": "123456789012"}],
              "logGroupNames": ["$log_group"]}
    query = template.interpolate_target(target, "cloudwatch")
    assert query["logGroups"] == [{"arn": arn, "name": arn.rsplit(":", 1)[-1], "accountId": "123456789012"} for arn in LOG_GROUP_ARNS]
    assert query["logGroupNames"] == ["/ecs/horey-1", "/ecs/horey-2"]
    assert resolver.calls == ["log_group"], "resolved once"
    assert template.used == {"log_group": LOG_GROUP_ARNS}


@pytest.mark.unit
def test_cloudwatch_region_takes_one_value() -> None:
    template = TemplateVariables(overrides={"region": ["us-east-1", "eu-west-1"]})
    assert template.interpolate_target({"region": "$region", "namespace": "AWS/ECS"}, "cloudwatch")["region"] == "us-east-1"
    assert template.warnings == ["The region takes one value: used 'us-east-1', the first of $region"]


@pytest.mark.unit
def test_all_with_all_value_is_inserted_unformatted() -> None:
    template = TemplateVariables(dashboard({"name": "host", "type": "query", "includeAll": True, "allValue": ".*",
                                            "current": {"value": "$__all"}}))
    assert template.interpolate_string("/^$host$/ ${host:text} ${host:regex}", "influxdb") == "/^.*$/ All .*"
    assert template.values() == {"host": ".*"}


@pytest.mark.unit
def test_all_of_custom_variables() -> None:
    template = TemplateVariables(dashboard(
        {"name": "region", "type": "custom", "includeAll": True, "current": {"value": ["$__all"]},
         "options": [{"text": "All", "value": "$__all"}, {"text": "a", "value": "region-a"}, {"text": "b", "value": "region-b"}]},
        {"name": "env", "type": "custom", "includeAll": True, "current": {"value": "$__all"}, "query": "dev : env-dev, prod : env-prod"}))
    assert template.values() == {"region": ["region-a", "region-b"], "env": ["env-dev", "env-prod"]}


@pytest.mark.unit
def test_all_of_query_variables_uses_the_resolver() -> None:
    resolver = Resolver({"host": ["host-horey-1", "host-horey-2"]})
    template = TemplateVariables(dashboard(query_variable("host", "$__all", options=[{"value": "host-horey-stale"}])), resolver=resolver)
    assert template.interpolate_string("$host $host", "influxdb") == "(host-horey-1|host-horey-2) (host-horey-1|host-horey-2)"
    assert resolver.calls == ["host"]


@pytest.mark.unit
def test_all_of_never_refreshed_variables_uses_the_saved_options() -> None:
    resolver = Resolver({"host": ["host-horey-live"]})
    template = TemplateVariables(dashboard(query_variable("host", "$__all", refresh=0, options=[{"value": "$__all"}, {"value": "host-horey-1"}])),
                                 resolver=resolver)
    assert template.values() == {"host": ["host-horey-1"]}
    assert not resolver.calls


@pytest.mark.unit
@pytest.mark.parametrize("resolver, reason", [
    (None, ""), (Resolver(), ""), (Resolver(error=ValueError("type elasticsearch is not supported")), " (type elasticsearch is not supported)")],
    ids=["no resolver", "no values", "resolver error"])
def test_unresolvable_all_raises_and_says_what_to_do(resolver: Resolver | None, reason: str) -> None:
    template = TemplateVariables(dashboard(query_variable("log_group", "$__all")), resolver=resolver)
    with pytest.raises(ValueError) as error_info:
        template.interpolate_target({"logGroups": [{"arn": "$log_group", "name": "$log_group"}]}, "cloudwatch")
    assert str(error_info.value) == (f"Variable log_group is $__all and its values could not be resolved{reason}: pass "
                                     f"variables={{'log_group': [...]}}, see get_variable_options")


@pytest.mark.unit
def test_empty_values_raise() -> None:
    with pytest.raises(ValueError, match=r"Variable host has no value: pass variables=\{'host': \[...\]\}"):
        TemplateVariables(overrides={"host": []}).interpolate_string("$host", "influxdb")


@pytest.mark.unit
def test_too_many_all_values_raise() -> None:
    template = TemplateVariables(dashboard(query_variable("host", "$__all")), resolver=Resolver({"host": ["a", "b", "c"]}),
                                 max_all_values=2)
    with pytest.raises(ValueError, match="is \\$__all with 3 values, more than 2"):
        template.interpolate_string("$host", "influxdb")


@pytest.mark.unit
def test_cycle_raises() -> None:
    def resolver(_model: dict[str, Any], template: TemplateVariables) -> list[dict[str, str]]:
        return [{"text": "x", "value": template.interpolate_string("$a", "glob")}]

    template = TemplateVariables(dashboard(query_variable("a", "$__all")), resolver=resolver)
    with pytest.raises(ValueError, match="depends on itself"):
        template.interpolate_string("$a", "glob")


@pytest.mark.unit
def test_overrides_win_and_only_used_variables_are_recorded() -> None:
    template = TemplateVariables(dashboard(query_variable("host", "host-horey-stale"), query_variable("unused", "$__all")),
                                 overrides={"host": "host-horey-1"})
    assert template.interpolate_target({"query": "WHERE host = '$host'"}, "influxdb") == {"query": "WHERE host = 'host-horey-1'"}
    assert template.used == {"host": "host-horey-1"}


@pytest.mark.unit
def test_reference() -> None:
    template = TemplateVariables(overrides={"v": "x"})
    assert [template.reference(text) for text in ["$v", "${v}", "[[v]]", "$v-x", "${v:csv}", "$unknown", 5]] == \
        ["v", "v", "v", None, None, None, None]


@pytest.mark.unit
def test_parse_custom_query() -> None:
    assert parse_custom_query("a, b\\,c , text horey : value-horey,") == [
        {"text": "a", "value": "a"}, {"text": "b,c", "value": "b,c"}, {"text": "text horey", "value": "value-horey"}]
    assert not parse_custom_query(None)


@pytest.mark.unit
def test_grafana_api_compatibility_wrappers() -> None:
    assert GrafanaAPI.interpolate({"q": "$a $b", "l": ["$a"]}, {"a": ["x.1", "y"], "b": "z"}) == {"q": "(x\\.1|y) z", "l": ["(x\\.1|y)"]}
    assert GrafanaAPI.interpolate("IN ($a)", {"a": ["x", "o'y"]}, sql=True) == "IN ('x','o''y')"
    variables = GrafanaAPI.get_variable_values(dashboard({"name": "region", "type": "custom", "current": {"value": "$__all"}, "includeAll": True,
                                                          "query": "region-a,region-b"}), {"extra": "x"})
    assert variables == {"region": ["region-a", "region-b"], "extra": "x"}
    with pytest.raises(ValueError, match="Variable host is \\$__all and its values could not be resolved"):
        GrafanaAPI.get_variable_values(dashboard(query_variable("host", "$__all")))


# B2: CloudWatch Logs log group names.

@pytest.mark.unit
@pytest.mark.parametrize("value, expected", [
    ("arn:aws:logs:us-east-1:123456789012:log-group:/ecs/service-horey:*", "/ecs/service-horey"),
    ("arn:aws:logs:us-east-1:123456789012:log-group:/ecs/service-horey", "/ecs/service-horey"),
    ("arn:aws-us-gov:logs:us-gov-west-1:123456789012:log-group:/ecs/service-horey:*", "/ecs/service-horey"),
    ("arn:aws-cn:logs:cn-north-1:123456789012:log-group:service_horey.1#2", "service_horey.1#2"),
    ("/ecs/service-horey", "/ecs/service-horey"),
    ("arn:aws:sns:us-east-1:123456789012:topic-horey", "arn:aws:sns:us-east-1:123456789012:topic-horey"),
    ("arn:aws:logs:us-east-1:123456789012:destination:destination-horey", "arn:aws:logs:us-east-1:123456789012:destination:destination-horey"),
    (None, None)])
def test_log_group_name(value: Any, expected: Any) -> None:
    assert log_group_name(value) == expected


@pytest.mark.unit
def test_normalize_cloudwatch_logs_query() -> None:
    arn = LOG_GROUP_ARNS[0] + ":*"
    query = {"queryMode": "Logs", "logGroups": [{"arn": arn, "name": arn}, {"arn": arn, "name": "/ecs/horey-1"}, {"arn": LOG_GROUP_ARNS[1]},
                                                {"arn": "/ecs/plain-horey", "name": "/ecs/plain-horey"}, "not-a-dict-horey"],
             "logGroupNames": [arn, "/ecs/horey-1", "/ecs/plain-horey"]}
    assert normalize_cloudwatch_logs_query(query) == {
        "queryMode": "Logs",
        "logGroups": [{"arn": arn, "name": "/ecs/horey-1"}, {"arn": LOG_GROUP_ARNS[1], "name": "/ecs/horey-2"},
                      {"arn": "/ecs/plain-horey", "name": "/ecs/plain-horey"}, "not-a-dict-horey"],
        "logGroupNames": ["/ecs/horey-1", "/ecs/plain-horey"]}
    assert query["logGroups"][0]["name"] == arn, "the input is not changed"


@pytest.mark.unit
def test_cloudwatch_log_groups_single_value_arn() -> None:
    template = TemplateVariables(dashboard(), {"log_group": LOG_GROUP_ARNS[0]})
    query = template.interpolate_target({"refId": "A", "logGroups": [{"arn": "$log_group", "name": "$log_group"}]}, "cloudwatch")
    assert query["logGroups"] == [{"arn": LOG_GROUP_ARNS[0], "name": "/ecs/horey-1"}]
    template = TemplateVariables(dashboard(), {"log_group": ["/ecs/plain-horey-1", "/ecs/plain-horey-2"]})
    query = template.interpolate_target({"refId": "A", "logGroups": [{"arn": "$log_group", "name": "$log_group"}]}, "cloudwatch")
    assert query["logGroups"] == [{"arn": "/ecs/plain-horey-1", "name": "/ecs/plain-horey-1"},
                                  {"arn": "/ecs/plain-horey-2", "name": "/ecs/plain-horey-2"}]


# B3: saved values checked against the options as Grafana's dashboard does.

OPTIONS = [{"text": "Text Horey 1", "value": "value-horey-1"}, {"text": "Text Horey 2", "value": "value-horey-2"}]


@pytest.mark.unit
@pytest.mark.parametrize("model, value, text, expected", [
    ({"multi": True}, ["value-horey-2"], ["Text Horey 2"], (["value-horey-2"], ["Text Horey 2"], "")),
    ({"multi": True}, ["value-horey-stale", "value-horey-2"], None, (["value-horey-2"], ["Text Horey 2"], "the saved values that are still options")),
    ({"multi": True}, ["value-horey-stale"], None, (["value-horey-1"], ["Text Horey 1"], "the first option")),
    ({"multi": True, "defaultToAll": True}, ["value-horey-stale"], None, (["$__all"], ["All"], "All (default to All)")),
    ({}, "value-horey-stale", "Text Horey 2", ("value-horey-2", "Text Horey 2", "the option with the saved text")),
    ({}, "value-horey-stale", "Text Horey stale", ("value-horey-1", "Text Horey 1", "the first option")),
    ({}, "value-horey-2", "anything", ("value-horey-2", "anything", "")),
    ({"includeAll": True}, "$__all", "All", ("$__all", "All", "")),
    ({}, "$__all", "All", ("value-horey-1", "Text Horey 1", "the first option")),
    ({"multi": True}, ["$__all"], ["All"], (["value-horey-1"], ["Text Horey 1"], "the first option"))])
def test_validate_current(model: dict[str, Any], value: Any, text: Any, expected: tuple[Any, Any, str]) -> None:
    assert validate_current(model, OPTIONS, value, text) == expected


@pytest.mark.unit
def test_validate_current_without_options() -> None:
    assert validate_current({"includeAll": True}, [], "value-horey", None) == ("$__all", "All", "All (the variable has no options)")
    assert validate_current({"multi": True}, [], ["value-horey"], None)[0] == []


@pytest.mark.unit
def test_saved_value_checked_against_options() -> None:
    resolver = Resolver({"service": ["service-horey-1", "service-horey-2"]})
    template = TemplateVariables(dashboard(query_variable("service", ["service-horey-stale"])), resolver=resolver)
    assert template.values_of("service") == ["service-horey-1"]
    assert template.values_of("service") == ["service-horey-1"]
    assert resolver.calls == ["service"], "the options are looked up once"
    assert template.warnings[0].startswith("service: the saved value ['service-horey-stale'] is not an option of the variable; used "
                                           "['service-horey-1'] (the first option)")


@pytest.mark.unit
def test_saved_value_refresh_never_uses_saved_options() -> None:
    resolver = Resolver({"host": ["host-horey-9"]})
    variable = {"name": "host", "type": "query", "refresh": 0, "current": {"value": "host-horey-stale"},
                "options": [{"text": "host-horey-1", "value": "host-horey-1"}, {"text": "All", "value": "$__all"}]}
    template = TemplateVariables(dashboard(variable), resolver=resolver)
    assert template.values_of("host") == ["host-horey-1"] and not resolver.calls


@pytest.mark.unit
def test_saved_all_without_include_all_and_with() -> None:
    resolver = Resolver({"host": ["host-horey-1", "host-horey-2"]})
    without = TemplateVariables(dashboard(query_variable("host", "$__all", multi=False, includeAll=False)), resolver=resolver)
    assert without.values_of("host") == ["host-horey-1"]
    assert "the variable has no include All option" in without.warnings[0]
    with_all = TemplateVariables(dashboard(query_variable("host", "$__all")), resolver=resolver)
    assert with_all.values_of("host") == ["host-horey-1", "host-horey-2"] and not with_all.warnings


@pytest.mark.unit
def test_override_is_never_replaced() -> None:
    template = TemplateVariables(dashboard(query_variable("host", "host-horey-1")), {"host": ["host-horey-1", "host-horey-9"]},
                                 resolver=Resolver({"host": ["host-horey-1"]}))
    assert template.values_of("host") == ["host-horey-1", "host-horey-9"]
    assert template.warnings == ["host: ['host-horey-9'] passed in variables is not among the variable's options: used as passed, "
                                 "see get_variable_options"]


@pytest.mark.unit
def test_option_lookup_failure_keeps_saved_value() -> None:
    template = TemplateVariables(dashboard(query_variable("host", ["host-horey-stale"])), resolver=Resolver(error=RuntimeError("error-horey")))
    assert template.values_of("host") == ["host-horey-stale"]
    assert template.warnings == ["host: the saved value ['host-horey-stale'] could not be checked against the variable's options "
                                 "(error-horey): used as it is"]


@pytest.mark.unit
def test_constant_and_textbox_are_not_checked() -> None:
    template = TemplateVariables(dashboard({"name": "text", "type": "textbox", "current": {"value": "free-horey"}, "query": "other-horey"}),
                                 resolver=Resolver(error=RuntimeError("error-horey")))
    assert template.values_of("text") == ["free-horey"] and not template.warnings
