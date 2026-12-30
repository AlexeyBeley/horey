"""
Testing horey.grafana_api contact point (receiver) provisioning. Offline: requests get/post/put/delete are patched with
an in-memory fake of the Grafana App Platform API notifications.alerting.grafana.app/v1beta1, built from the Grafana 13.4
contract in the requirements (section 3). Like the real server, the fake ignores dryRun: it writes.
"""

import copy
import json
import logging
import re
from typing import Any, Iterator
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest

from horey.grafana_api.grafana_api import GrafanaAPI, GrafanaAPIError
from horey.grafana_api.receiver import Receiver

# pylint: disable= missing-function-docstring

URL = "https://grafana.horey.com"
RECEIVERS_REQUEST_PATH = "notifications.alerting.grafana.app/v1beta1/namespaces/default/receivers"
RECEIVERS_PATH = f"/apis/{RECEIVERS_REQUEST_PATH}"
TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:topic-horey"
MESSAGE = '{{ coll.Dict "status" .Status "alerts" (len .Alerts) | data.ToJSON }}'
SECRET = "password-horey"
ACCESS_KEY = "access-key-horey"
EMAIL = {"type": "email", "settings": {"addresses": "user-horey@horey.com"}}
DEFAULT_TITLE = "contact-point-horey-default"
# Made by an older Grafana version: base64url of the title.
LEGACY_UID = "Y29udGFjdC1wb2ludC1ob3JleQ"
# The fake server's own checks, independent of the code under test.
DNS_1123_SUBDOMAIN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$")
SECURE_PATHS = {"sns": ("sigv4.access_key", "sigv4.secret_key")}
KNOWN_TYPES = ("sns", "email", "webhook")
PROVENANCE_KEY = "grafana.com/provenance"


def response(payload: Any, status_code: int = 200) -> MagicMock:
    ret = MagicMock()
    ret.status_code = status_code
    ret.json.return_value = copy.deepcopy(payload)
    ret.text = json.dumps(payload)
    ret.raw = f"<raw response {status_code}>"
    return ret


def status(code: int, message: str) -> dict[str, Any]:
    return {"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Success" if code < 400 else "Failure",
            "message": message, "code": code}


def parse_field_selector(selector: str) -> dict[str, str] | None:
    """
    Kubernetes field selector "key=value,key=value", "\\", "," and "=" escaped with "\\" in the values.
    None - invalid, e.g. an unescaped "=" in a value.
    """

    requirements: dict[str, str] = {}
    key: str | None = None
    current, escaped = "", False
    for char in selector:
        if escaped:
            current, escaped = current + char, False
        elif char == "\\":
            escaped = True
        elif char == "=":
            if key is not None:
                return None
            key, current = current, ""
        elif char == ",":
            if key is None:
                return None
            requirements[key] = current
            key, current = None, ""
        else:
            current += char
    if key is None or escaped:
        return None
    requirements[key] = current
    return requirements


def pop_setting(settings: dict[str, Any], path: str) -> Any:
    """
    Remove the value at the dotted path, keys matched case-insensitively as the server matches secret paths.
    """

    keys = path.split(".")
    parent: Any = settings
    for key in keys[:-1]:
        parent = next((value for name, value in parent.items() if name.lower() == key), None) if isinstance(parent, dict) else None
    if not isinstance(parent, dict):
        return None
    name = next((name for name in parent if name.lower() == keys[-1]), None)
    return None if name is None else parent.pop(name)


class FakeGrafana:
    """
    Contact points in memory, as Grafana 13.4 serves them (requirements section 3): generated uids and integration uids,
    secret values moved from the settings to secureFields and kept by integration uid + secureFields on update, the
    server managed annotations (only the provenance in POST and PUT responses), the fieldSelector, Grafana's default
    contact point in every list, the 400, 404 and 409 errors and the test endpoint. dryRun is ignored, as by the real
    server. Records (method, url, params, body) of every call.
    """

    def __init__(self) -> None:
        self.receivers: dict[str, dict[str, Any]] = {}
        self.secrets: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, Any, Any]] = []
        self.injected: list[list[Any]] = []
        self.ignore_selectors = False
        self.page_size: int | None = None
        self.counter = 0
        self.sleeps: list[float] = []
        self.sent: list[dict[str, Any]] = []
        self.test_result: dict[str, Any] = {"status": "success", "duration": "1.5s"}
        self.seed(DEFAULT_TITLE, [EMAIL], name="contact-point-horey-default")

    def next_id(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def inject(self, method: str, path: str, status_code: int, times: int = 1, message: str | None = None) -> None:
        """The next `times` matching calls return status_code with a Status body."""
        self.injected.append([method, path, status_code, times, message])

    def paths(self, method: str | None = None) -> list[tuple[str, str]]:
        return [(call[0], urlsplit(call[1]).path) for call in self.calls if method in (None, call[0])]

    def writes(self) -> list[tuple[str, str]]:
        return [call for call in self.paths() if call[0] != "get"]

    def params(self, method: str) -> list[Any]:
        return [call[2] for call in self.calls if call[0] == method]

    def bodies(self, method: str) -> list[Any]:
        return [call[3] for call in self.calls if call[0] == method]

    def by_title(self, title: str) -> dict[str, Any]:
        return next(self.view(name) for name, record in self.receivers.items() if record["spec"]["title"] == title)

    def request(self, method: str, url: str, params: Any = None, data: Any = None) -> MagicMock:
        path = urlsplit(url).path
        call = (method, url, copy.deepcopy(params), json.loads(data) if data is not None else None)
        self.calls.append(call)
        for injected in self.injected:
            if injected[:2] == [method, path] and injected[3] > 0:
                injected[3] -= 1
                return response(status(injected[2], injected[4] or f"injected {injected[2]}"), injected[2])
        if path == RECEIVERS_PATH and method in ["get", "post"]:
            return self.list_receivers(params or {}) if method == "get" else self.create(call[3])
        if path.startswith(f"{RECEIVERS_PATH}/"):
            name = path[len(RECEIVERS_PATH) + 1:]
            if method == "post" and name.endswith("/test"):
                return self.test(name[:-len("/test")], call[3])
            return self.handle_item(method, name, call[3])
        return response(status(404, "the server could not find the requested resource"), 404)

    def seed(self, title: str, integrations: list[dict[str, Any]], name: str | None = None, provenance: str = "",  # pylint: disable= too-many-arguments, too-many-positional-arguments
             routes: int = 0, rules: int = 0) -> dict[str, Any]:
        """Store a contact point without the API checks (e.g. a second one with the same title). Returns its GET view."""
        name = name or self.next_id("generated-horey")
        self.receivers[name] = {"metadata": {"name": name, "namespace": "default", "uid": self.next_id("uid-horey-cluster"),
                                             "resourceVersion": self.next_id("version-horey")},
                                "spec": {"title": title, "integrations": self.store_integrations(integrations, [])},
                                "provenance": provenance, "routes": routes, "rules": rules}
        return self.view(name)

    def view(self, name: str, full: bool = True) -> dict[str, Any]:
        """The contact point as GET and list return it. Not full: as POST and PUT return it, only the provenance."""
        record = self.receivers[name]
        annotations = {PROVENANCE_KEY: record["provenance"]} if record["provenance"] else {}
        if full:
            annotations.update({f"grafana.com/access/{action}": "true" for action in
                                ["canReadSecrets", "canAdmin", "canWrite", "canDelete", "canModifyProtected", "canTest"]})
            annotations.update({"grafana.com/inUse/routes": str(record["routes"]), "grafana.com/inUse/rules": str(record["rules"]),
                                "grafana.com/canUse": "true"})
        metadata = copy.deepcopy(record["metadata"])
        if annotations:
            metadata["annotations"] = annotations
        return {"apiVersion": Receiver.API_VERSION, "kind": "Receiver", "metadata": metadata, "spec": copy.deepcopy(record["spec"])}

    def list_receivers(self, params: dict[str, Any]) -> MagicMock:
        """All in one page by default, as the server; page_size set - paginated."""
        items = [self.view(name) for name in self.receivers]
        selector = params.get("fieldSelector")
        if selector is not None and not self.ignore_selectors:
            requirements = parse_field_selector(selector)
            if requirements is None or not set(requirements) <= {"spec.title", "metadata.name"}:
                return response(status(400, "invalid field selector"), 400)
            items = [item for item in items if all({"spec.title": item["spec"]["title"], "metadata.name": item["metadata"]["name"]}[key]
                                                   == value for key, value in requirements.items())]
        offset = int(params.get("continue") or 0)
        end = offset + (self.page_size or int(params.get("limit") or 500))
        return response({"apiVersion": Receiver.API_VERSION, "kind": "ReceiverList", "items": items[offset:end],
                         "metadata": {"continue": str(end) if end < len(items) else ""}})

    def store_integrations(self, requested: list[dict[str, Any]], stored: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        A requested integration with a stored uid keeps it and, for its secureFields true, the stored secret unless the
        settings set a new one. Secret values move from the settings to self.secrets.
        """

        stored_uids = {integration["uid"] for integration in stored}
        ret = []
        for integration in requested:
            existing = integration.get("uid") in stored_uids
            uid = integration["uid"] if existing else self.next_id("integration-horey")
            previous = self.secrets.get(uid, {}) if existing else {}
            secrets = {path.lower(): previous[path.lower()] for path, keep in (integration.get("secureFields") or {}).items()
                       if keep is True and path.lower() in previous}
            settings = copy.deepcopy(integration["settings"])
            for path in SECURE_PATHS.get(integration["type"], ()):
                value = pop_setting(settings, path)
                if value not in (None, ""):
                    secrets[path] = value
            self.secrets[uid] = secrets
            ret.append({"uid": uid, "type": integration["type"], "version": integration.get("version") or "v1",
                        "disableResolveMessage": integration.get("disableResolveMessage", False), "settings": settings,
                        "secureFields": {path: True for path in secrets}})
        return ret

    @staticmethod
    def invalid(spec: dict[str, Any]) -> str | None:
        """The reason of a 400 "Invalid receiver", as the server validates: title, type, version, the SNS topic ARN."""
        if not isinstance(spec.get("title"), str) or not spec["title"]:
            return "title is required"
        for integration in spec.get("integrations") or []:
            if integration.get("type") not in KNOWN_TYPES:
                return "unknown integration type"
            if (integration.get("version") or "v1") != "v1" or not isinstance(integration.get("settings"), dict):
                return "invalid integration"
            topic_arn = integration["settings"].get("topic_arn")
            if integration["type"] == "sns" and topic_arn is not None and not str(topic_arn).startswith("arn:"):
                return "invalid topic ARN provided"
        return None

    @staticmethod
    def first_error(checks: list[tuple[bool, int, str]]) -> MagicMock | None:
        for failed, code, message in checks:
            if failed:
                return response(status(code, message), code)
        return None

    def create(self, body: dict[str, Any]) -> MagicMock:
        metadata, spec = body.get("metadata") or {}, body.get("spec") or {}
        reason, name = self.invalid(spec), metadata.get("name")
        error = self.first_error([
            (reason is not None, 400, f"Invalid receiver: '{reason}'"),
            (name is not None and (len(name) > 40 or DNS_1123_SUBDOMAIN.fullmatch(name) is None), 400, "Invalid receiver: 'invalid uid'"),
            (any(record["spec"]["title"] == spec["title"] for record in self.receivers.values()), 409,
             "Receiver with this name already exists"),
            (name in self.receivers, 409, "Receiver with this uid already exists")])
        if error is not None:
            return error
        stored = self.seed(spec["title"], spec["integrations"], name=name,
                           provenance=(metadata.get("annotations") or {}).get(PROVENANCE_KEY) or "")
        return response(self.view(stored["metadata"]["name"], full=False), 201)

    def update(self, name: str, body: dict[str, Any]) -> MagicMock:
        record = self.receivers[name]
        metadata, spec = body.get("metadata") or {}, body.get("spec") or {}
        annotations = metadata.get("annotations") or {}
        reason = self.invalid(spec)
        stored_uids = {integration["uid"] for integration in record["spec"]["integrations"]}
        error = self.first_error([
            (metadata.get("name") != name, 400, "metadata.name does not match the path"),
            (not metadata.get("resourceVersion") or metadata["resourceVersion"] != record["metadata"]["resourceVersion"], 409,
             "the object has been modified; please apply your changes to the latest version and try again"),
            (bool(set(annotations) - {PROVENANCE_KEY}), 400, "server managed annotations can not be set"),
            ((annotations.get(PROVENANCE_KEY) or "") != record["provenance"], 400, "provenance change not allowed"),
            (record["provenance"] == "converted_prometheus", 400, "Invalid receiver: 'imported receivers can not be changed'"),
            (reason is not None, 400, f"Invalid receiver: '{reason}'"),
            (any(integration.get("uid") and integration["uid"] not in stored_uids for integration in spec["integrations"]),
             400, "Invalid receiver: 'integration not found'"),
            (any(other_name != name and other["spec"]["title"] == spec["title"] for other_name, other in self.receivers.items()),
             409, "Receiver with this name already exists")])
        if error is not None:
            return error
        record["spec"] = {"title": spec["title"],
                          "integrations": self.store_integrations(spec["integrations"], record["spec"]["integrations"])}
        record["metadata"]["resourceVersion"] = self.next_id("version-horey")
        return response(self.view(name, full=False))

    def handle_item(self, method: str, name: str, body: Any) -> MagicMock:
        if name not in self.receivers:
            return response(status(404, f"receiver {name} not found"), 404)
        if method == "get":
            return response(self.view(name))
        if method == "put":
            return self.update(name, body)
        if method != "delete":
            return response(status(405, "method not allowed"), 405)
        record = self.receivers[name]
        if record["routes"] or record["rules"]:
            return response(status(409, f"Receiver is used by {record['routes']} notification policies and "
                                        f"{record['rules']} alert rules"), 409)
        del self.receivers[name]
        return response(status(200, "deleted"))

    def test(self, name: str, body: dict[str, Any]) -> MagicMock:
        """The integration test endpoint: records the notification it sends with the secrets it uses."""
        integration = body.get("integration") or {}
        stored_uids = [] if name not in self.receivers else \
            [stored["uid"] for stored in self.receivers[name]["spec"]["integrations"]]
        error = self.first_error([
            (name == Receiver.NEW_RECEIVER_TEST_UID and bool(integration.get("uid") or integration.get("secureFields")), 400,
             "an integration that is not saved has no uid and no secure fields"),
            (name != Receiver.NEW_RECEIVER_TEST_UID and name not in self.receivers, 404, f"receiver {name} not found"),
            (bool(integration.get("secureFields")) and not integration.get("uid"), 400, "secure fields need the integration uid"),
            (name != Receiver.NEW_RECEIVER_TEST_UID and bool(integration.get("uid")) and integration.get("uid") not in stored_uids,
             404, "integration not found")])
        if error is not None:
            return error
        stored_secrets = self.secrets.get(integration.get("uid"), {})
        self.sent.append({"receiver": name, "integration": copy.deepcopy(integration), "alert": copy.deepcopy(body["alert"]),
                          "secrets": {path: stored_secrets[path] for path, keep in (integration.get("secureFields") or {}).items()
                                      if keep is True and path in stored_secrets}})
        return response(copy.deepcopy(self.test_result))


def assert_no_dry_run(fake: FakeGrafana) -> None:
    """
    The server ignores dryRun for receivers and writes (requirements 3.3): no request may carry it.
    Checked after every test of this module, by the fake fixture.
    """

    for method, url, params, _ in fake.calls:
        assert "dryRun" not in (params or {}) and "dryRun" not in url, f"{method} {urlsplit(url).path} sent dryRun"


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGrafana]:
    fake = FakeGrafana()
    for method in ["get", "post", "put", "delete"]:
        monkeypatch.setattr(f"horey.grafana_api.grafana_api.requests.{method}",
                            lambda url, method=method, params=None, data=None, **_: fake.request(method, url, params, data))
    monkeypatch.setattr("horey.grafana_api.grafana_api.time.sleep", fake.sleeps.append)
    yield fake
    assert_no_dry_run(fake)


@pytest.fixture(name="api")
def fixture_api(fake: FakeGrafana) -> GrafanaAPI:
    del fake
    return GrafanaAPI(MagicMock(server_address=URL, token="token-horey"))


def sns(**settings: Any) -> dict[str, Any]:
    """The SNS integration of the tests, settings overridden."""
    integration = GrafanaAPI.build_sns_integration(TOPIC_ARN, subject="{{ .CommonLabels.alertname }}", message=MESSAGE)
    integration["settings"].update(settings)
    return integration


def with_secrets(**settings: Any) -> dict[str, Any]:
    """sns() with static keys in the settings: secrets."""
    return sns(**{"sigv4": {"region": "us-east-1", "access_key": ACCESS_KEY, "secret_key": SECRET}, **settings})


def new_receiver(*integrations: dict[str, Any], title: str = "contact-point-horey", uid: str | None = None) -> Receiver:
    return Receiver.new(title, list(integrations) or [sns()], uid=uid)


@pytest.mark.unit
def test_receivers_path(api: GrafanaAPI) -> None:
    assert api._receivers_path() == RECEIVERS_REQUEST_PATH
    assert api._receivers_path("contact-point-horey") == f"{RECEIVERS_REQUEST_PATH}/contact-point-horey"
    assert api._receivers_path(LEGACY_UID) == f"{RECEIVERS_REQUEST_PATH}/{LEGACY_UID}"
    assert api._receivers_path("contact-point.horey_1") == f"{RECEIVERS_REQUEST_PATH}/contact-point.horey_1"


@pytest.mark.unit
@pytest.mark.parametrize("name", ["", ".", "..", "contact-point-horey/test", "../folders", "contact point horey",
                                  "contact%2Fhorey", "c" * 254, 5])
def test_receiver_uid_is_validated_before_the_request(api: GrafanaAPI, fake: FakeGrafana, name: Any) -> None:
    for call in [api.get_receiver_raw, api.delete_receiver, lambda uid: api.delete_receiver(uid, dry_run=True),
                 lambda uid: api.test_receiver_integration(uid, sns())]:
        with pytest.raises(ValueError, match="Invalid contact point uid"):
            call(name)
    assert not fake.calls


@pytest.mark.unit
def test_escape_field_selector_value() -> None:
    assert GrafanaAPI.escape_field_selector_value("contact-point-horey") == "contact-point-horey"
    assert GrafanaAPI.escape_field_selector_value("a,b=c\\d") == "a\\,b\\=c\\\\d"
    assert GrafanaAPI.escape_field_selector_value("\\,=") == "\\\\\\,\\="


@pytest.mark.unit
def test_init_receivers_title_field_selector(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed("contact-point-horey", [sns()])
    fake.seed("contact-point-horey-2", [sns()])
    receivers = api.init_receivers("contact-point-horey")
    assert fake.params("get") == [{"limit": 500, "fieldSelector": "spec.title=contact-point-horey"}]
    assert [receiver.title for receiver in receivers] == ["contact-point-horey"]
    assert api.receivers == receivers
    assert isinstance(receivers[0], Receiver) and receivers[0].resource_version


@pytest.mark.unit
def test_init_receivers_escapes_the_title(api: GrafanaAPI, fake: FakeGrafana) -> None:
    title = "contact-point-horey, team=horey\\1"
    fake.seed(title, [sns()])
    fake.seed("contact-point-horey", [sns()])
    assert [receiver.title for receiver in api.init_receivers(title)] == [title]
    assert fake.params("get") == [{"limit": 500, "fieldSelector": "spec.title=contact-point-horey\\, team\\=horey\\\\1"}]


@pytest.mark.unit
def test_init_receivers_client_side_filter(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed("contact-point-horey", [sns()])
    fake.seed("contact-point-horey-2", [sns()])
    fake.ignore_selectors = True
    assert [receiver.title for receiver in api.init_receivers("contact-point-horey")] == ["contact-point-horey"]
    assert api.init_receivers("contact-point-horey-missing") == []


@pytest.mark.unit
def test_init_receivers_follows_continue(api: GrafanaAPI, fake: FakeGrafana) -> None:
    for index in range(3):
        fake.seed(f"contact-point-horey-{index}", [sns()])
    fake.page_size = 2
    assert [receiver.title for receiver in api.init_receivers()] == \
        [DEFAULT_TITLE, "contact-point-horey-0", "contact-point-horey-1", "contact-point-horey-2"]
    assert fake.paths() == [("get", RECEIVERS_PATH)] * 2
    assert fake.params("get") == [{"limit": 500}, {"limit": 500, "continue": "2"}]


@pytest.mark.unit
def test_find_receiver_by_title(api: GrafanaAPI, fake: FakeGrafana) -> None:
    assert api.find_receiver_by_title("contact-point-horey") is None
    fake.seed("contact-point-horey", [sns()], name="contact-point-horey")
    found = api.find_receiver_by_title("contact-point-horey")
    assert found is not None and found.name == "contact-point-horey"
    # A broken server: titles are unique in Grafana.
    fake.seed("contact-point-horey", [sns()], name="contact-point-horey-copy")
    with pytest.raises(RuntimeError, match="Found 2 contact points titled 'contact-point-horey'"):
        api.find_receiver_by_title("contact-point-horey")


@pytest.mark.unit
def test_get_receiver_raw(api: GrafanaAPI, fake: FakeGrafana) -> None:
    assert api.get_receiver_raw("contact-point-horey") is None
    stored = fake.seed("contact-point-horey", [sns()], name="contact-point-horey")
    fake.inject("get", f"{RECEIVERS_PATH}/contact-point-horey", 500)
    assert api.get_receiver_raw("contact-point-horey") == stored
    assert fake.sleeps == [5]
    fake.inject("get", f"{RECEIVERS_PATH}/contact-point-horey", 403)
    with pytest.raises(GrafanaAPIError) as error_info:
        api.get_receiver_raw("contact-point-horey")
    assert error_info.value.status_code == 403
    assert fake.sleeps == [5], "4xx are not retried"


@pytest.mark.unit
def test_provision_receiver_creates(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    desired = new_receiver()
    assert api.provision_receiver(desired) == "created"
    assert fake.paths() == [("get", RECEIVERS_PATH), ("post", RECEIVERS_PATH)]
    assert fake.params("get") == [{"limit": 500, "fieldSelector": "spec.title=contact-point-horey"}]
    assert fake.params("post") == [None]
    assert fake.bodies("post") == [{"apiVersion": "notifications.alerting.grafana.app/v1beta1", "kind": "Receiver",
                                    "metadata": {}, "spec": {"title": "contact-point-horey", "integrations": [sns()]}}]
    stored = fake.by_title("contact-point-horey")
    assert (desired.name, desired.resource_version) == (stored["metadata"]["name"], stored["metadata"]["resourceVersion"])
    assert desired.integrations[0]["uid"] == stored["spec"]["integrations"][0]["uid"]
    assert f"Created contact point 'contact-point-horey' uid '{desired.name}'" in caplog.text


@pytest.mark.unit
def test_provision_receiver_creates_with_a_uid(api: GrafanaAPI, fake: FakeGrafana) -> None:
    assert api.provision_receiver(new_receiver(uid="contact-point-horey")) == "created"
    assert fake.paths() == [("get", RECEIVERS_PATH), ("get", f"{RECEIVERS_PATH}/contact-point-horey"), ("post", RECEIVERS_PATH)]
    assert fake.bodies("post")[0]["metadata"] == {"name": "contact-point-horey"}
    assert fake.receivers["contact-point-horey"]["spec"]["title"] == "contact-point-horey"


@pytest.mark.unit
def test_provision_receiver_uid_of_another_contact_point_raises(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed("contact-point-horey-2", [sns()], name="contact-point-horey")
    receivers_before = copy.deepcopy(fake.receivers)
    with pytest.raises(RuntimeError, match="Contact point uid 'contact-point-horey' is used by contact point "
                                           "'contact-point-horey-2': not creating contact point 'contact-point-horey'"):
        api.provision_receiver(new_receiver(uid="contact-point-horey"))
    assert not fake.writes()
    assert fake.receivers == receivers_before


@pytest.mark.unit
def test_provision_receiver_unchanged(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    stored = fake.seed("contact-point-horey", [sns()], name="contact-point-horey", rules=2)
    desired = new_receiver()
    assert api.provision_receiver(desired) == "unchanged"
    assert not fake.writes()
    assert desired.dict_src == stored, "updated from the server copy"
    assert (desired.resource_version, desired.in_use_rules) == (stored["metadata"]["resourceVersion"], 2)
    assert "Contact point 'contact-point-horey' is unchanged" in caplog.text


@pytest.mark.unit
def test_provision_receiver_updates(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    stored = fake.seed("contact-point-horey", [sns()], name="contact-point-horey-1", provenance="api")
    desired = new_receiver(sns(subject="{{ .Status }}"))
    assert api.provision_receiver(desired) == "updated"
    assert fake.writes() == [("put", f"{RECEIVERS_PATH}/contact-point-horey-1")]
    body = fake.bodies("put")[0]
    assert body["metadata"] == {"name": "contact-point-horey-1", "resourceVersion": stored["metadata"]["resourceVersion"],
                                "annotations": {"grafana.com/provenance": "api"}}
    assert body["spec"] == {"title": "contact-point-horey", "integrations": [
        {**sns(subject="{{ .Status }}"), "uid": stored["spec"]["integrations"][0]["uid"]}]}
    current = fake.by_title("contact-point-horey")
    assert current["spec"]["integrations"][0]["settings"]["subject"] == "{{ .Status }}"
    assert current["spec"]["integrations"][0]["uid"] == stored["spec"]["integrations"][0]["uid"]
    assert desired.resource_version == current["metadata"]["resourceVersion"] != stored["metadata"]["resourceVersion"]
    assert "Contact point 'contact-point-horey' differs in: spec.integrations[0].settings.subject\n" in caplog.text
    assert "{{ .Status }}" not in caplog.text, "only the paths are logged, not the values"


@pytest.mark.unit
@pytest.mark.parametrize("provenance", ["file", "converted_prometheus"])
@pytest.mark.parametrize("subject", ["{{ .CommonLabels.alertname }}", "{{ .Status }}"], ids=["equal", "different"])
def test_provision_receiver_never_changes_unmanageable_contact_points(api: GrafanaAPI, fake: FakeGrafana, provenance: str,
                                                                      subject: str) -> None:
    fake.seed("contact-point-horey", [sns()], provenance=provenance)
    for dry_run in [True, False]:
        with pytest.raises(RuntimeError, match=f"Contact point 'contact-point-horey' has provenance '{provenance}': it is "
                                               f"managed by file provisioning or an imported configuration"):
            api.provision_receiver(new_receiver(sns(subject=subject)), dry_run=dry_run)
    assert not fake.writes()


@pytest.mark.unit
def test_provision_receiver_keeps_the_existing_uid(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed("contact-point-horey", [sns(subject="{{ .Status }}")], name=LEGACY_UID)
    assert api.provision_receiver(new_receiver(uid="contact-point-horey")) == "updated"
    assert fake.writes() == [("put", f"{RECEIVERS_PATH}/{LEGACY_UID}")]
    assert "contact-point-horey" not in fake.receivers
    assert any(record.levelno == logging.WARNING and f"exists with uid '{LEGACY_UID}', not 'contact-point-horey': keeping the "
               f"existing uid" in record.getMessage() for record in caplog.records)


@pytest.mark.unit
def test_provision_receiver_conflict_rereads_and_retries(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed("contact-point-horey", [sns()], name="contact-point-horey")
    fake.inject("put", f"{RECEIVERS_PATH}/contact-point-horey", 409)
    assert api.provision_receiver(new_receiver(sns(subject="{{ .Status }}"))) == "updated"
    assert [method for method, _ in fake.paths()] == ["get", "put", "get", "put"]
    assert fake.by_title("contact-point-horey")["spec"]["integrations"][0]["settings"]["subject"] == "{{ .Status }}"


@pytest.mark.unit
def test_provision_receiver_conflict_three_times_raises(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed("contact-point-horey", [sns()], name="contact-point-horey")
    fake.inject("put", f"{RECEIVERS_PATH}/contact-point-horey", 409, times=3)
    with pytest.raises(GrafanaAPIError) as error_info:
        api.provision_receiver(new_receiver(sns(subject="{{ .Status }}")))
    assert error_info.value.status_code == 409
    assert [method for method, _ in fake.paths()] == ["get", "put"] * 3
    assert fake.by_title("contact-point-horey")["spec"]["integrations"][0]["settings"]["subject"] != "{{ .Status }}"


@pytest.mark.unit
def test_provision_receiver_create_conflict_rereads(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.seed("contact-point-horey", [sns()])
    # Created concurrently: the first listing does not have it yet, the create finds its title taken.
    fake.inject("get", RECEIVERS_PATH, 200)
    fake.inject("post", RECEIVERS_PATH, 409, message="Receiver with this name already exists")
    assert api.provision_receiver(new_receiver()) == "unchanged"
    assert [method for method, _ in fake.paths()] == ["get", "post", "get"]


@pytest.mark.unit
@pytest.mark.parametrize("method", ["get", "post"])
def test_provision_receiver_retries_server_errors(api: GrafanaAPI, fake: FakeGrafana, method: str) -> None:
    fake.inject(method, RECEIVERS_PATH, 503, times=2)
    assert api.provision_receiver(new_receiver()) == "created"
    assert fake.sleeps == [5, 5]
    assert len(fake.paths(method)) == 3
    assert fake.by_title("contact-point-horey")


@pytest.mark.unit
def test_provision_receiver_dry_run(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    desired = new_receiver(uid="contact-point-horey")
    assert api.provision_receiver(desired, dry_run=True) == "created"
    assert (desired.name, desired.resource_version) == ("contact-point-horey", None)
    assert "Dry run: would create contact point 'contact-point-horey'" in caplog.text

    stored = fake.seed("contact-point-horey", [sns()], name="contact-point-horey")
    assert api.provision_receiver(new_receiver(sns(subject="{{ .Status }}")), dry_run=True) == "updated"
    assert "Dry run: would update contact point 'contact-point-horey'" in caplog.text
    assert not fake.writes(), "no POST, PUT or DELETE: the server would write despite dryRun"
    assert fake.by_title("contact-point-horey") == stored


@pytest.mark.unit
def test_provision_receiver_invalid_raises_before_requests(api: GrafanaAPI, fake: FakeGrafana) -> None:
    with pytest.raises(ValueError, match="spec.title must be a non-empty string"):
        api.provision_receiver(new_receiver(title=""))
    with pytest.raises(ValueError, match="metadata.name must be a DNS-1123 subdomain"):
        api.provision_receiver(new_receiver(uid=LEGACY_UID))
    assert not fake.calls


@pytest.mark.unit
def test_provision_receiver_twice_with_the_same_object(api: GrafanaAPI, fake: FakeGrafana) -> None:
    desired = new_receiver(with_secrets(), uid="contact-point-horey")
    assert api.provision_receiver(desired) == "created"
    assert desired.integrations[0]["secureFields"] == {"sigv4.access_key": True, "sigv4.secret_key": True}
    assert api.provision_receiver(desired) == "unchanged", "desired holds the server copy now"
    assert len(fake.writes()) == 1


@pytest.mark.unit
def test_provision_receiver_keeps_stored_secrets(api: GrafanaAPI, fake: FakeGrafana) -> None:
    stored = fake.seed("contact-point-horey", [with_secrets()])
    integration_uid = stored["spec"]["integrations"][0]["uid"]
    assert stored["spec"]["integrations"][0]["secureFields"] == {"sigv4.access_key": True, "sigv4.secret_key": True}
    assert api.provision_receiver(new_receiver(with_secrets())) == "unchanged", "a stored secret counts as equal"
    # Secrets can not be read back: a change of only a secret value is not detected.
    assert api.provision_receiver(new_receiver(with_secrets(sigv4={"region": "us-east-1", "access_key": ACCESS_KEY,
                                                                   "secret_key": "secret-horey-rotated"}))) == "unchanged"
    assert api.provision_receiver(new_receiver(sns(subject="{{ .Status }}"))) == "updated"
    integration = fake.bodies("put")[0]["spec"]["integrations"][0]
    assert (integration["uid"], integration["secureFields"]) == \
        (integration_uid, {"sigv4.access_key": True, "sigv4.secret_key": True})
    assert fake.secrets[integration_uid] == {"sigv4.access_key": ACCESS_KEY, "sigv4.secret_key": SECRET}


@pytest.mark.unit
def test_provision_receiver_removes_integrations(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed("contact-point-horey", [sns(), EMAIL])
    assert api.provision_receiver(new_receiver()) == "updated"
    assert [integration["type"] for integration in fake.by_title("contact-point-horey")["spec"]["integrations"]] == ["sns"]
    assert "Contact point 'contact-point-horey' differs in: spec.integrations.removed[email#0]\n" in caplog.text
    assert "Contact point 'contact-point-horey' update removes integrations of types: email\n" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("metadata", [{}, {"name": "contact-point-horey"}, {"resourceVersion": "version-horey-1"}])
def test_update_receiver_raw_requires_name_and_resource_version(api: GrafanaAPI, fake: FakeGrafana,
                                                                metadata: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="must carry metadata.name and metadata.resourceVersion"):
        api.update_receiver_raw({"metadata": metadata, "spec": {"title": "contact-point-horey", "integrations": []}})
    assert not fake.calls


@pytest.mark.unit
def test_delete_receiver(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    fake.seed("contact-point-horey", [sns()], name="contact-point-horey")
    assert api.delete_receiver("contact-point-horey", dry_run=True) is True
    assert not fake.calls
    assert "Dry run: would delete contact point 'contact-point-horey'" in caplog.text
    assert api.delete_receiver("contact-point-horey") is True
    assert "contact-point-horey" not in fake.receivers
    assert api.delete_receiver("contact-point-horey") is False
    assert "Contact point 'contact-point-horey' does not exist, nothing to delete" in caplog.text
    fake.seed("contact-point-horey-2", [sns()], name="contact-point-horey-2", routes=1, rules=2)
    with pytest.raises(GrafanaAPIError) as error_info:
        api.delete_receiver("contact-point-horey-2")
    assert error_info.value.status_code == 409
    assert "Receiver is used by 1 notification policies and 2 alert rules" in str(error_info.value)
    assert "contact-point-horey-2" in fake.receivers
    assert fake.paths("delete") == [("delete", f"{RECEIVERS_PATH}/contact-point-horey")] * 2 + \
        [("delete", f"{RECEIVERS_PATH}/contact-point-horey-2")]


@pytest.mark.unit
def test_test_receiver_integration(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="horey")
    stored = fake.seed("contact-point-horey", [with_secrets()], name="contact-point-horey")["spec"]["integrations"][0]
    integration = {key: stored[key] for key in ["uid", "type", "settings", "secureFields"]}
    result = api.test_receiver_integration("contact-point-horey", integration, alert_labels={"alertname": "alert-horey"},
                                           alert_annotations={"summary": "summary-horey"})
    assert result == {"status": "success", "duration": "1.5s"}
    assert fake.paths() == [("post", f"{RECEIVERS_PATH}/contact-point-horey/test")]
    assert fake.bodies("post") == [{"integration": {"uid": stored["uid"], "type": "sns", "version": "v1",
                                                    "settings": stored["settings"],
                                                    "secureFields": {"sigv4.access_key": True, "sigv4.secret_key": True}},
                                    "alert": {"labels": {"alertname": "alert-horey"}, "annotations": {"summary": "summary-horey"}}}]
    assert fake.sent[0]["secrets"] == {"sigv4.access_key": ACCESS_KEY, "sigv4.secret_key": SECRET}, "stored secrets reused"
    assert "Tested sns integration of contact point 'contact-point-horey': status 'success', duration '1.5s'" in caplog.text


@pytest.mark.unit
def test_test_receiver_integration_not_saved(api: GrafanaAPI, fake: FakeGrafana) -> None:
    assert api.test_receiver_integration(None, sns()) == {"status": "success", "duration": "1.5s"}
    assert fake.paths() == [("post", f"{RECEIVERS_PATH}/-/test")]
    assert fake.bodies("post") == [{"integration": sns(), "alert": {"labels": {}, "annotations": {}}}]
    assert api.test_receiver_integration(None, {"type": "sns", "settings": {"topic_arn": TOPIC_ARN}, "secureFields": {}})
    assert fake.bodies("post")[1]["integration"] == {"type": "sns", "version": "v1", "settings": {"topic_arn": TOPIC_ARN}}


@pytest.mark.unit
@pytest.mark.parametrize("receiver_name, integration, message", [
    (None, {**sns(), "uid": "integration-horey-1"}, "without uid and secureFields"),
    (None, {**sns(), "secureFields": {"sigv4.secret_key": True}}, "without uid and secureFields"),
    ("contact-point-horey", {**sns(), "secureFields": {"sigv4.secret_key": True}}, "pass its uid too"),
    ("contact-point-horey", {"type": "sns"}, "needs a type and a settings dict"),
    (None, {"settings": {}}, "needs a type and a settings dict"),
    (None, {"type": "", "settings": {}}, "needs a type and a settings dict"),
], ids=["not saved with uid", "not saved with secureFields", "secureFields without uid", "no settings", "no type",
        "empty type"])
def test_test_receiver_integration_invalid(api: GrafanaAPI, fake: FakeGrafana, receiver_name: str | None,
                                           integration: dict[str, Any], message: str) -> None:
    fake.seed("contact-point-horey", [sns()], name="contact-point-horey")
    with pytest.raises(ValueError, match=message):
        api.test_receiver_integration(receiver_name, integration)
    assert not fake.calls


@pytest.mark.unit
def test_test_receiver_integration_failure_is_returned(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.test_result = {"status": "failure", "duration": "0.2s", "error": "error-horey"}
    assert api.test_receiver_integration(None, sns()) == {"status": "failure", "duration": "0.2s", "error": "error-horey"}


@pytest.mark.unit
def test_test_receiver_integration_is_never_retried(api: GrafanaAPI, fake: FakeGrafana) -> None:
    fake.inject("post", f"{RECEIVERS_PATH}/-/test", 500)
    with pytest.raises(GrafanaAPIError) as error_info:
        api.test_receiver_integration(None, sns())
    assert error_info.value.status_code == 500
    assert len(fake.paths("post")) == 1, "a retry could send a duplicate notification"
    assert not fake.sleeps and not fake.sent


@pytest.mark.unit
def test_test_receiver(api: GrafanaAPI, fake: FakeGrafana) -> None:
    stored = fake.seed("contact-point-horey", [with_secrets(), {**EMAIL, "disableResolveMessage": True}],
                       name="contact-point-horey")["spec"]["integrations"]
    assert api.test_receiver("contact-point-horey", alert_labels={"alertname": "alert-horey"}) == \
        [{"status": "success", "duration": "1.5s"}] * 2
    assert fake.paths("post") == [("post", f"{RECEIVERS_PATH}/contact-point-horey/test")] * 2
    assert [body["integration"] for body in fake.bodies("post")] == [
        {"uid": stored[0]["uid"], "type": "sns", "version": "v1", "disableResolveMessage": False,
         "settings": stored[0]["settings"], "secureFields": {"sigv4.access_key": True, "sigv4.secret_key": True}},
        {"uid": stored[1]["uid"], "type": "email", "version": "v1", "disableResolveMessage": True,
         "settings": {"addresses": "user-horey@horey.com"}}]
    assert [sent["secrets"] for sent in fake.sent] == [{"sigv4.access_key": ACCESS_KEY, "sigv4.secret_key": SECRET}, {}]
    assert all(body["alert"] == {"labels": {"alertname": "alert-horey"}, "annotations": {}} for body in fake.bodies("post"))


@pytest.mark.unit
def test_test_receiver_missing_raises(api: GrafanaAPI, fake: FakeGrafana) -> None:
    with pytest.raises(ValueError, match="Contact point not found: contact-point-horey-missing"):
        api.test_receiver("contact-point-horey-missing")
    assert not fake.paths("post")


@pytest.mark.unit
def test_secret_setting_values_never_leak(api: GrafanaAPI, fake: FakeGrafana, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="horey")
    texts: list[str] = []
    desired = new_receiver(with_secrets())
    assert api.provision_receiver(desired, dry_run=True) == "created"
    assert api.provision_receiver(desired) == "created"
    assert SECRET in json.dumps(fake.bodies("post")[0]), "the secret is sent: the checks below are meaningful"
    assert api.provision_receiver(new_receiver(with_secrets())) == "unchanged"

    changed = new_receiver(with_secrets(subject="{{ .Status }}"))
    texts += changed.get_differences(api.find_receiver_by_title("contact-point-horey"))
    not_stored = Receiver(fake.seed("contact-point-horey-2", [sns()]))
    texts += new_receiver(with_secrets(), title="contact-point-horey-2").get_differences(not_stored)
    assert texts == ["spec.integrations[0].settings.subject", "spec.integrations[0].settings.sigv4.access_key",
                     "spec.integrations[0].settings.sigv4.secret_key"]
    assert api.provision_receiver(changed, dry_run=True) == "updated"
    assert api.provision_receiver(changed) == "updated"
    assert api.test_receiver("contact-point-horey")[0]["status"] == "success"

    with pytest.raises(ValueError) as validate_error:
        api.provision_receiver(new_receiver({**with_secrets(), "disableResolveMessage": "no"}, uid="Contact-Point-Horey"))
    with pytest.raises(GrafanaAPIError) as api_error:
        api.provision_receiver(new_receiver(with_secrets(topic_arn="topic-horey"), title="contact-point-horey-rejected"))
    assert api_error.value.status_code == 400
    assert "Invalid receiver: 'invalid topic ARN provided'" in str(api_error.value)
    assert api.delete_receiver(desired.name) is True

    texts += [str(validate_error.value), repr(validate_error.value), str(api_error.value), repr(api_error.value),
              api_error.value.request_path, caplog.text]
    texts += [record.getMessage() for record in caplog.records]
    assert len(caplog.records) > 10
    for text in texts:
        assert SECRET not in text and ACCESS_KEY not in text
