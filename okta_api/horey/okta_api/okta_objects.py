"""
Thin read-only models of Okta management API objects: users, groups, applications and System Log events. No I/O.

dict_src holds the response the object was built from, with every key whose name contains "secret", "password" or
"private" removed (sanitize). It is excluded from repr().
"""

import dataclasses
from typing import Any, Self

SECRET_KEY_PARTS = ("secret", "password", "private")
OAUTH_CLIENT_SETTINGS = ("redirect_uris", "post_logout_redirect_uris", "grant_types", "response_types",
                         "application_type", "pkce_required", "initiate_login_uri")


def sanitize(obj: Any) -> Any:
    """
    A copy without the keys whose name contains "secret", "password" or "private" (case-insensitive), at any level.

    :param obj: a dict, a list or a scalar from an Okta response.
    :return:
    """

    if isinstance(obj, dict):
        return {key: sanitize(value) for key, value in obj.items()
                if not any(part in str(key).lower() for part in SECRET_KEY_PARTS)}
    if isinstance(obj, list):
        return [sanitize(value) for value in obj]
    return obj


def _dict(value: Any) -> dict[str, Any]:
    """
    A dict from a response, {} for anything else.

    :param value:
    :return:
    """

    return value if isinstance(value, dict) else {}


def _principal(data: Any) -> dict[str, Any]:
    """
    A System Log actor or target.

    :param data:
    :return: {"id", "type", "alternate_id", "display_name"}
    """

    data = _dict(data)
    return {"id": data.get("id"), "type": data.get("type"), "alternate_id": data.get("alternateId"),
            "display_name": data.get("displayName")}


@dataclasses.dataclass
class OktaUser:  # pylint: disable=too-many-instance-attributes
    """
    An Okta user. Profile fields come from data["profile"], missing ones are None.

    """

    id: str | None = None
    status: str | None = None
    created: str | None = None
    activated: str | None = None
    status_changed: str | None = None
    last_login: str | None = None
    last_updated: str | None = None
    password_changed: str | None = None
    login: str | None = None
    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    display_name: str | None = None
    title: str | None = None
    department: str | None = None
    dict_src: dict[str, Any] = dataclasses.field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """
        Init from a /api/v1/users response item.

        :param data:
        :return:
        """

        data = _dict(data)
        profile = _dict(data.get("profile"))
        return cls(id=data.get("id"), status=data.get("status"), created=data.get("created"),
                   activated=data.get("activated"), status_changed=data.get("statusChanged"),
                   last_login=data.get("lastLogin"), last_updated=data.get("lastUpdated"),
                   password_changed=data.get("passwordChanged"), login=profile.get("login"),
                   email=profile.get("email"), first_name=profile.get("firstName"), last_name=profile.get("lastName"),
                   display_name=profile.get("displayName"), title=profile.get("title"),
                   department=profile.get("department"), dict_src=sanitize(data))

    @property
    def full_name(self) -> str:
        """
        "first last", stripped.

        :return:
        """

        return f"{self.first_name or ''} {self.last_name or ''}".strip()


@dataclasses.dataclass
class OktaGroup:
    """
    An Okta group. type: OKTA_GROUP, APP_GROUP or BUILT_IN.

    """

    id: str | None = None
    type: str | None = None
    name: str | None = None
    description: str | None = None
    created: str | None = None
    last_updated: str | None = None
    last_membership_updated: str | None = None
    dict_src: dict[str, Any] = dataclasses.field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """
        Init from a /api/v1/groups response item.

        :param data:
        :return:
        """

        data = _dict(data)
        profile = _dict(data.get("profile"))
        return cls(id=data.get("id"), type=data.get("type"), name=profile.get("name"),
                   description=profile.get("description"), created=data.get("created"),
                   last_updated=data.get("lastUpdated"), last_membership_updated=data.get("lastMembershipUpdated"),
                   dict_src=sanitize(data))


@dataclasses.dataclass
class OktaApplication:
    """
    An Okta application. Never holds a client secret, a password or a private key: from_dict drops every key whose
    name contains "secret", "password" or "private", at any level.

    oauth_client: redirect_uris, post_logout_redirect_uris, grant_types, response_types, application_type,
    pkce_required and initiate_login_uri of an OIDC app, {} otherwise.
    """

    id: str | None = None
    name: str | None = None
    label: str | None = None
    status: str | None = None
    sign_on_mode: str | None = None
    created: str | None = None
    last_updated: str | None = None
    oauth_client: dict[str, Any] = dataclasses.field(default_factory=dict)
    client_id: str | None = None
    token_endpoint_auth_method: str | None = None
    dict_src: dict[str, Any] = dataclasses.field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """
        Init from a /api/v1/apps response item.

        :param data:
        :return:
        """

        data = sanitize(_dict(data))
        settings_oauth_client = _dict(_dict(data.get("settings")).get("oauthClient"))
        credentials_oauth_client = _dict(_dict(data.get("credentials")).get("oauthClient"))
        oauth_client = {key: settings_oauth_client[key] for key in OAUTH_CLIENT_SETTINGS if key in settings_oauth_client}
        # Okta returns pkce_required in credentials.oauthClient.
        if "pkce_required" not in oauth_client and "pkce_required" in credentials_oauth_client:
            oauth_client["pkce_required"] = credentials_oauth_client["pkce_required"]
        return cls(id=data.get("id"), name=data.get("name"), label=data.get("label"), status=data.get("status"),
                   sign_on_mode=data.get("signOnMode"), created=data.get("created"),
                   last_updated=data.get("lastUpdated"), oauth_client=oauth_client,
                   client_id=credentials_oauth_client.get("client_id"),
                   token_endpoint_auth_method=credentials_oauth_client.get("token_endpoint_auth_method"),
                   dict_src=data)


@dataclasses.dataclass
class OktaLogEvent:
    """
    An Okta System Log event.

    actor: {"id", "type", "alternate_id", "display_name"}. targets: a list of the same.
    """

    uuid: str | None = None
    published: str | None = None
    event_type: str | None = None
    severity: str | None = None
    display_message: str | None = None
    outcome_result: str | None = None
    outcome_reason: str | None = None
    actor: dict[str, Any] = dataclasses.field(default_factory=dict)
    client_ip: str | None = None
    targets: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    dict_src: dict[str, Any] = dataclasses.field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """
        Init from a /api/v1/logs response item.

        :param data:
        :return:
        """

        data = _dict(data)
        outcome = _dict(data.get("outcome"))
        targets = data.get("target")
        return cls(uuid=data.get("uuid"), published=data.get("published"), event_type=data.get("eventType"),
                   severity=data.get("severity"), display_message=data.get("displayMessage"),
                   outcome_result=outcome.get("result"), outcome_reason=outcome.get("reason"),
                   actor=_principal(data.get("actor")), client_ip=_dict(data.get("client")).get("ipAddress"),
                   targets=[_principal(target) for target in targets] if isinstance(targets, list) else [],
                   dict_src=sanitize(data))
