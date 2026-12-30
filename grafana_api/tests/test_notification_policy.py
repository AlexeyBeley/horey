"""
Testing horey.grafana_api NotificationPolicyTree: the notification policy tree normalized from the RoutingTree resource
and from the provisioning API, and Alertmanager routing. Offline.
"""

import pytest

from horey.grafana_api.notification_policy import NotificationPolicyTree

# pylint: disable= missing-function-docstring

# A notifications.alerting.grafana.app/v1beta1 RoutingTree spec.
ROUTING_TREE_SPEC = {
    "defaults": {"receiver": "contact-point-horey-default", "group_by": ["grafana_folder", "alertname"], "group_wait": "30s",
                 "repeat_interval": "4h"},
    "routes": [
        {"receiver": "contact-point-horey-team", "matchers": [{"type": "=", "label": "team", "value": "horey"}],
         "continue": False, "group_wait": "10s", "mute_time_intervals": ["mute-horey-weekend"],
         "routes": [
             {"receiver": "contact-point-horey-critical", "continue": True,
              "matchers": [{"type": "=~", "label": "severity", "value": "critical|page"}]},
             {"matchers": [{"type": "!=", "label": "env", "value": "dev"}], "continue": False, "group_by": ["env"]}]},
        {"receiver": "contact-point-horey-sns", "continue": False, "matchers": [{"type": "=", "label": "channel", "value": "sns"}],
         "active_time_intervals": ["active-horey-business"]},
    ],
}

# The same kind of tree from GET /api/v1/provisioning/policies.
PROVISIONING_ROUTE = {
    "receiver": "contact-point-horey-default", "group_by": ["alertname"], "provenance": "api",
    "routes": [
        {"receiver": "contact-point-horey-team", "object_matchers": [["team", "=", "horey"]],
         "routes": [{"receiver": "contact-point-horey-critical", "matchers": ['severity=~"critical"']}]},
        {"receiver": "contact-point-horey-legacy", "match": {"legacy": "yes"}, "match_re": {"service": "api-.*"}},
    ],
}


def tree() -> dict:
    return NotificationPolicyTree.from_routing_tree(ROUTING_TREE_SPEC)


@pytest.mark.unit
def test_from_routing_tree() -> None:
    root = tree()
    assert (root["receiver"], root["group_by"], root["group_wait"], root["group_interval"], root["matchers"], root["continue"]) == \
        ("contact-point-horey-default", ["grafana_folder", "alertname"], "30s", None, [], False)
    team = root["routes"][0]
    assert team["matchers"] == [{"label": "team", "type": "=", "value": "horey"}]
    assert (team["receiver"], team["group_by"], team["mute_time_intervals"], len(team["routes"])) == \
        ("contact-point-horey-team", None, ["mute-horey-weekend"], 2)
    assert team["routes"][1]["receiver"] is None, "inherited"


@pytest.mark.unit
def test_from_provisioning_route() -> None:
    root = NotificationPolicyTree.from_provisioning_route(PROVISIONING_ROUTE)
    assert root["routes"][0]["matchers"] == [{"label": "team", "type": "=", "value": "horey"}]
    assert root["routes"][0]["routes"][0]["matchers"] == [{"label": "severity", "type": "=~", "value": "critical"}]
    assert root["routes"][1]["matchers"] == [{"label": "legacy", "type": "=", "value": "yes"},
                                             {"label": "service", "type": "=~", "value": "api-.*"}]
    assert NotificationPolicyTree.match(root, {"team": "horey", "severity": "critical"})[0]["receiver"] == "contact-point-horey-critical"
    assert NotificationPolicyTree.match(root, {"legacy": "yes", "service": "api-horey"})[0]["receiver"] == "contact-point-horey-legacy"


@pytest.mark.unit
@pytest.mark.parametrize("text, matcher", [
    ('team="horey"', {"label": "team", "type": "=", "value": "horey"}),
    ("team!=horey", {"label": "team", "type": "!=", "value": "horey"}),
    ('team =~ "horey.*"', {"label": "team", "type": "=~", "value": "horey.*"}),
    ("team!~horey", {"label": "team", "type": "!~", "value": "horey"}),
    ('summary="say \\"hi\\""', {"label": "summary", "type": "=", "value": 'say "hi"'}),
    ("no operator", None),
])
def test_parse_matcher(text: str, matcher: dict | None) -> None:
    assert NotificationPolicyTree.parse_matcher(text) == matcher


@pytest.mark.unit
def test_match_first_child_wins_unless_continue() -> None:
    matches = NotificationPolicyTree.match(tree(), {"team": "horey", "severity": "critical", "env": "prod"})
    assert matches == [
        {"path": ["(default policy)", "team=horey", "severity=~critical|page"], "receiver": "contact-point-horey-critical",
         "group_by": ["grafana_folder", "alertname"], "group_wait": "10s", "group_interval": "5m", "repeat_interval": "4h",
         "continue": True, "mute_time_intervals": [], "active_time_intervals": []},
        {"path": ["(default policy)", "team=horey", "env!=dev"], "receiver": "contact-point-horey-team", "group_by": ["env"],
         "group_wait": "10s", "group_interval": "5m", "repeat_interval": "4h", "continue": False, "mute_time_intervals": [],
         "active_time_intervals": []}]


@pytest.mark.unit
def test_match_parent_when_no_child_matches() -> None:
    matches = NotificationPolicyTree.match(tree(), {"team": "horey", "env": "dev", "severity": "critical-2"})
    assert [(match["path"], match["receiver"], match["mute_time_intervals"]) for match in matches] == \
        [(["(default policy)", "team=horey"], "contact-point-horey-team", ["mute-horey-weekend"])]


@pytest.mark.unit
def test_match_other_routes_and_default() -> None:
    sns = NotificationPolicyTree.match(tree(), {"channel": "sns"})
    assert [(match["receiver"], match["active_time_intervals"]) for match in sns] == [("contact-point-horey-sns", ["active-horey-business"])]
    assert NotificationPolicyTree.match(tree(), {}) == [
        {"path": ["(default policy)"], "receiver": "contact-point-horey-default", "group_by": ["grafana_folder", "alertname"],
         "group_wait": "30s", "group_interval": "5m", "repeat_interval": "4h", "continue": False, "mute_time_intervals": [],
         "active_time_intervals": []}]


@pytest.mark.unit
@pytest.mark.parametrize("matcher, labels, matches", [
    ({"label": "team", "type": "=", "value": "horey"}, {"team": "horey"}, True),
    ({"label": "team", "type": "!=", "value": "horey"}, {}, True),
    ({"label": "team", "type": "=~", "value": "hor"}, {"team": "horey"}, False),
    ({"label": "team", "type": "=~", "value": "hor.*"}, {"team": "horey"}, True),
    ({"label": "team", "type": "=~", "value": ".*"}, {}, True),
    ({"label": "team", "type": "!~", "value": "hor.*"}, {"team": "horey"}, False),
    ({"label": "team", "type": "=~", "value": "(unclosed"}, {"team": "(unclosed"}, False),
], ids=["equal", "not equal missing", "regex anchored", "regex", "regex missing label", "not regex", "invalid regex"])
def test_matcher_matches(matcher: dict, labels: dict, matches: bool) -> None:
    assert NotificationPolicyTree.matcher_matches(matcher, labels) is matches


@pytest.mark.unit
def test_time_interval_names() -> None:
    assert NotificationPolicyTree.time_interval_names(tree()) == {"mute-horey-weekend", "active-horey-business"}


@pytest.mark.unit
def test_to_compact() -> None:
    compact = NotificationPolicyTree.to_compact(tree(), [100])
    assert compact["receiver"] == "contact-point-horey-default"
    assert "matchers" not in compact and "continue" not in compact
    assert compact["routes"][0] == {
        "receiver": "contact-point-horey-team", "group_wait": "10s", "matchers": ["team=horey"],
        "mute_time_intervals": ["mute-horey-weekend"],
        "routes": [{"receiver": "contact-point-horey-critical", "matchers": ["severity=~critical|page"], "continue": True},
                   {"group_by": ["env"], "matchers": ["env!=dev"]}]}
    cut = NotificationPolicyTree.to_compact(tree(), [2])
    assert len(cut["routes"]) == 1 and cut["routes_truncated"] is True


# B1: rule level routing.

@pytest.mark.unit
@pytest.mark.parametrize("group_by, expected", [
    (None, ["grafana_folder", "alertname"]), ([], ["grafana_folder", "alertname"]), (["team", "alertname", "env"],
                                                                                     ["grafana_folder", "alertname", "env", "team"]),
    (["team", "..."], ["..."])])
def test_normalized_group_by(group_by: list[str] | None, expected: list[str]) -> None:
    assert NotificationPolicyTree.normalized_group_by(group_by) == expected


@pytest.mark.unit
def test_simplified_route_inherits_root_timings() -> None:
    root = NotificationPolicyTree.from_routing_tree(ROUTING_TREE_SPEC)
    route = NotificationPolicyTree.simplified_route({"receiver": "contact-point-horey-direct", "group_interval": "1m",
                                                     "active_time_intervals": ["active-horey-business"]}, root)
    assert route == {"path": ["(contact point set on the rule: simplified routing)"], "receiver": "contact-point-horey-direct",
                     "group_by": ["grafana_folder", "alertname"], "group_wait": "30s", "group_interval": "1m", "repeat_interval": "4h",
                     "continue": False, "mute_time_intervals": [], "active_time_intervals": ["active-horey-business"]}


@pytest.mark.unit
def test_match_named_tree_inherits_from_default_root() -> None:
    default_root = NotificationPolicyTree.from_routing_tree(ROUTING_TREE_SPEC)
    named = NotificationPolicyTree.from_routing_tree({"defaults": {"receiver": "contact-point-horey-named"}, "routes": []})
    matched = NotificationPolicyTree.match(named, {"team": "horey"}, NotificationPolicyTree.inherited_from(default_root),
                                           "(routing tree tree-horey)")
    assert matched == [{"path": ["(routing tree tree-horey)"], "receiver": "contact-point-horey-named",
                        "group_by": ["grafana_folder", "alertname"], "group_wait": "30s", "group_interval": "5m", "repeat_interval": "4h",
                        "continue": False, "mute_time_intervals": [], "active_time_intervals": []}]
