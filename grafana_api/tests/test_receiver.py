"""
Testing horey.grafana_api Receiver (contact point) and the SNS integration builder. Offline, no Grafana needed.
"""

import copy
import json
from pathlib import Path
from typing import Any, Callable

import pytest

from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.receiver import Receiver

# pylint: disable= missing-function-docstring

TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:topic-horey"
ROLE_ARN = "arn:aws:iam::123456789012:role/role-horey"
SUBJECT = "{{ .CommonLabels.alertname }}"
MESSAGE = '{{ coll.Dict "status" .Status "alerts" (len .Alerts) | data.ToJSON }}'
SECRET = "password-horey"
ACCESS_KEY = "access-key-horey"
EMAIL = {"type": "email", "version": "v1", "settings": {"addresses": "user-horey@horey.com"}}

# The create request of the requirements (3.13).
CREATE_REQUEST: dict[str, Any] = {
    "apiVersion": "notifications.alerting.grafana.app/v1beta1",
    "kind": "Receiver",
    "metadata": {"name": "contact-point-horey"},
    "spec": {
        "title": "contact-point-horey",
        "integrations": [
            {"type": "sns", "version": "v1", "disableResolveMessage": False,
             "settings": {"topic_arn": TOPIC_ARN, "sigv4": {"region": "us-east-1"}, "subject": SUBJECT, "message": MESSAGE}},
        ],
    },
}

# Its GET response (3.13): server metadata, annotations, the integration uid and secureFields.
RESPONSE_PATH = Path(__file__).parent / "receiver_response_v1beta1.json"


def desired_dict() -> dict[str, Any]:
    return copy.deepcopy(CREATE_REQUEST)


def server_copy() -> dict[str, Any]:
    return json.loads(RESPONSE_PATH.read_text(encoding="utf-8"))


DELETE = object()


def change(*path: str | int, value: Any = DELETE) -> Callable[[dict[str, Any]], None]:
    """
    Function setting (or deleting) the value at the path (dict keys, list indexes) of a receiver dict.
    """

    def mutate(dict_src: dict[str, Any]) -> None:
        parent: Any = dict_src
        for key in path[:-1]:
            parent = parent[key]
        if value is DELETE:
            del parent[path[-1]]
        else:
            parent[path[-1]] = copy.deepcopy(value)

    return mutate


def field(key: str, value: Any = DELETE) -> Callable[[dict[str, Any]], None]:
    """change() of the first integration."""
    return change("spec", "integrations", 0, key, value=value)


def setting(*path: str, value: Any = DELETE) -> Callable[[dict[str, Any]], None]:
    """change() of the first integration's settings."""
    return change("spec", "integrations", 0, "settings", *path, value=value)


def add_integration(integration: dict[str, Any]) -> Callable[[dict[str, Any]], None]:
    def mutate(dict_src: dict[str, Any]) -> None:
        dict_src["spec"]["integrations"].append(copy.deepcopy(integration))

    return mutate


def duplicate_uids(dict_src: dict[str, Any]) -> None:
    dict_src["spec"]["integrations"][0]["uid"] = "integration-horey-1"
    dict_src["spec"]["integrations"].append(copy.deepcopy(dict_src["spec"]["integrations"][0]))


def mutated(dict_src: dict[str, Any], *mutations: Callable[[dict[str, Any]], None] | None) -> dict[str, Any]:
    for mutate in mutations:
        if mutate is not None:
            mutate(dict_src)
    return dict_src


def setting_values(*dicts: dict[str, Any]) -> list[str]:
    """
    The string setting values of the receiver dicts: none may appear in a difference path or an error.
    """

    ret = []
    for dict_src in dicts:
        for integration in dict_src["spec"].get("integrations") or []:
            if isinstance(integration, dict) and isinstance(integration.get("settings"), dict):
                ret += [value for value in Receiver.flatten_settings(integration["settings"]).values()
                        if isinstance(value, str) and len(value) > 3]
    return ret


SNS_2 = mutated(copy.deepcopy(server_copy()["spec"]["integrations"][0]), change("uid", value="integration-horey-2"))


@pytest.mark.unit
def test_properties() -> None:
    receiver = Receiver(server_copy())
    assert (receiver.name, receiver.title, receiver.resource_version, receiver.provenance, receiver.in_use_routes,
            receiver.in_use_rules) == ("contact-point-horey", "contact-point-horey", "version-horey-1", "", 0, 2)
    assert receiver.integrations == server_copy()["spec"]["integrations"]
    assert (receiver.api_version, receiver.kind) == ("notifications.alerting.grafana.app/v1beta1", "Receiver")


@pytest.mark.unit
@pytest.mark.parametrize("provenance", ["file", "api", "converted_prometheus"])
def test_provenance_from_the_annotation(provenance: str) -> None:
    dict_src = mutated(server_copy(), change("metadata", "annotations", "grafana.com/provenance", value=provenance))
    assert Receiver(dict_src).provenance == provenance


@pytest.mark.unit
def test_empty_receiver() -> None:
    empty = Receiver()
    assert (empty.metadata, empty.spec, empty.status) == ({}, {}, {})
    assert (empty.name, empty.title, empty.integrations, empty.resource_version, empty.provenance, empty.in_use_routes,
            empty.in_use_rules) == (None, None, [], None, "", 0, 0)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", "two", "1.5", None, True, ["1"]])
def test_in_use_not_an_integer_is_zero(value: Any) -> None:
    dict_src = mutated(server_copy(), change("metadata", "annotations", "grafana.com/inUse/routes", value=value))
    assert Receiver(dict_src).in_use_routes == 0
    assert Receiver(dict_src).in_use_rules == 2


@pytest.mark.unit
def test_dict_src_is_a_separate_deep_copy() -> None:
    dict_src = server_copy()
    receiver = Receiver(dict_src)
    receiver.spec["integrations"][0]["settings"]["subject"] = "{{ .Status }}"
    receiver.metadata["name"] = "contact-point-horey-2"
    assert receiver.dict_src == server_copy()
    assert dict_src == server_copy()
    receiver.update_from_raw_response(dict_src)
    dict_src["spec"]["title"] = "contact-point-horey-2"
    assert receiver.title == receiver.dict_src["spec"]["title"] == "contact-point-horey"


@pytest.mark.unit
def test_new() -> None:
    integrations = [GrafanaAPI.build_sns_integration(TOPIC_ARN, subject=SUBJECT, message=MESSAGE)]
    receiver = Receiver.new("contact-point-horey", integrations, uid="contact-point-horey")
    receiver.validate()
    assert receiver.generate_create_request() == CREATE_REQUEST
    integrations[0]["settings"]["subject"] = "{{ .Status }}"
    assert receiver.integrations[0]["settings"]["subject"] == SUBJECT, "the integrations are deep copied"
    assert not Receiver.new("contact-point-horey", []).metadata


@pytest.mark.unit
@pytest.mark.parametrize("mutate", [
    None,
    change("metadata", "name"),
    change("spec", "integrations", value=[]),
    field("version"),
    field("disableResolveMessage"),
    field("disableResolveMessage", value=True),
    field("uid", value="integration-horey-1"),
    field("secureFields", value={"sigv4.secret_key": True, "sigv4.access_key": False}),
    field("settings", value={}),
    add_integration(EMAIL),
], ids=["create request", "no uid", "empty integrations", "no version", "no disableResolveMessage",
        "disableResolveMessage true", "integration uid", "secureFields", "empty settings", "two integrations"])
def test_validate_valid(mutate: Callable[[dict[str, Any]], None] | None) -> None:
    Receiver(mutated(desired_dict(), mutate)).validate()


@pytest.mark.unit
def test_validate_server_copy() -> None:
    Receiver(server_copy()).validate()


@pytest.mark.unit
@pytest.mark.parametrize("uid", ["contact-point-horey", "c" * 40, "contact-point.horey", "0horey", "a"])
def test_validate_valid_uid(uid: str) -> None:
    Receiver.new("contact-point-horey", [], uid=uid).validate()


@pytest.mark.unit
@pytest.mark.parametrize("uid, message", [
    ("Contact-Point-Horey", "metadata.name must be a DNS-1123 subdomain"),
    ("contact-point:horey", "metadata.name must be a DNS-1123 subdomain"),
    ("c" * 41, "metadata.name is longer than 40 characters"),
    ("-contact-point-horey", "metadata.name must be a DNS-1123 subdomain"),
    ("contact-point-horey-", "metadata.name must be a DNS-1123 subdomain"),
    ("contact_point_horey", "metadata.name must be a DNS-1123 subdomain"),
    ("contact-point..horey", "metadata.name must be a DNS-1123 subdomain"),
    ("", "metadata.name must be a DNS-1123 subdomain"),
], ids=["upper case", "colon", "41 characters", "leading dash", "trailing dash", "underscore", "empty label", "empty"])
def test_validate_invalid_uid(uid: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Receiver.new("contact-point-horey", [], uid=uid).validate()


VALIDATION_ERRORS = [
    ("title empty", change("spec", "title", value=""), "spec.title must be a non-empty string"),
    ("title missing", change("spec", "title"), "spec.title must be a non-empty string"),
    ("title not a string", change("spec", "title", value=5), "spec.title must be a non-empty string"),
    ("name not a string", change("metadata", "name", value=5), "metadata.name must be a string"),
    ("name upper case", change("metadata", "name", value="Contact-Point-Horey"), "metadata.name must be a DNS-1123 subdomain"),
    ("name 41 characters", change("metadata", "name", value="c" * 41), "metadata.name is longer than 40 characters"),
    ("integrations missing", change("spec", "integrations"), "spec.integrations must be a list"),
    ("integrations not a list", change("spec", "integrations", value={"sns": {}}), "spec.integrations must be a list"),
    ("integration not a dict", change("spec", "integrations", value=["sns"]), "spec.integrations[0] must be a dict"),
    ("type missing", field("type"), "spec.integrations[0].type must be a non-empty string"),
    ("type empty", field("type", value=""), "spec.integrations[0].type must be a non-empty string"),
    ("version empty", field("version", value=""), "spec.integrations[0].version must be a non-empty string when set"),
    ("version not a string", field("version", value=1), "spec.integrations[0].version must be a non-empty string when set"),
    ("settings missing", field("settings"), "spec.integrations[0].settings must be a dict"),
    ("settings not a dict", field("settings", value=[SECRET]), "spec.integrations[0].settings must be a dict"),
    ("disableResolveMessage not a bool", field("disableResolveMessage", value="true"),
     "spec.integrations[0].disableResolveMessage must be a bool when set"),
    ("secureFields not a dict", field("secureFields", value=["sigv4.secret_key"]),
     "spec.integrations[0].secureFields must be a dict of setting paths to bools when set"),
    ("secureFields value not a bool", field("secureFields", value={"sigv4.secret_key": "true"}),
     "spec.integrations[0].secureFields must be a dict of setting paths to bools when set"),
    ("uid empty", field("uid", value=""), "spec.integrations[0].uid must be a non-empty string when set"),
    ("uid not a string", field("uid", value=1), "spec.integrations[0].uid must be a non-empty string when set"),
    ("duplicate uids", duplicate_uids, "spec.integrations uids must be unique, duplicates: ['integration-horey-1']"),
]


@pytest.mark.unit
@pytest.mark.parametrize("mutate, message", [case[1:] for case in VALIDATION_ERRORS], ids=[case[0] for case in VALIDATION_ERRORS])
def test_validate_errors(mutate: Callable[[dict[str, Any]], None], message: str) -> None:
    dict_src = mutated(desired_dict(), setting("sigv4", "access_key", value=ACCESS_KEY),
                       setting("sigv4", "secret_key", value=SECRET))
    values = setting_values(dict_src)
    mutate(dict_src)
    with pytest.raises(ValueError) as error_info:
        Receiver(dict_src).validate()
    error = str(error_info.value)
    assert message in error
    assert error.startswith(f"Contact point '{dict_src['spec'].get('title')}' is invalid: ")
    assert SECRET in values and ACCESS_KEY in values
    for value in values:
        assert value not in error, "setting values may be secrets, they are never put in errors"


@pytest.mark.unit
def test_validate_names_every_problem() -> None:
    dict_src = mutated(desired_dict(), change("metadata", "name", value="Contact-Point-Horey"), field("type", value=""),
                       field("disableResolveMessage", value="false"))
    with pytest.raises(ValueError) as error_info:
        Receiver(dict_src).validate()
    assert str(error_info.value) == (
        "Contact point 'contact-point-horey' is invalid: metadata.name must be a DNS-1123 subdomain: lower case letters, "
        "digits, '-' and '.', starting and ending with a letter or a digit; spec.integrations[0].type must be a non-empty "
        "string; spec.integrations[0].disableResolveMessage must be a bool when set")


@pytest.mark.unit
def test_flatten_settings() -> None:
    assert Receiver.flatten_settings({"sigv4": {"region": "us-east-1"}}) == {"sigv4.region": "us-east-1"}
    assert Receiver.flatten_settings({"topic_arn": TOPIC_ARN, "sigv4": {"region": "us-east-1", "role_arn": ROLE_ARN},
                                      "attributes": {"key-horey": "value-horey"}, "list-horey": [{"a": 1}], "count": 1,
                                      "empty": {}}) == {
        "topic_arn": TOPIC_ARN, "sigv4.region": "us-east-1", "sigv4.role_arn": ROLE_ARN,
        "attributes.key-horey": "value-horey", "list-horey": [{"a": 1}], "count": 1}
    assert not Receiver.flatten_settings({})


@pytest.mark.unit
def test_normalize_settings() -> None:
    assert Receiver.normalize_settings({"a": "", "b": None, "c": {}, "d": [], "e": {"f": "", "g": {"h": None}}, "i": 0,
                                        "j": False, "k": "value-horey", "l": [""], "m": {"n": 1.5}}) == \
        {"i": 0, "j": False, "k": "value-horey", "l": [""], "m": {"n": 1.5}}
    assert Receiver.normalize_settings({"a": ""}) == Receiver.normalize_settings({}) == {}
    assert Receiver.normalize_settings("value-horey") == "value-horey"
    assert Receiver.normalize_settings(None) is None


@pytest.mark.unit
@pytest.mark.parametrize("first, second, equal", [
    (1, 1.0, True), (0, 0.0, True), (1, 2, False), (True, 1, False), (False, 0, False), (True, True, True),
    (1.0, True, False), ("1", 1, False), ("value-horey", "value-horey", True), ("value-horey", "Value-horey", False),
    (None, None, True), (None, "", False), ({"a": 1}, {"a": 1.0}, True), ({"a": 1}, {"a": 1, "b": 2}, False),
    ({"a": True}, {"a": 1}, False), ([1, 2], [1.0, 2.0], True), ([1, 2], [2, 1], False), ([1], [1, 1], False),
    ([{"a": "x"}], [{"a": "x"}], True), ({"a": [1]}, {"a": (1,)}, False), ([], {}, False),
])
def test_values_equal(first: Any, second: Any, equal: bool) -> None:
    assert Receiver.values_equal(first, second) is equal
    assert Receiver.values_equal(second, first) is equal, "symmetric"


@pytest.mark.unit
def test_generate_create_request_from_the_server_copy() -> None:
    request = Receiver(server_copy()).generate_create_request()
    assert request == CREATE_REQUEST
    assert set(request) == {"apiVersion", "kind", "metadata", "spec"}
    assert set(request["metadata"]) == {"name"}
    assert set(request["spec"]["integrations"][0]) == {"type", "version", "disableResolveMessage", "settings"}


@pytest.mark.unit
def test_generate_create_request_defaults() -> None:
    receiver = Receiver.new("contact-point-horey", [{"type": "sns", "settings": {"topic_arn": TOPIC_ARN}}])
    request = receiver.generate_create_request()
    assert request == {"apiVersion": "notifications.alerting.grafana.app/v1beta1", "kind": "Receiver", "metadata": {},
                       "spec": {"title": "contact-point-horey", "integrations": [
                           {"type": "sns", "version": "v1", "disableResolveMessage": False, "settings": {"topic_arn": TOPIC_ARN}}]}}
    assert request["spec"]["integrations"][0]["settings"] is not receiver.integrations[0]["settings"]
    assert Receiver.new("contact-point-horey", [], uid="contact-point-horey").generate_create_request()["metadata"] == \
        {"name": "contact-point-horey"}


@pytest.mark.unit
def test_generate_update_request() -> None:
    desired = Receiver(mutated(desired_dict(), setting("subject", value="{{ .Status }}")))
    request = desired.generate_update_request(Receiver(server_copy()))
    expected_integration = mutated(desired_dict()["spec"]["integrations"][0], change("uid", value="integration-horey-1"),
                                   change("settings", "subject", value="{{ .Status }}"))
    assert request == {"apiVersion": "notifications.alerting.grafana.app/v1beta1", "kind": "Receiver",
                       "metadata": {"name": "contact-point-horey", "resourceVersion": "version-horey-1"},
                       "spec": {"title": "contact-point-horey", "integrations": [expected_integration]}}


@pytest.mark.unit
def test_generate_update_request_uses_the_server_identity() -> None:
    desired = Receiver(mutated(desired_dict(), change("metadata", "name", value="contact-point-horey-2"),
                               change("metadata", "annotations", value={"grafana.com/provenance": "file",
                                                                        "grafana.com/inUse/rules": "5"}),
                               field("uid", value="integration-horey-other"),
                               field("secureFields", value={"sigv4.secret_key": True})))
    current = Receiver(mutated(server_copy(), change("metadata", "annotations", "grafana.com/provenance", value="api")))
    request = desired.generate_update_request(current)
    assert request["metadata"] == {"name": "contact-point-horey", "resourceVersion": "version-horey-1",
                                   "annotations": {"grafana.com/provenance": "api"}}
    assert request["spec"]["integrations"][0]["uid"] == "integration-horey-1"
    assert "secureFields" not in request["spec"]["integrations"][0], "the desired secureFields are ignored"


@pytest.mark.unit
def test_generate_update_request_keeps_stored_secrets() -> None:
    current = Receiver(mutated(server_copy(), field("secureFields", value={"sigv4.access_key": True, "sigv4.secret_key": True,
                                                                         "sigv4.profile": False})))
    integration = Receiver(desired_dict()).generate_update_request(current)["spec"]["integrations"][0]
    assert integration["secureFields"] == {"sigv4.access_key": True, "sigv4.secret_key": True}
    assert integration["settings"]["sigv4"] == {"region": "us-east-1"}


@pytest.mark.unit
@pytest.mark.parametrize("key", ["secret_key", "Secret_Key"])
def test_generate_update_request_sends_a_set_secret(key: str) -> None:
    current = Receiver(mutated(server_copy(), field("secureFields", value={"sigv4.access_key": True, "sigv4.secret_key": True})))
    desired = Receiver(mutated(desired_dict(), setting("sigv4", key, value=SECRET)))
    integration = desired.generate_update_request(current)["spec"]["integrations"][0]
    assert integration["settings"]["sigv4"][key] == SECRET
    assert integration["secureFields"] == {"sigv4.access_key": True}


@pytest.mark.unit
def test_generate_update_request_empty_secret_keeps_the_stored_one() -> None:
    current = Receiver(mutated(server_copy(), field("secureFields", value={"sigv4.secret_key": True})))
    desired = Receiver(mutated(desired_dict(), setting("sigv4", "secret_key", value="")))
    assert desired.generate_update_request(current)["spec"]["integrations"][0]["secureFields"] == {"sigv4.secret_key": True}


@pytest.mark.unit
def test_generate_update_request_pairs_integrations_by_type() -> None:
    webhook = {"type": "webhook", "settings": {"url": "https://horey.com/webhook-horey"}}
    current = Receiver(mutated(server_copy(), add_integration({**EMAIL, "uid": "integration-horey-2"}), add_integration(
        mutated(copy.deepcopy(SNS_2), change("uid", value="integration-horey-3")))))
    desired = Receiver(mutated(desired_dict(), change("spec", "integrations", value=[webhook, CREATE_REQUEST["spec"]["integrations"][0]])))
    integrations = desired.generate_update_request(current)["spec"]["integrations"]
    assert [(integration["type"], integration.get("uid")) for integration in integrations] == \
        [("webhook", None), ("sns", "integration-horey-1")], "email and the second sns are removed"
    assert integrations[0] == {"type": "webhook", "version": "v1", "disableResolveMessage": False, "settings": webhook["settings"]}


@pytest.mark.unit
@pytest.mark.parametrize("key", ["resourceVersion", "name"])
def test_generate_update_request_needs_the_server_name_and_resource_version(key: str) -> None:
    current = Receiver(mutated(server_copy(), change("metadata", key)))
    with pytest.raises(ValueError, match="no metadata.name or metadata.resourceVersion"):
        Receiver(desired_dict()).generate_update_request(current)


EQUAL = [
    ("server copy", None, None),
    ("uid", change("metadata", "name", value="contact-point-horey-2"), None),
    ("integration uid", field("uid", value="integration-horey-2"), None),
    ("desired secureFields", field("secureFields", value={"sigv4.secret_key": True}), None),
    ("annotations", None, change("metadata", "annotations", "grafana.com/provenance", value="api")),
    ("disableResolveMessage false vs missing", field("disableResolveMessage"), None),
    ("disableResolveMessage missing vs false", None, field("disableResolveMessage")),
    ("version missing", field("version"), None),
    ("empty vs missing settings", setting("api_url", value=""), setting("attributes", value={})),
    ("None vs missing", setting("target_arn", value=None), setting("phone_number", value="")),
    ("empty in a dict", setting("sigv4", "role_arn", value=""), setting("sigv4", "profile", value=None)),
    ("1 vs 1.0", setting("count", value=1), setting("count", value=1.0)),
    ("stored secret", setting("sigv4", "secret_key", value=SECRET), field("secureFields", value={"sigv4.secret_key": True})),
    ("stored secret not desired", None, field("secureFields", value={"sigv4.secret_key": True})),
    ("stored secret case-insensitive", setting("sigv4", "Secret_Key", value=SECRET),
     field("secureFields", value={"sigv4.secret_key": True})),
    ("stored secret case-insensitive server", setting("sigv4", "secret_key", value=SECRET),
     field("secureFields", value={"sigv4.Secret_Key": True})),
]


@pytest.mark.unit
@pytest.mark.parametrize("mutate_desired, mutate_current", [case[1:] for case in EQUAL], ids=[case[0] for case in EQUAL])
def test_is_equal(mutate_desired: Callable[[dict[str, Any]], None] | None,
                  mutate_current: Callable[[dict[str, Any]], None] | None) -> None:
    desired = Receiver(mutated(desired_dict(), mutate_desired))
    current = Receiver(mutated(server_copy(), mutate_current))
    assert desired.get_differences(current) == []
    assert desired.is_equal(current)


DIFFERENT = [
    ("title", change("spec", "title", value="contact-point-horey-2"), None, ["spec.title"]),
    ("topic_arn", setting("topic_arn", value="arn:aws:sns:us-east-1:123456789012:topic-horey-2"), None,
     ["spec.integrations[0].settings.topic_arn"]),
    ("removed attributes", None, setting("attributes", value={"severity-horey": "{{ .CommonLabels.severity }}"}),
     ["spec.integrations[0].settings.attributes.severity-horey"]),
    ("added setting", setting("api_url", value="https://sns-horey.example"), None, ["spec.integrations[0].settings.api_url"]),
    ("added integration", add_integration(EMAIL), None, ["spec.integrations[1]"]),
    ("removed integration", None, add_integration(SNS_2), ["spec.integrations.removed[sns#1]"]),
    ("another type", change("spec", "integrations", 0, value=EMAIL), None,
     ["spec.integrations[0]", "spec.integrations.removed[sns#0]"]),
    ("disableResolveMessage", field("disableResolveMessage", value=True), None, ["spec.integrations[0].disableResolveMessage"]),
    ("version", None, field("version", value="v0mimir1"), ["spec.integrations[0].version"]),
    ("new secret", setting("sigv4", value={"region": "us-east-1", "access_key": ACCESS_KEY, "secret_key": SECRET}), None,
     ["spec.integrations[0].settings.sigv4.access_key", "spec.integrations[0].settings.sigv4.secret_key"]),
    ("other secret stored", setting("sigv4", "secret_key", value=SECRET), field("secureFields", value={"sigv4.access_key": True}),
     ["spec.integrations[0].settings.sigv4.secret_key"]),
    ("str vs number", setting("count", value="1"), setting("count", value=1), ["spec.integrations[0].settings.count"]),
    ("bool vs number", setting("count", value=True), setting("count", value=1), ["spec.integrations[0].settings.count"]),
    ("list order", setting("list-horey", value=["item-horey-1", "item-horey-2"]),
     setting("list-horey", value=["item-horey-2", "item-horey-1"]), ["spec.integrations[0].settings.list-horey"]),
]


@pytest.mark.unit
@pytest.mark.parametrize("mutate_desired, mutate_current, paths", [case[1:] for case in DIFFERENT],
                         ids=[case[0] for case in DIFFERENT])
def test_get_differences(mutate_desired: Callable[[dict[str, Any]], None] | None,
                         mutate_current: Callable[[dict[str, Any]], None] | None, paths: list[str]) -> None:
    desired_src, current_src = mutated(desired_dict(), mutate_desired), mutated(server_copy(), mutate_current)
    differences = Receiver(desired_src).get_differences(Receiver(current_src))
    assert differences == paths
    assert not Receiver(desired_src).is_equal(Receiver(current_src))
    values = setting_values(desired_src, current_src)
    assert values
    for path in differences:
        for value in values:
            assert value not in path, "only paths are returned, never setting values"


@pytest.mark.unit
def test_get_differences_order() -> None:
    desired = Receiver(mutated(desired_dict(), change("spec", "title", value="contact-point-horey-2"),
                               setting("subject", value="{{ .Status }}"), setting("api_url", value="https://sns-horey.example"),
                               field("disableResolveMessage", value=True), add_integration(EMAIL)))
    current = Receiver(mutated(server_copy(), add_integration(SNS_2), field("version", value="v0mimir1")))
    expected = ["spec.title", "spec.integrations[0].version", "spec.integrations[0].disableResolveMessage",
                "spec.integrations[0].settings.api_url", "spec.integrations[0].settings.subject", "spec.integrations[1]",
                "spec.integrations.removed[sns#1]"]
    assert desired.get_differences(current) == expected
    assert desired.get_differences(current) == expected
    assert desired.get_removed_integration_types(current) == ["sns"]


@pytest.mark.unit
def test_build_sns_integration_minimal() -> None:
    assert GrafanaAPI.build_sns_integration(TOPIC_ARN) == {
        "type": "sns", "version": "v1", "disableResolveMessage": False,
        "settings": {"topic_arn": TOPIC_ARN, "sigv4": {"region": "us-east-1"}}}


@pytest.mark.unit
def test_build_sns_integration_full() -> None:
    topic_arn = "arn:aws:sns:eu-west-1:123456789012:topic-horey"
    attributes = {"severity-horey": "{{ .CommonLabels.severity }}"}
    integration = GrafanaAPI.build_sns_integration(topic_arn, region="eu-west-1", subject=SUBJECT, message=MESSAGE,
                                                   attributes=attributes, role_arn=ROLE_ARN, api_url="https://sns-horey.example",
                                                   disable_resolve_message=True)
    assert integration == {"type": "sns", "version": "v1", "disableResolveMessage": True,
                           "settings": {"topic_arn": topic_arn, "sigv4": {"region": "eu-west-1", "role_arn": ROLE_ARN},
                                        "api_url": "https://sns-horey.example", "subject": SUBJECT, "message": MESSAGE,
                                        "attributes": attributes}}
    assert integration["settings"]["attributes"] is not attributes


@pytest.mark.unit
@pytest.mark.parametrize("topic_arn, region", [
    ("arn:aws:sns:us-east-1:123456789012:topic-horey.fifo", "us-east-1"),
    ("arn:aws-cn:sns:cn-north-1:123456789012:topic_horey-1", "cn-north-1"),
    ("arn:aws-us-gov:sns:us-gov-west-1:123456789012:topic-horey", "us-gov-west-1"),
    ("arn:aws:sns:us-east-1:123456789012:" + "t" * 256, "us-east-1"),
], ids=["fifo", "aws-cn", "aws-us-gov", "256 characters"])
def test_build_sns_integration_accepted_topic_arns(topic_arn: str, region: str) -> None:
    assert GrafanaAPI.build_sns_integration(topic_arn)["settings"] == {"topic_arn": topic_arn, "sigv4": {"region": region}}


@pytest.mark.unit
@pytest.mark.parametrize("topic_arn", [
    "topic-horey", "arn:aws:sqs:us-east-1:123456789012:topic-horey", "arn:aws:sns:us-east-1:12345678901:topic-horey", "",
    "arn:aws:sns:us-east-1:123456789012:", "arn:aws:sns:us-east-1:123456789012:topic.horey",
    "arn:aws:sns:us-east-1:123456789012:topic-horey\n", "arn:aws:sns:us-east-1:123456789012:" + "t" * 257,
    "arn:other:sns:us-east-1:123456789012:topic-horey", None,
], ids=["not an ARN", "sqs", "11 digit account", "empty", "no topic", "dot", "trailing newline", "257 characters",
        "partition", "None"])
def test_build_sns_integration_invalid_topic_arn(topic_arn: Any) -> None:
    with pytest.raises(ValueError, match="Invalid SNS topic ARN"):
        GrafanaAPI.build_sns_integration(topic_arn)


@pytest.mark.unit
@pytest.mark.parametrize("region", ["eu-west-1", "", "US-EAST-1"])
def test_build_sns_integration_region_must_be_the_topic_region(region: str) -> None:
    with pytest.raises(ValueError, match="differs from the region 'us-east-1' of the topic ARN"):
        GrafanaAPI.build_sns_integration(TOPIC_ARN, region=region)
    assert GrafanaAPI.build_sns_integration(TOPIC_ARN, region="us-east-1")["settings"]["sigv4"] == {"region": "us-east-1"}


@pytest.mark.unit
@pytest.mark.parametrize("arguments, message", [
    ({"role_arn": "role-horey"}, "Invalid IAM role ARN"),
    ({"role_arn": "arn:aws:iam::123456789012:user/user-horey"}, "Invalid IAM role ARN"),
    ({"role_arn": "arn:aws:iam::12345678901:role/role-horey"}, "Invalid IAM role ARN"),
    ({"api_url": "http://sns-horey.example"}, "api_url must start with https://"),
    ({"api_url": ""}, "api_url must start with https://"),
    ({"subject": ""}, "subject must be a non-empty string"),
    ({"message": ""}, "message must be a non-empty string"),
    ({"message": 5}, "message must be a non-empty string"),
    ({"attributes": {"key-horey": 1}}, "attributes must be a dict of strings"),
    ({"attributes": {1: "value-horey"}}, "attributes must be a dict of strings"),
    ({"attributes": ["key-horey"]}, "attributes must be a dict of strings"),
], ids=["role not an ARN", "role ARN of a user", "role 11 digit account", "http api_url", "empty api_url",
        "empty subject", "empty message", "message not a string", "attribute value", "attribute key", "attributes list"])
def test_build_sns_integration_invalid_arguments(arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        GrafanaAPI.build_sns_integration(TOPIC_ARN, **arguments)


@pytest.mark.unit
def test_build_sns_integration_role_arn_with_path() -> None:
    role_arn = "arn:aws:iam::123456789012:role/path-horey/role-horey"
    assert GrafanaAPI.build_sns_integration(TOPIC_ARN, role_arn=role_arn)["settings"]["sigv4"] == \
        {"region": "us-east-1", "role_arn": role_arn}
