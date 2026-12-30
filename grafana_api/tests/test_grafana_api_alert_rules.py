"""
Testing horey.grafana_api alert rule and folder provisioning. Offline: requests get/post/put/delete are patched with
an in-memory fake of the Grafana App Platform API (rules.alerting.grafana.app/v1beta1, folder.grafana.app/v1) and of
the provisioning rule-group endpoints.
"""
# pylint: disable= too-many-lines

import copy
import json
import logging
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest

from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.dashboard import Dashboard
from horey.grafana_api.folder import Folder
from horey.grafana_api.grafana_api import GrafanaAPI, GrafanaAPIError

# pylint: disable= missing-function-docstring

URL = "https://grafana.horey.com"
RULES_REQUEST_PATH = "rules.alerting.grafana.app/v1beta1/namespaces/default/alertrules"
RULES_PATH = f"/apis/{RULES_REQUEST_PATH}"
FOLDERS_PATH = "/apis/folder.grafana.app/v1/namespaces/default/folders"
GROUPS_PREFIX = "/api/v1/provisioning/folder/"
GROUP_PATH = f"{GROUPS_PREFIX}folder-horey/rule-groups/group-horey"
DEFAULT_GROUP_INTERVAL_SECONDS = 60
DATASOURCE = {"uid": "ds-horey", "type": "grafana-postgresql-datasource"}
QUERY = "SELECT COUNT(*) AS value FROM table_horey WHERE $__timeFilter(time)"
DURATION_UNITS = [("y", 365 * 86400000), ("w", 7 * 86400000), ("d", 86400000), ("h", 3600000), ("m", 60000),
                  ("s", 1000), ("ms", 1)]


def response(payload: Any, status_code: int = 200) -> MagicMock:
    ret = MagicMock()
    ret.status_code = status_code
    ret.json.return_value = copy.deepcopy(payload)
    ret.text = json.dumps(payload)
    return ret


def status(code: int, message: str) -> dict[str, Any]:
    return {"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Success" if code < 400 else "Failure",
            "message": message, "code": code}


def format_duration(value: str) -> str:
    """
    The longest Prometheus form, as the server returns durations: "300s" -> "5m".
    """

    milliseconds, ret = AlertRule.parse_duration(value), ""
    for unit, size in DURATION_UNITS:
        if milliseconds >= size:
            ret += f"{milliseconds // size}{unit}"
            milliseconds %= size
    return ret or "0s"


def go_duration(value: str) -> str:
    """
    Go time.Duration format, as the server returns the query time ranges: "10m" -> "10m0s", "1d" -> "24h0m0s".
    """

    milliseconds = AlertRule.parse_duration(value)
    if milliseconds < 1000:
        return f"{milliseconds}ms" if milliseconds else "0s"
    hours, rest = divmod(milliseconds, 3600000)
    minutes, rest = divmod(rest, 60000)
    seconds = f"{rest / 1000:g}s"
    if hours:
        return f"{hours}h{minutes}m{seconds}"
    return f"{minutes}m{seconds}" if minutes else seconds


class FakeGrafana:
    """
    Alert rules and folders in memory: server mutations, pagination, labelSelector, dryRun, 404, 409 on a stale
    resourceVersion and injected responses. Records (method, url, params, body) of every call, and the headers.
    Rule groups as in Grafana 13.4: the interval belongs to the group (default 60s), the AlertRule API ignores the
    sent trigger.interval of grouped rules, only the provisioning rule-group PUT changes it.
    """

    def __init__(self) -> None:
        self.rules: dict[str, dict[str, Any]] = {}
        self.folders: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, Any, Any]] = []
        self.call_headers: list[dict[str, str]] = []
        self.injected: list[list[Any]] = []
        self.ignore_selectors = False
        self.page_size: int | None = None
        self.resource_version = 0
        self.sleeps: list[float] = []
        # (folder uid, group) -> seconds. Dropped when the group has no rules (Grafana deletes empty groups).
        self.group_intervals: dict[tuple[str, str], int] = {}
        # Called after a rule-group PUT was applied, e.g. to simulate a server that loses a change.
        self.after_group_put: Any = None

    def inject(self, method: str, path: str, status_code: int, times: int = 1) -> None:
        """The next `times` matching calls return status_code with a Status body."""
        self.injected.append([method, path, status_code, times])

    def paths(self, method: str | None = None) -> list[tuple[str, str]]:
        return [(call[0], urlsplit(call[1]).path) for call in self.calls if method in (None, call[0])]

    def writes(self) -> list[tuple[str, str]]:
        return [call for call in self.paths() if call[0] != "get"]

    def params(self, method: str) -> list[Any]:
        return [call[2] for call in self.calls if call[0] == method]

    def bodies(self, method: str) -> list[Any]:
        return [call[3] for call in self.calls if call[0] == method]

    def group_paths(self, method: str | None = None) -> list[tuple[str, str]]:
        return [call for call in self.paths(method) if call[1].startswith(GROUPS_PREFIX)]

    def request(self, method: str, url: str, params: Any = None, data: Any = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                headers: dict[str, str] | None = None) -> MagicMock:
        path = urlsplit(url).path
        call = (method, url, copy.deepcopy(params), json.loads(data) if data is not None else None)
        self.calls.append(call)
        self.call_headers.append(dict(headers or {}))
        for injected in self.injected:
            if injected[:2] == [method, path] and injected[3] > 0:
                injected[3] -= 1
                return response(status(injected[2], f"injected {injected[2]}"), injected[2])
        if path.startswith(GROUPS_PREFIX):
            parts = path.split("/")
            if len(parts) == 8 and parts[6] == "rule-groups":
                return self.handle_group(parts[5], parts[7], call, headers or {})
        for prefix, kind in [(RULES_PATH, "AlertRule"), (FOLDERS_PATH, "Folder")]:
            if path == prefix:
                return self.list_items(kind, params or {}) if method == "get" else self.create(kind, call)
            if path.startswith(f"{prefix}/"):
                return self.handle_item(kind, path[len(prefix) + 1:], call)
        return response(status(404, "the server could not find the requested resource"), 404)

    def objects(self, kind: str) -> dict[str, dict[str, Any]]:
        return self.rules if kind == "AlertRule" else self.folders

    def list_items(self, kind: str, params: dict[str, Any]) -> MagicMock:
        items = [self.objects(kind)[name] for name in sorted(self.objects(kind))]
        for requirement in (params.get("labelSelector") or "").split(","):
            if requirement and not self.ignore_selectors:
                key, value = requirement.split("=", 1)
                items = [item for item in items if (item["metadata"].get("labels") or {}).get(key) == value]
        offset = int(params.get("continue") or 0)
        end = offset + (self.page_size or int(params.get("limit") or 500))
        return response({"apiVersion": "v1", "kind": f"{kind}List", "items": items[offset:end],
                         "metadata": {"continue": str(end) if end < len(items) else ""}})

    def create(self, kind: str, call: tuple[str, str, Any, Any]) -> MagicMock:
        params, body = call[2] or {}, call[3]
        name = body["metadata"]["name"]
        if name in self.objects(kind):
            return response(status(409, f"{kind} {name} already exists"), 409)
        labels, annotations = body["metadata"].get("labels") or {}, body["metadata"].get("annotations") or {}
        if AlertRule.GROUP_LABEL_KEY in labels and annotations.get(AlertRule.ALLOW_GROUP_WRITES_ANNOTATION_KEY) != "true":
            return response(status(400, "group labels require the allow-group-writes annotation"), 400)
        stored = self.store(kind, body)
        if params.get("dryRun") != "All":
            self.objects(kind)[name] = stored
        return response(stored, 201)

    def handle_item(self, kind: str, name: str, call: tuple[str, str, Any, Any]) -> MagicMock:
        (method, _, params, body), objects = call, self.objects(kind)
        if name not in objects:
            return response(status(404, f"{kind} {name} not found"), 404)
        dry_run = (params or {}).get("dryRun") == "All"
        if method == "put":
            if body["metadata"].get("resourceVersion") != objects[name]["metadata"]["resourceVersion"]:
                return response(status(409, "the object has been modified"), 409)
            stored = self.store(kind, body)
            if not dry_run:
                objects[name] = stored
            return response(stored)
        if method == "delete":
            if not dry_run:
                del objects[name]
            return response(status(200, "deleted"))
        return response(objects[name])

    def store(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        """
        The object as Grafana 13.4 returns it (seen on a live server): server metadata and annotations, an empty
        provenance, allow-group-writes not stored, the folder label, "for" dropped when 0s, query time ranges in Go
        format ("10m0s"), the server side expressions without datasourceUID and time range, defaults in the models.
        Not seen live, from the requirements: the trigger interval in the longest form, notificationSettings.type added.
        """

        stored = copy.deepcopy(body)
        self.resource_version += 1
        metadata = stored["metadata"]
        metadata.update({"uid": f"uid-{metadata['name']}", "resourceVersion": str(self.resource_version),
                         "generation": self.resource_version, "namespace": "default"})
        if kind != "AlertRule":
            return stored
        annotations = metadata["annotations"]
        annotations.pop(AlertRule.ALLOW_GROUP_WRITES_ANNOTATION_KEY, None)
        annotations.update({"grafana.com/provenance": "", "grafana.app/updatedBy": "user:user-horey",
                            "grafana.app/updatedTimestamp": "2026-01-01T00:00:00Z"})
        metadata.setdefault("labels", {})[AlertRule.FOLDER_LABEL_KEY] = annotations[AlertRule.FOLDER_ANNOTATION_KEY]
        spec = stored["spec"]
        group = metadata["labels"].get(AlertRule.GROUP_LABEL_KEY)
        if group is None:
            spec["trigger"]["interval"] = format_duration(spec["trigger"]["interval"])
        else:
            # Grafana 13.4: a grouped rule gets the group's interval, the sent one is ignored.
            spec["trigger"]["interval"] = format_duration(
                f"{self.group_interval(annotations[AlertRule.FOLDER_ANNOTATION_KEY], group)}s")
        for_duration = spec.pop("for", None)
        if for_duration and AlertRule.parse_duration(for_duration):
            spec["for"] = format_duration(for_duration)
        for expression in spec["expressions"].values():
            if (expression.get("datasourceUID") or expression["model"]["datasource"]["uid"]) == "__expr__":
                expression.pop("datasourceUID", None)
                expression.pop("relativeTimeRange", None)
            else:
                expression["relativeTimeRange"] = {key: go_duration(value)
                                                   for key, value in expression["relativeTimeRange"].items()}
            expression["model"].update({"intervalMs": 1000, "maxDataPoints": 43200})
        if spec.get("notificationSettings"):
            spec["notificationSettings"].setdefault("type", "SimplifiedRouting")
        stored["status"] = {}
        return stored

    def group_rules(self, folder_uid: str, group: str) -> list[dict[str, Any]]:
        """The stored rules of the group, in group-index order."""
        rules = [rule for rule in self.rules.values()
                 if rule["metadata"]["annotations"].get(AlertRule.FOLDER_ANNOTATION_KEY) == folder_uid and
                 rule["metadata"]["labels"].get(AlertRule.GROUP_LABEL_KEY) == group]
        return sorted(rules, key=lambda rule: int(rule["metadata"]["labels"][AlertRule.GROUP_INDEX_LABEL_KEY]))

    def group_interval(self, folder_uid: str, group: str) -> int:
        if not self.group_rules(folder_uid, group):
            self.group_intervals.pop((folder_uid, group), None)
        return self.group_intervals.get((folder_uid, group), DEFAULT_GROUP_INTERVAL_SECONDS)

    def group_body(self, folder_uid: str, group: str) -> dict[str, Any]:
        """The group as GET /api/v1/provisioning/folder/{f}/rule-groups/{g} returns it (a subset of the rule fields)."""
        return {"title": group, "folderUid": folder_uid, "interval": self.group_interval(folder_uid, group), "rules": [
            {"uid": rule["metadata"]["name"], "title": rule["spec"]["title"], "ruleGroup": group, "folderUID": folder_uid,
             "noDataState": rule["spec"]["noDataState"], "execErrState": rule["spec"]["execErrState"],
             "for": rule["spec"].get("for", "0s"), "labels": rule["spec"].get("labels") or {},
             "annotations": rule["spec"].get("annotations") or {}, "isPaused": bool(rule["spec"].get("paused")),
             "provenance": rule["metadata"]["annotations"].get("grafana.com/provenance", "")}
            for rule in self.group_rules(folder_uid, group)]}

    def handle_group(self, folder_uid: str, group: str, call: tuple[str, str, Any, Any],
                     headers: dict[str, str]) -> MagicMock:
        method, body = call[0], call[3]
        if method == "get":
            if not self.group_rules(folder_uid, group):
                return response({"message": "rule group does not exist"}, 404)
            return response(self.group_body(folder_uid, group))
        if method != "put":
            return response({"message": "method not allowed"}, 405)
        interval = body.get("interval")
        if not isinstance(interval, int) or interval <= 0 or interval % AlertRule.BASE_EVALUATION_INTERVAL_SECONDS:
            return response({"message": f"invalid interval {interval!r}"}, 400)
        sent = {rule["uid"]: rule for rule in body.get("rules") or []}
        for rule in self.group_rules(folder_uid, group):
            if rule["metadata"]["name"] not in sent:
                # The PUT replaces the whole group: a rule left out is deleted.
                del self.rules[rule["metadata"]["name"]]
        self.group_intervals[(folder_uid, group)] = interval
        provenance = "" if headers.get("X-Disable-Provenance") == "true" else "api"
        for rule in self.group_rules(folder_uid, group):
            self.resource_version += 1
            rule["metadata"]["resourceVersion"] = str(self.resource_version)
            rule["spec"]["trigger"]["interval"] = format_duration(f"{interval}s")
            if bool(rule["spec"].get("paused")) != bool(sent[rule["metadata"]["name"]].get("isPaused")):
                rule["spec"]["paused"] = bool(sent[rule["metadata"]["name"]].get("isPaused"))
            rule["metadata"]["annotations"]["grafana.com/provenance"] = provenance
        if self.after_group_put is not None:
            self.after_group_put()
        return response(self.group_body(folder_uid, group))

    def seed_rule(self, rule: AlertRule) -> dict[str, Any]:
        self.rules[rule.name] = self.store("AlertRule", rule.generate_create_request())
        return self.rules[rule.name]

    def seed_folder(self, title: str, uid: str, parent_uid: str | None = None) -> None:
        self.folders[uid] = self.store("Folder", Folder.new(title, uid, parent_uid=parent_uid).generate_create_request())


def make_rule(name: str = "rule-horey-1", title: str | None = None, interval: str = "5m",
              receiver: str = "contact-point-horey") -> AlertRule:
    return AlertRule({"metadata": {"name": name}, "spec": {
        "title": title or f"Rule {name}", "trigger": {"interval": interval}, "noDataState": "Ok",
        "execErrState": "Error", "labels": {"severity": "critical"}, "annotations": {"summary": f"No results for {name}"},
        "notificationSettings": {"type": "SimplifiedRouting", "receiver": receiver},
        "expressions": {"A": GrafanaAPI.build_alert_query_expression(DATASOURCE, QUERY, "A", "10m"),
                        "B": GrafanaAPI.build_alert_reduce_expression("B", "A"),
                        "C": GrafanaAPI.build_alert_threshold_expression("C", "B", "lt", [1], source=True)}}})


def placed(rule: AlertRule, folder_uid: str = "folder-horey", group: str | None = "group-horey",
           index: int = 0) -> AlertRule:
    rule.set_folder_uid(folder_uid)
    if group is not None:
        rule.set_group(group, index)
    return rule


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> FakeGrafana:
    fake = FakeGrafana()
    for method in ["get", "post", "put", "delete"]:
        monkeypatch.setattr(f"horey.grafana_api.grafana_api.requests.{method}",
                            lambda url, method=method, params=None, data=None, headers=None, **_:
                            fake.request(method, url, params, data, headers))
    monkeypatch.setattr("horey.grafana_api.grafana_api.time.sleep", fake.sleeps.append)
    return fake


@pytest.fixture(name="api")
def fixture_api(fake: FakeGrafana) -> GrafanaAPI:
    del fake
    return GrafanaAPI(MagicMock(server_address=URL, token="token-horey"))


@pytest.mark.unit
def test_grafana_api_error(api: GrafanaAPI) -> None:
    with pytest.raises(GrafanaAPIError) as error_info:
        api.get(f"{RULES_REQUEST_PATH}/rule-horey-1")
    error = error_info.value
    assert isinstance(error, RuntimeError)
    assert (error.status_code, error.method, error.request_path) == (404, "GET", f"{RULES_REQUEST_PATH}/rule-horey-1")
    assert error.response_text == json.dumps(status(404, "AlertRule rule-horey-1 not found"))
    assert str(error) == f"Request to grafana api returned an error 404, the response is:\n{error.response_text}"
    # Existing callers match substrings of repr(error), e.g. update_dashboard_raw retries when "50" is in it.
    assert "50" in repr(GrafanaAPIError(503, "Service Unavailable", "PUT", "dashboard.grafana.app/v1beta1"))


@pytest.mark.unit
def test_grafana_api_error_hides_credentials(fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="horey")
    api = GrafanaAPI(MagicMock(server_address=URL, token=None, user="user-horey", password="password-horey"))
    api.retry_timeout = 12
    fake.inject("get", f"{RULES_PATH}/rule-horey-1", 503, times=10)
    with pytest.raises(TimeoutError) as timeout_info:
        api.get_alert_rule_raw("rule-horey-1")
    error = timeout_info.value.__cause__
    assert isinstance(error, GrafanaAPIError)
    assert error.status_code == 503
    assert "password-horey" in fake.calls[0][1], "the request URL holds the credentials, they must not leak from it"
    assert len(fake.calls) == 3 and fake.sleeps == [5, 5]
    assert "retrying in 5 seconds" in caplog.text
    for text in [str(error), repr(error), error.request_path, str(timeout_info.value), caplog.text]:
        assert "password-horey" not in text
        assert "user-horey:" not in text


@pytest.mark.unit
@pytest.mark.parametrize("server_address", [URL, f"{URL}/", f"{URL}//"])
@pytest.mark.parametrize("token", ["token-horey", None])
def test_server_address_trailing_slash(fake: FakeGrafana, server_address: str, token: str | None) -> None:
    api = GrafanaAPI(MagicMock(server_address=server_address, token=token, user="user-horey", password="password-horey"))
    api.init_folders()
    url = fake.calls[0][1]
    assert urlsplit(url).path == FOLDERS_PATH
    assert url == (f"{URL}{FOLDERS_PATH}" if token else f"https://user-horey:password-horey@grafana.horey.com{FOLDERS_PATH}")
    assert urlsplit(api.create_request("dashboards/uid/dashboard-horey", old_style=True)).path == \
        "/api/dashboards/uid/dashboard-horey"
    assert api.public_address == URL


@pytest.mark.unit
@pytest.mark.parametrize("method, status_code, accepted", [
    ("get", 201, True), ("get", 202, False), ("post", 202, True), ("post", 204, False), ("put", 201, True),
    ("put", 202, False), ("delete", 202, True), ("delete", 201, False)])
def test_accepted_status_codes(api: GrafanaAPI, fake: FakeGrafana, method: str, status_code: int,
                               accepted: bool) -> None:
    fake.inject(method, "/apis/horey.grafana.app/v1/namespaces/default/things", status_code)
    arguments: list[Any] = [] if method in ["get", "delete"] else [{}]
    if accepted:
        getattr(api, method)("horey.grafana.app/v1/namespaces/default/things", *arguments)
        return
    with pytest.raises(GrafanaAPIError) as error_info:
        getattr(api, method)("horey.grafana.app/v1/namespaces/default/things", *arguments)
    assert error_info.value.status_code == status_code


@pytest.mark.unit
def test_params_are_sent_as_query_parameters(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule()))
    api.get(RULES_REQUEST_PATH, params={"labelSelector": "grafana.com/group=group-horey"})
    api.delete(f"{RULES_REQUEST_PATH}/rule-horey-1", params={"dryRun": "All"})
    assert [(call[1], call[2]) for call in fake.calls] == [
        (f"{URL}{RULES_PATH}", {"labelSelector": "grafana.com/group=group-horey"}),
        (f"{URL}{RULES_PATH}/rule-horey-1", {"dryRun": "All"})]


@pytest.mark.unit
def test_get_paginated_items_follows_continue(api: GrafanaAPI, fake: FakeGrafana) -> None:
    for index in range(3):
        fake.seed_rule(placed(make_rule(f"rule-horey-{index}"), index=index))
    fake.seed_rule(placed(make_rule("rule-horey-other"), group="group-horey-other"))
    items = api.get_paginated_items(RULES_REQUEST_PATH, params={"labelSelector": "grafana.com/group=group-horey"},
                                    page_size=2)
    assert [item["metadata"]["name"] for item in items] == ["rule-horey-0", "rule-horey-1", "rule-horey-2"]
    assert fake.paths() == [("get", RULES_PATH)] * 2
    assert fake.params("get") == [{"limit": 2, "labelSelector": "grafana.com/group=group-horey"},
                                  {"limit": 2, "labelSelector": "grafana.com/group=group-horey", "continue": "2"}]


@pytest.mark.unit
def test_init_alert_rules_selector_and_client_side_filter(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-1")))
    fake.seed_rule(placed(make_rule("rule-horey-other-group"), group="group-horey-other"))
    fake.seed_rule(placed(make_rule("rule-horey-other-folder"), folder_uid="folder-horey-other"))
    fake.seed_rule(placed(make_rule("rule-horey-ungrouped"), group=None))
    fake.ignore_selectors = True
    rules = api.init_alert_rules(folder_uid="folder-horey", group="group-horey")
    assert fake.params("get") == [{"limit": 500, "labelSelector": "grafana.app/folder=folder-horey,grafana.com/group=group-horey"}]
    assert [rule.name for rule in rules] == ["rule-horey-1"]
    assert api.alert_rules == rules
    assert isinstance(rules[0], AlertRule) and rules[0].resource_version
    assert [rule.name for rule in api.init_alert_rules(folder_uid="folder-horey")] == \
        ["rule-horey-1", "rule-horey-other-group", "rule-horey-ungrouped"]
    assert fake.params("get")[-1] == {"limit": 500, "labelSelector": "grafana.app/folder=folder-horey"}
    assert [rule.name for rule in api.init_alert_rules(group="group-horey")] == ["rule-horey-1", "rule-horey-other-folder"]
    assert fake.params("get")[-1] == {"limit": 500, "labelSelector": "grafana.com/group=group-horey"}
    assert len(api.init_alert_rules()) == 4
    assert fake.params("get")[-1] == {"limit": 500}


@pytest.mark.unit
@pytest.mark.parametrize("arguments", [{"folder_uid": "folder/horey"}, {"group": "group horey"}, {"group": "-group-horey"},
                                       {"folder_uid": "f" * 64}])
def test_init_alert_rules_invalid_label_value_raises(api: GrafanaAPI, fake: FakeGrafana, arguments: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="label value"):
        api.init_alert_rules(**arguments)
    assert not fake.calls


@pytest.mark.unit
def test_provision_alert_rule_creates(api: GrafanaAPI, fake: FakeGrafana) -> None:
    desired = placed(make_rule())
    expected_body = desired.generate_create_request()
    assert api.provision_alert_rule(desired) == "created"
    assert fake.paths() == [("get", f"{RULES_PATH}/rule-horey-1"), ("post", RULES_PATH)]
    assert fake.calls[1][1] == f"{URL}{RULES_PATH}"
    assert fake.bodies("post") == [expected_body]
    assert fake.params("post") == [None]
    assert desired.resource_version == fake.rules["rule-horey-1"]["metadata"]["resourceVersion"]


@pytest.mark.unit
def test_provision_alert_rule_unchanged(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule()))
    desired = placed(make_rule())
    assert api.provision_alert_rule(desired) == "unchanged"
    assert not fake.writes()
    assert desired.resource_version == "1"


@pytest.mark.unit
def test_provision_alert_rule_updates(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed_rule(placed(make_rule()))
    desired = placed(make_rule(receiver="contact-point-horey-2"))
    assert api.provision_alert_rule(desired) == "updated"
    assert fake.paths() == [("get", f"{RULES_PATH}/rule-horey-1"), ("put", f"{RULES_PATH}/rule-horey-1")]
    body = fake.bodies("put")[0]
    assert body["metadata"]["resourceVersion"] == "1"
    assert body["metadata"]["annotations"]["grafana.com/provenance"] == ""
    assert body["spec"] == make_rule(receiver="contact-point-horey-2").spec
    assert fake.rules["rule-horey-1"]["spec"]["notificationSettings"]["receiver"] == "contact-point-horey-2"
    assert desired.resource_version == "2"
    assert "differs in: spec.notificationSettings.receiver\n" in caplog.text
    assert "contact-point-horey-2" not in caplog.text, "only the paths are logged, not the values"


@pytest.mark.unit
def test_provision_alert_rule_logs_moves(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed_rule(placed(make_rule(), group="group-horey-old"))
    assert api.provision_alert_rule(placed(make_rule())) == "updated"
    assert "Moving rule rule-horey-1 from folder/group folder-horey/group-horey-old to folder-horey/group-horey" in caplog.text
    assert fake.rules["rule-horey-1"]["metadata"]["labels"]["grafana.com/group"] == "group-horey"


@pytest.mark.unit
def test_provision_alert_rule_conflict_rereads_and_retries(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule()))
    fake.inject("put", f"{RULES_PATH}/rule-horey-1", 409)
    assert api.provision_alert_rule(placed(make_rule(title="Rule Horey renamed"))) == "updated"
    assert [method for method, _ in fake.paths()] == ["get", "put", "get", "put"]
    assert fake.rules["rule-horey-1"]["spec"]["title"] == "Rule Horey renamed"


@pytest.mark.unit
def test_provision_alert_rule_conflict_resolved_by_reread(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule()))
    fake.inject("put", f"{RULES_PATH}/rule-horey-1", 409)
    original_request = fake.request

    def request(method: str, url: str, params: Any = None, data: Any = None, headers: Any = None) -> MagicMock:
        ret = original_request(method, url, params, data, headers)
        if method == "put":
            # Someone else applied the same change meanwhile.
            fake.rules["rule-horey-1"]["spec"]["title"] = "Rule Horey renamed"
        return ret

    fake.request = request  # type: ignore[method-assign]
    assert api.provision_alert_rule(placed(make_rule(title="Rule Horey renamed"))) == "unchanged"
    assert [method for method, _ in fake.paths()] == ["get", "put", "get"]


@pytest.mark.unit
def test_provision_alert_rule_conflict_three_times_raises(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule()))
    fake.inject("put", f"{RULES_PATH}/rule-horey-1", 409, times=3)
    with pytest.raises(GrafanaAPIError) as error_info:
        api.provision_alert_rule(placed(make_rule(title="Rule Horey renamed")))
    assert error_info.value.status_code == 409
    assert [method for method, _ in fake.paths()] == ["get", "put"] * 3
    assert fake.rules["rule-horey-1"]["spec"]["title"] == "Rule rule-horey-1"


@pytest.mark.unit
def test_provision_alert_rule_create_conflict_rereads(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.inject("post", RULES_PATH, 409)
    fake.inject("get", f"{RULES_PATH}/rule-horey-1", 404)
    fake.seed_rule(placed(make_rule(title="Rule Horey created concurrently")))
    assert api.provision_alert_rule(placed(make_rule())) == "updated"
    assert [method for method, _ in fake.paths()] == ["get", "post", "get", "put"]


@pytest.mark.unit
def test_provision_alert_rule_retries_server_errors(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.inject("get", f"{RULES_PATH}/rule-horey-1", 503, times=2)
    assert api.provision_alert_rule(placed(make_rule())) == "created"
    assert [method for method, _ in fake.paths()] == ["get", "get", "get", "post"]
    assert fake.sleeps == [5, 5]


@pytest.mark.unit
def test_server_error_retries_time_out(api: GrafanaAPI, fake: FakeGrafana) -> None:
    api.retry_timeout, api.retry_sleep_time = 20, 5
    fake.inject("post", RULES_PATH, 500, times=100)
    with pytest.raises(TimeoutError, match="did not succeed in 20 seconds, last error: Request to grafana api returned an error 500"):
        api.create_alert_rule_raw(placed(make_rule()).generate_create_request())
    assert fake.sleeps == [5, 5, 5, 5]
    assert len(fake.paths("post")) == 5


@pytest.mark.unit
@pytest.mark.parametrize("status_code", [400, 403, 404, 422])
def test_client_errors_are_not_retried(api: GrafanaAPI, fake: FakeGrafana, status_code: int) -> None:
    fake.inject("post", RULES_PATH, status_code)
    with pytest.raises(GrafanaAPIError) as error_info:
        api.create_alert_rule_raw(placed(make_rule()).generate_create_request())
    assert error_info.value.status_code == status_code
    assert not fake.sleeps


@pytest.mark.unit
def test_provision_alert_rule_dry_run(api: GrafanaAPI, fake: FakeGrafana) -> None:
    desired = placed(make_rule())
    assert api.provision_alert_rule(desired, dry_run=True) == "created"
    assert fake.params("post") == [{"dryRun": "All"}]
    assert not fake.rules
    assert desired.resource_version is None

    fake.seed_rule(placed(make_rule()))
    assert api.provision_alert_rule(placed(make_rule(title="Rule Horey renamed")), dry_run=True) == "updated"
    assert fake.params("put") == [{"dryRun": "All"}]
    assert fake.rules["rule-horey-1"]["spec"]["title"] == "Rule rule-horey-1"


@pytest.mark.unit
def test_provision_alert_rule_invalid_rule_raises_before_requests(api: GrafanaAPI, fake: FakeGrafana) -> None:
    with pytest.raises(ValueError, match="folder uid annotation"):
        api.provision_alert_rule(make_rule())
    assert not fake.calls


@pytest.mark.unit
def test_update_alert_rule_raw_requires_resource_version(api: GrafanaAPI, fake: FakeGrafana) -> None:
    with pytest.raises(ValueError, match="resourceVersion"):
        api.update_alert_rule_raw(placed(make_rule()).generate_create_request())
    assert not fake.calls


@pytest.mark.unit
def test_provision_alert_rules(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed_rule(placed(make_rule("rule-horey-1"), index=0))
    fake.seed_rule(placed(make_rule("rule-horey-2"), index=1))
    fake.seed_rule(placed(make_rule("rule-horey-stale"), index=2))
    desired = [make_rule("rule-horey-1"), make_rule("rule-horey-2", receiver="contact-point-horey-2"),
               make_rule("rule-horey-3")]
    assert api.provision_alert_rules(desired, "folder-horey", "group-horey") == {
        "created": ["rule-horey-3"], "updated": ["rule-horey-2"], "unchanged": ["rule-horey-1"],
        "deleted": ["rule-horey-stale"], "group_interval_updated": ["group-horey"]}
    assert sorted(fake.rules) == ["rule-horey-1", "rule-horey-2", "rule-horey-3"]
    assert fake.writes() == [("put", f"{RULES_PATH}/rule-horey-2"), ("post", RULES_PATH),
                             ("delete", f"{RULES_PATH}/rule-horey-stale"), ("put", GROUP_PATH)]
    assert fake.group_intervals[("folder-horey", "group-horey")] == 300
    assert ("Provisioned alert rules folder=folder-horey group=group-horey: created=1 updated=1 unchanged=1 deleted=1 "
            "group_interval_updated=1" in caplog.text)
    # Second run: nothing to do.
    writes_before = len(fake.writes())
    assert api.provision_alert_rules(desired, "folder-horey", "group-horey") == {
        "created": [], "updated": [], "unchanged": ["rule-horey-1", "rule-horey-2", "rule-horey-3"], "deleted": [],
        "group_interval_updated": []}
    assert len(fake.writes()) == writes_before


@pytest.mark.unit
def test_provision_alert_rules_group_index_follows_list_order(api: GrafanaAPI, fake: FakeGrafana) -> None:
    desired = [make_rule("rule-horey-b"), make_rule("rule-horey-a"), make_rule("rule-horey-c")]
    assert api.provision_alert_rules(desired, "folder-horey", "group-horey")["created"] == \
        ["rule-horey-b", "rule-horey-a", "rule-horey-c"]
    for index, body in enumerate(fake.bodies("post")):
        assert body["metadata"]["name"] == desired[index].name
        assert body["metadata"]["labels"] == {"grafana.com/group": "group-horey", "grafana.com/group-index": str(index)}
        assert body["metadata"]["annotations"] == {"grafana.app/folder": "folder-horey",
                                                   "alerting.grafana.app/allow-group-writes": "true"}
    assert [rule.group_index for rule in desired] == [0, 1, 2]

    # Reordered: the indexes follow the new order.
    reordered = [make_rule("rule-horey-c"), make_rule("rule-horey-b"), make_rule("rule-horey-a")]
    assert api.provision_alert_rules(reordered, "folder-horey", "group-horey")["updated"] == \
        ["rule-horey-c", "rule-horey-b", "rule-horey-a"]
    assert {name: fake.rules[name]["metadata"]["labels"]["grafana.com/group-index"] for name in fake.rules} == \
        {"rule-horey-c": "0", "rule-horey-b": "1", "rule-horey-a": "2"}


@pytest.mark.unit
def test_provision_alert_rules_same_interval_in_another_form(api: GrafanaAPI, fake: FakeGrafana) -> None:
    desired = [make_rule("rule-horey-1", interval="5m"), make_rule("rule-horey-2", interval="300s")]
    assert api.provision_alert_rules(desired, "folder-horey", "group-horey")["created"] == ["rule-horey-1", "rule-horey-2"]
    assert fake.writes() == [("post", RULES_PATH), ("post", RULES_PATH), ("put", GROUP_PATH)]
    assert fake.bodies("put")[-1]["interval"] == 300
    # "300s" is the group's "5m": no write.
    desired = [make_rule("rule-horey-1", interval="300s"), make_rule("rule-horey-2", interval="300s")]
    assert api.provision_alert_rules(desired, "folder-horey", "group-horey")["unchanged"] == ["rule-horey-1", "rule-horey-2"]
    assert len(fake.writes()) == 3


@pytest.mark.unit
@pytest.mark.parametrize("seeded, desired, raises", [
    (None, [make_rule("rule-horey-1"), make_rule("rule-horey-1", title="Other")], (ValueError, "names must be unique")),
    (None, [make_rule("rule-horey-1", title="Same"), make_rule("rule-horey-2", title="Same")],
     (ValueError, "titles must be unique")),
    (None, [make_rule("rule-horey-1"), make_rule("rule-horey-2", interval="1m")], (ValueError, "same trigger.interval")),
    (None, [make_rule("rule-horey-1"), make_rule("rule horey 2")], (ValueError, "metadata.name must match")),
    ({"group": "group-horey-other"}, [make_rule("rule-horey-new"), make_rule("rule-horey-1")],
     (RuntimeError, "exists in folder 'folder-horey' group 'group-horey-other'")),
    ({"folder_uid": "folder-horey-other"}, [make_rule("rule-horey-1")],
     (RuntimeError, "exists in folder 'folder-horey-other' group 'group-horey'")),
    ({"group": None}, [make_rule("rule-horey-1")], (RuntimeError, "exists in folder 'folder-horey' group 'None'")),
], ids=["duplicate names", "duplicate titles", "mixed intervals", "invalid rule", "other group", "other folder",
        "ungrouped"])
def test_provision_alert_rules_raises_before_any_write(api: GrafanaAPI, fake: FakeGrafana, seeded: dict[str, Any] | None,
                                                       desired: list[AlertRule], raises: tuple[type[Exception], str]) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-stale")))
    if seeded is not None:
        fake.seed_rule(placed(make_rule("rule-horey-1"), **seeded))
    rules_before = copy.deepcopy(fake.rules)
    with pytest.raises(raises[0], match=raises[1]):
        api.provision_alert_rules(copy.deepcopy(desired), "folder-horey", "group-horey")
    assert not fake.writes()
    assert fake.rules == rules_before


@pytest.mark.unit
@pytest.mark.parametrize("folder_uid, group", [("", "group-horey"), ("folder-horey", ""), ("folder/horey", "group-horey"),
                                               ("folder-horey", "g" * 64), ("folder-horey", None)])
def test_provision_alert_rules_invalid_arguments(api: GrafanaAPI, fake: FakeGrafana, folder_uid: str, group: str) -> None:
    with pytest.raises(ValueError, match="label value"):
        api.provision_alert_rules([make_rule()], folder_uid, group)
    assert not fake.calls


@pytest.mark.unit
def test_provision_alert_rules_never_deletes_rules_of_other_groups(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.ignore_selectors = True
    fake.seed_rule(placed(make_rule("rule-horey-other-group"), group="group-horey-other"))
    fake.seed_rule(placed(make_rule("rule-horey-other-folder"), folder_uid="folder-horey-other"))
    fake.seed_rule(placed(make_rule("rule-horey-ungrouped"), group=None))
    assert api.provision_alert_rules([make_rule("rule-horey-1")], "folder-horey", "group-horey")["deleted"] == []
    assert sorted(fake.rules) == ["rule-horey-1", "rule-horey-other-folder", "rule-horey-other-group", "rule-horey-ungrouped"]
    assert not fake.paths("delete")


@pytest.mark.unit
def test_provision_alert_rules_checks_owner_before_delete(api: GrafanaAPI, fake: FakeGrafana, monkeypatch: pytest.MonkeyPatch,
                                                          caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    foreign = fake.seed_rule(placed(make_rule("rule-horey-other-group"), group="group-horey-other"))
    # A listing that wrongly includes another group's rule.
    monkeypatch.setattr(api, "init_alert_rules", lambda **_: [AlertRule(foreign)])
    assert api.provision_alert_rules([], "folder-horey", "group-horey")["deleted"] == []
    assert "rule-horey-other-group" in fake.rules
    assert "Not deleting alert rule 'rule-horey-other-group'" in caplog.text


@pytest.mark.unit
def test_provision_alert_rules_empty_deletes_the_group(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed_rule(placed(make_rule("rule-horey-1"), index=0))
    fake.seed_rule(placed(make_rule("rule-horey-2"), index=1))
    fake.seed_rule(placed(make_rule("rule-horey-other"), group="group-horey-other"))
    assert api.provision_alert_rules([], "folder-horey", "group-horey") == {
        "created": [], "updated": [], "unchanged": [], "deleted": ["rule-horey-1", "rule-horey-2"],
        "group_interval_updated": []}
    assert list(fake.rules) == ["rule-horey-other"]
    assert not fake.group_paths(), "a deleted group gets no interval read or write"
    assert any(record.levelno == logging.WARNING and "deleting all 2 rules of the group" in record.getMessage()
               for record in caplog.records)


@pytest.mark.unit
def test_provision_alert_rules_empty_without_delete_stale_raises(api: GrafanaAPI, fake: FakeGrafana) -> None:
    with pytest.raises(ValueError, match="delete_stale=True"):
        api.provision_alert_rules([], "folder-horey", "group-horey", delete_stale=False)
    assert not fake.calls


@pytest.mark.unit
def test_provision_alert_rules_keeps_stale_without_delete_stale(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-stale"), index=1))
    assert api.provision_alert_rules([make_rule("rule-horey-1")], "folder-horey", "group-horey", delete_stale=False) == {
        "created": ["rule-horey-1"], "updated": [], "unchanged": [], "deleted": [], "group_interval_updated": ["group-horey"]}
    assert "rule-horey-stale" in fake.rules
    assert [rule["uid"] for rule in fake.bodies("put")[-1]["rules"]] == ["rule-horey-1", "rule-horey-stale"]


@pytest.mark.unit
def test_provision_alert_rules_dry_run(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-stale")))
    rules_before = copy.deepcopy(fake.rules)
    assert api.provision_alert_rules([make_rule("rule-horey-1")], "folder-horey", "group-horey", dry_run=True) == {
        "created": ["rule-horey-1"], "updated": [], "unchanged": [], "deleted": ["rule-horey-stale"],
        "group_interval_updated": ["group-horey"]}
    assert fake.rules == rules_before
    assert all(params == {"dryRun": "All"} for params in fake.params("post") + fake.params("delete"))
    assert fake.group_paths() == [("get", GROUP_PATH)], "dry run: the group is only read"
    assert ("folder-horey", "group-horey") not in fake.group_intervals


@pytest.mark.unit
def test_provision_alert_rules_new_group_gets_the_interval(api: GrafanaAPI, fake: FakeGrafana) -> None:
    desired = [make_rule("rule-horey-1"), make_rule("rule-horey-2")]
    assert api.provision_alert_rules(desired, "folder-horey", "group-horey") == {
        "created": ["rule-horey-1", "rule-horey-2"], "updated": [], "unchanged": [], "deleted": [],
        "group_interval_updated": ["group-horey"]}
    assert fake.group_paths("put") == [("put", GROUP_PATH)]
    put_index = [index for index, call in enumerate(fake.calls) if call[0] == "put"][0]
    assert fake.call_headers[put_index].get("X-Disable-Provenance") == "true"
    assert fake.call_headers[put_index].get("Authorization") == "Bearer token-horey", "merged over the defaults"
    assert fake.group_intervals[("folder-horey", "group-horey")] == 300
    assert {rule["spec"]["trigger"]["interval"] for rule in fake.rules.values()} == {"5m"}
    assert {rule["metadata"]["annotations"]["grafana.com/provenance"] for rule in fake.rules.values()} == {""}


@pytest.mark.unit
def test_provision_alert_rules_existing_group_at_60s(api: GrafanaAPI, fake: FakeGrafana) -> None:
    for index in range(2):
        fake.seed_rule(placed(make_rule(f"rule-horey-{index}"), index=index))
    assert {rule["spec"]["trigger"]["interval"] for rule in fake.rules.values()} == {"1m"}
    result = api.provision_alert_rules([make_rule("rule-horey-0"), make_rule("rule-horey-1")], "folder-horey", "group-horey")
    assert result["unchanged"] == ["rule-horey-0", "rule-horey-1"], "the interval is not a per rule difference"
    assert result["group_interval_updated"] == ["group-horey"]
    assert fake.writes() == [("put", GROUP_PATH)]
    assert fake.bodies("put")[0]["interval"] == 300


@pytest.mark.unit
def test_provision_alert_rules_existing_group_at_300s_is_idempotent(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-0"), index=0))
    fake.group_intervals[("folder-horey", "group-horey")] = 300
    result = api.provision_alert_rules([make_rule("rule-horey-0")], "folder-horey", "group-horey")
    assert result == {"created": [], "updated": [], "unchanged": ["rule-horey-0"], "deleted": [], "group_interval_updated": []}
    assert not fake.writes()
    assert fake.group_paths() == [("get", GROUP_PATH)]


@pytest.mark.unit
def test_group_interval_put_body_is_the_get_body(api: GrafanaAPI, fake: FakeGrafana) -> None:
    for index in range(3):
        fake.seed_rule(placed(make_rule(f"rule-horey-{index}"), index=index))
    fake.rules["rule-horey-1"]["spec"]["paused"] = True
    before = fake.group_body("folder-horey", "group-horey")
    assert api.provision_alert_rule_group_interval("folder-horey", "group-horey", "5m") == "updated"
    body = fake.bodies("put")[0]
    assert body == {**before, "interval": 300}
    assert [rule["uid"] for rule in body["rules"]] == ["rule-horey-0", "rule-horey-1", "rule-horey-2"]
    assert fake.rules["rule-horey-1"]["spec"]["paused"] is True
    assert sorted(fake.rules) == ["rule-horey-0", "rule-horey-1", "rule-horey-2"]
    assert {rule["metadata"]["annotations"]["grafana.com/provenance"] for rule in fake.rules.values()} == {""}


@pytest.mark.unit
def test_group_interval_dry_run_logs_and_writes_nothing(api: GrafanaAPI, fake: FakeGrafana,
                                                        caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed_rule(placed(make_rule()))
    assert api.provision_alert_rule_group_interval("folder-horey", "group-horey", "5m", dry_run=True) == "dry_run"
    assert not fake.writes()
    assert "Dry run: Alert rule group folder-horey/group-horey interval 60s -> 300s" in caplog.text


@pytest.mark.unit
def test_group_interval_new_group_dry_run(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    result = api.provision_alert_rules([make_rule()], "folder-horey", "group-horey", dry_run=True)
    assert result["created"] == ["rule-horey-1"] and result["group_interval_updated"] == []
    assert fake.group_paths() == [("get", GROUP_PATH)]
    assert "its interval would be set after the rules are created" in caplog.text


@pytest.mark.unit
def test_group_interval_missing_group(api: GrafanaAPI, fake: FakeGrafana) -> None:
    assert api.provision_alert_rule_group_interval("folder-horey", "group-horey", "5m") == "missing"
    assert not fake.writes()


@pytest.mark.unit
@pytest.mark.parametrize("break_it, message", [
    (lambda fake: fake.group_intervals.update({("folder-horey", "group-horey"): 60}), "interval 60s"),
    (lambda fake: fake.rules.pop("rule-horey-1"), "rules ['rule-horey-0']"),
], ids=["interval not applied", "rule missing"])
def test_group_interval_check_after_put_fails(api: GrafanaAPI, fake: FakeGrafana, break_it: Any, message: str) -> None:
    for index in range(2):
        fake.seed_rule(placed(make_rule(f"rule-horey-{index}"), index=index))
    fake.after_group_put = lambda: break_it(fake)
    with pytest.raises(RuntimeError, match=r"check after the interval update failed: expected interval 300s and rules "
                                           r"\['rule-horey-0', 'rule-horey-1'\], got .*" + message.replace("[", r"\[").replace("]", r"\]")):
        api.provision_alert_rule_group_interval("folder-horey", "group-horey", "5m")


@pytest.mark.unit
@pytest.mark.parametrize("arguments, match", [
    (("folder/horey", "group-horey", "5m"), "label value"),
    (("folder-horey", "group horey", "5m"), "label value"),
    (("folder-horey", "group-horey", "5 minutes"), "Invalid duration"),
    (("folder-horey", "group-horey", "0s"), "more than 0"),
    (("folder-horey", "group-horey", "15s"), "multiple of 10s"),
])
def test_group_interval_invalid_arguments(api: GrafanaAPI, fake: FakeGrafana, arguments: tuple[str, str, str],
                                          match: str) -> None:
    with pytest.raises(ValueError, match=match):
        api.provision_alert_rule_group_interval(*arguments)
    assert not fake.calls


@pytest.mark.unit
def test_group_interval_retries_server_errors(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule()))
    fake.inject("get", GROUP_PATH, 503)
    fake.inject("put", GROUP_PATH, 502)
    assert api.provision_alert_rule_group_interval("folder-horey", "group-horey", "5m") == "updated"
    assert fake.sleeps == [5, 5]
    assert fake.group_intervals[("folder-horey", "group-horey")] == 300


@pytest.mark.unit
def test_provision_alert_rules_keeps_manual_pause(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-1")))
    fake.group_intervals[("folder-horey", "group-horey")] = 300
    fake.rules["rule-horey-1"]["spec"]["paused"] = True
    assert api.provision_alert_rules([make_rule("rule-horey-1")], "folder-horey", "group-horey")["unchanged"] == ["rule-horey-1"]
    assert not fake.writes()
    # An update caused by another field keeps the pause.
    assert api.provision_alert_rules([make_rule("rule-horey-1", receiver="contact-point-horey-2")], "folder-horey",
                                     "group-horey")["updated"] == ["rule-horey-1"]
    assert fake.bodies("put")[-1]["spec"]["paused"] is True
    assert fake.rules["rule-horey-1"]["spec"]["paused"] is True


@pytest.mark.unit
def test_provision_alert_rules_explicit_paused_false_unpauses(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-1")))
    fake.group_intervals[("folder-horey", "group-horey")] = 300
    fake.rules["rule-horey-1"]["spec"]["paused"] = True
    desired = make_rule("rule-horey-1")
    desired.spec["paused"] = False
    assert api.provision_alert_rules([desired], "folder-horey", "group-horey")["updated"] == ["rule-horey-1"]
    assert fake.rules["rule-horey-1"]["spec"]["paused"] is False


@pytest.mark.unit
def test_provision_alert_rule_ungrouped_compares_the_interval(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule(interval="1m"), group=None))
    assert api.provision_alert_rule(placed(make_rule(interval="5m"), group=None)) == "updated"
    assert fake.rules["rule-horey-1"]["spec"]["trigger"]["interval"] == "5m"
    assert not fake.group_paths()


@pytest.mark.unit
def test_delete_alert_rule(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_rule(placed(make_rule("rule-horey-1")))
    assert api.delete_alert_rule("rule-horey-1") is True
    assert "rule-horey-1" not in fake.rules
    fake.inject("delete", f"{RULES_PATH}/rule-horey-2", 202)
    assert api.delete_alert_rule("rule-horey-2") is True
    assert api.delete_alert_rule("rule-horey-missing") is False
    fake.seed_rule(placed(make_rule("rule-horey-3")))
    assert api.delete_alert_rule("rule-horey-3", dry_run=True) is True
    assert "rule-horey-3" in fake.rules
    assert fake.params("delete") == [None, None, None, {"dryRun": "All"}]


@pytest.mark.unit
@pytest.mark.parametrize("name", ["", "rule horey", "../folders", "rule-horey/1", "r" * 41])
def test_alert_rule_name_is_validated_before_the_request(api: GrafanaAPI, fake: FakeGrafana, name: str) -> None:
    for call in [api.get_alert_rule_raw, api.delete_alert_rule]:
        with pytest.raises(ValueError, match="Invalid alert rule name"):
            call(name)
    assert not fake.calls


@pytest.mark.unit
def test_init_folders_uses_v1_and_paginates(api: GrafanaAPI, fake: FakeGrafana) -> None:
    for index in range(3):
        fake.seed_folder(f"Folder Horey {index}", f"folder-horey-{index}")
    fake.page_size = 2
    folders = api.init_folders()
    assert [folder.metadata["name"] for folder in folders] == ["folder-horey-0", "folder-horey-1", "folder-horey-2"]
    assert all(isinstance(folder, Folder) for folder in folders)
    assert api.folders == folders
    assert fake.paths() == [("get", FOLDERS_PATH)] * 2
    assert fake.params("get")[1]["continue"] == "2"


@pytest.mark.unit
def test_provision_folder_found(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_folder("Folder Horey", "folder-horey")
    fake.seed_folder("Folder Horey Parent", "folder-horey-parent")
    fake.seed_folder("Folder Horey", "folder-horey-child", parent_uid="folder-horey-parent")
    assert api.provision_folder("Folder Horey") == "folder-horey"
    assert api.provision_folder("Folder Horey", parent_uid="folder-horey-parent") == "folder-horey-child"
    assert api.provision_folder("Folder Horey", uid="folder-horey-other") == "folder-horey"
    assert not fake.writes()


@pytest.mark.unit
def test_provision_folder_creates(api: GrafanaAPI, fake: FakeGrafana) -> None:
    assert api.provision_folder("Folder Horey") == "folder-horey"
    assert fake.paths() == [("get", FOLDERS_PATH), ("get", f"{FOLDERS_PATH}/folder-horey"), ("post", FOLDERS_PATH)]
    assert fake.bodies("post") == [{"apiVersion": "folder.grafana.app/v1", "kind": "Folder",
                                    "metadata": {"name": "folder-horey"}, "spec": {"title": "Folder Horey"}}]
    assert api.provision_folder("Folder Horey Child", uid="folder-horey-child", parent_uid="folder-horey",
                                description="Description Horey") == "folder-horey-child"
    assert fake.bodies("post")[1] == {"apiVersion": "folder.grafana.app/v1", "kind": "Folder",
                                      "metadata": {"name": "folder-horey-child",
                                                   "annotations": {"grafana.app/folder": "folder-horey"}},
                                      "spec": {"title": "Folder Horey Child", "description": "Description Horey"}}
    assert sorted(fake.folders) == ["folder-horey", "folder-horey-child"]


@pytest.mark.unit
def test_provision_folder_found_by_uid_when_not_listed(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_folder("Folder Horey", "folder-horey", parent_uid="folder-horey-parent")
    fake.inject("get", FOLDERS_PATH, 200)
    assert api.provision_folder("Folder Horey", parent_uid="folder-horey-parent") == "folder-horey"
    assert not fake.writes()


@pytest.mark.unit
def test_provision_folder_duplicate_titles_raise(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed_folder("Folder Horey", "folder-horey-1")
    fake.seed_folder("Folder Horey", "folder-horey-2")
    with pytest.raises(RuntimeError, match="Found 2 folders titled 'Folder Horey'"):
        api.provision_folder("Folder Horey")
    assert not fake.writes()


@pytest.mark.unit
@pytest.mark.parametrize("uid", ["folder-horey", None])
def test_provision_folder_uid_used_by_another_folder_raises(api: GrafanaAPI, fake: FakeGrafana, uid: str | None) -> None:
    fake.seed_folder("Other Horey", "folder-horey")
    with pytest.raises(RuntimeError, match="Folder uid 'folder-horey' is used by folder 'Other Horey'"):
        api.provision_folder("Folder Horey", uid=uid)
    assert not fake.writes()


@pytest.mark.unit
def test_provision_folder_invalid_uid_raises(api: GrafanaAPI, fake: FakeGrafana) -> None:
    with pytest.raises(ValueError, match="Invalid folder uid"):
        api.provision_folder("Folder Horey", uid="folder horey")
    assert not fake.writes()


@pytest.mark.unit
def test_provision_folder_retries_server_errors(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.inject("get", FOLDERS_PATH, 502)
    fake.inject("post", FOLDERS_PATH, 504)
    assert api.provision_folder("Folder Horey") == "folder-horey"
    assert fake.sleeps == [5, 5]
    assert "folder-horey" in fake.folders


@pytest.mark.unit
def test_provision_dashboard_folder_creates_missing_folder(api: GrafanaAPI, fake: FakeGrafana) -> None:
    dashboard = Dashboard({"metadata": {"annotations": {"grafana.app/folder": "Folder Horey"}},
                           "spec": {"title": "Dashboard Horey"}})
    assert api.provision_dashboard_folder(dashboard) == "folder-horey"
    assert fake.folders["folder-horey"]["spec"]["title"] == "Folder Horey"
    assert api.provision_dashboard_folder(dashboard) == "folder-horey"
    assert len(fake.paths("post")) == 1
    assert api.provision_dashboard_folder(Dashboard({"metadata": {"annotations": {}}, "spec": {}})) is None
