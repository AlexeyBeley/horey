"""
Fixtures of the offline horey.okta_api tests: requests.get / requests.post replaced by a fake Okta management API,
time.sleep by a recorder, and an httpx.MockTransport fake of the Okta OIDC endpoints.

"""

import asyncio
import json
import urllib.parse
from collections.abc import Callable
from typing import Any

import httpx
import jwt
import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ORG_URL = "https://org-horey.okta.com"
TOKEN = "token-horey"
CLIENT_ID = "0oaHOREY000000000009"
CLIENT_SECRET = "client-secret-horey"
USER_ID = "00uHOREY000000000001"
USER_ID_2 = "00uHOREY000000000002"
GROUP_ID = "00gHOREY000000000001"
GROUP_ID_2 = "00gHOREY000000000002"
APP_ID = "0oaHOREY000000000001"
LOGIN = "user-horey@horey.com"
LOGIN_2 = "user-horey-2@horey.com"


# region fake management API


class FakeResponse:
    """
    The requests.Response attributes OktaAPI uses.

    """

    def __init__(self, payload: Any = None, status_code: int = 200, headers: dict[str, str] | None = None,
                 text: str | None = None, links: dict[str, dict[str, str]] | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self.text = json.dumps(payload) if text is None else text
        self._links = links

    def json(self) -> Any:
        """
        Raises ValueError for a body which is not JSON, as requests does.

        :return:
        """

        return json.loads(self.text)

    @property
    def links(self) -> dict[str, dict[str, str]]:
        """
        The Link header parsed the way requests does it, unless set directly.

        :return:
        """

        if self._links is not None:
            return self._links
        header = self.headers.get("Link")
        if not header:
            return {}
        return {link.get("rel") or link.get("url"): link for link in requests.utils.parse_header_links(header)}


def next_link(path: str, after: str) -> dict[str, str]:
    """
    The Link header of a page that has a next page.

    :param path: e.g. "/api/v1/users"
    :param after: the cursor.
    :return:
    """

    return {"Link": f'<{ORG_URL}{path}?limit=200>; rel="self", <{ORG_URL}{path}?after={after}&limit=200>; rel="next"'}


class FakeOkta:
    """
    Responses are queued per (HTTP method, URL path): a call takes the first queued response, the last one stays and
    is repeated. A queued exception is raised. A payload is answered with HTTP 200.

    """

    def __init__(self) -> None:
        self.responses: dict[tuple[str, str], list[Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.sleeps: list[float] = []

    def add(self, method: str, path: str, *responses: Any) -> None:
        """
        Queue responses: payloads, FakeResponses or exceptions.

        :param method: GET or POST
        :param path: e.g. "/api/v1/users"
        :param responses:
        :return:
        """

        self.responses.setdefault((method, path), []).extend(responses)

    def add_token(self, access_token: str = "access-token-horey", expires_in: int = 3600,
                  scope: str = "okta.users.read okta.groups.read okta.apps.read okta.logs.read") -> None:
        """
        A service app token response.

        :return:
        """

        self.add("POST", "/oauth2/v1/token", {"token_type": "Bearer", "expires_in": expires_in,
                                              "access_token": access_token, "scope": scope})

    def calls_of(self, method: str, path: str) -> list[dict[str, Any]]:
        """
        The recorded calls of a method and path.

        :param method:
        :param path:
        :return:
        """

        return [call for call in self.calls if call["method"] == method and call["path"] == path]

    def get(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
            timeout: float | None = None, **_: Any) -> FakeResponse:
        """
        requests.get

        :return:
        """

        return self.record("GET", url, params=dict(params or {}), headers=headers, timeout=timeout)

    def post(self, url: str, data: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
             timeout: float | None = None, **_: Any) -> FakeResponse:
        """
        requests.post

        :return:
        """

        return self.record("POST", url, data=dict(data or {}), headers=headers, timeout=timeout)

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def record(self, method: str, url: str, params: dict[str, Any] | None = None, data: dict[str, Any] | None = None,
               headers: dict[str, str] | None = None, timeout: float | None = None) -> FakeResponse:
        """
        Record a call and answer it.

        :return:
        """

        parts = urllib.parse.urlsplit(url)
        self.calls.append({"method": method, "url": url, "host": f"{parts.scheme}://{parts.netloc}",
                           "path": parts.path, "query": dict(urllib.parse.parse_qsl(parts.query)),
                           "params": params or {}, "data": data or {}, "headers": dict(headers or {}),
                           "timeout": timeout})
        queue = self.responses.get((method, parts.path))
        if not queue:
            raise AssertionError(f"Unexpected Okta call: {method} {parts.path}")
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, BaseException):
            raise response
        return response if isinstance(response, FakeResponse) else FakeResponse(response)


@pytest.fixture(name="http")
def fixture_http(monkeypatch: pytest.MonkeyPatch) -> FakeOkta:
    """
    The fake Okta: horey.okta_api.okta_api.requests.get / .post and time.sleep patched.

    :param monkeypatch:
    :return:
    """

    fake = FakeOkta()
    monkeypatch.setattr("horey.okta_api.okta_api.requests.get", fake.get)
    monkeypatch.setattr("horey.okta_api.okta_api.requests.post", fake.post)
    monkeypatch.setattr("horey.okta_api.okta_api.time.sleep", fake.sleeps.append)
    return fake


def okta_error(status_code: int, error_code: str, summary: str, causes: tuple[str, ...] = (),
               headers: dict[str, str] | None = None) -> FakeResponse:
    """
    An Okta error response.

    :return:
    """

    return FakeResponse({"errorCode": error_code, "errorSummary": summary, "errorLink": error_code,
                         "errorId": "oaeHOREY000000000001", "errorCauses": [{"errorSummary": cause} for cause in causes]},
                        status_code, headers)


# endregion

# region factories


def user(user_id: str = USER_ID, login: str = LOGIN, status: str = "ACTIVE", **profile: Any) -> dict[str, Any]:
    """
    A /api/v1/users item.

    :return:
    """

    return {"id": user_id, "status": status, "created": "2026-01-01T00:00:00.000Z",
            "activated": "2026-01-01T00:00:01.000Z", "statusChanged": "2026-01-01T00:00:01.000Z",
            "lastLogin": "2026-06-01T10:00:00.000Z", "lastUpdated": "2026-06-01T10:00:00.000Z",
            "passwordChanged": "2026-02-01T00:00:00.000Z", "type": {"id": "otyHOREY000000000001"},
            "profile": {"login": login, "email": login, "firstName": "User", "lastName": "Horey",
                        "displayName": "User Horey", "title": "Engineer", "department": "department-horey",
                        "mobilePhone": "+1-555-0100", "streetAddress": "1 Horey Street", "employeeNumber": "4242",
                        "manager": "manager-horey", **profile},
            "credentials": {"password": {}, "recovery_question": {"question": "question-horey"},
                            "provider": {"type": "OKTA", "name": "OKTA"}},
            "_links": {"self": {"href": f"{ORG_URL}/api/v1/users/{user_id}"}}}


def group(group_id: str = GROUP_ID, name: str = "group-horey", group_type: str = "OKTA_GROUP",
          description: str = "description-horey") -> dict[str, Any]:
    """
    A /api/v1/groups item.

    :return:
    """

    return {"id": group_id, "created": "2026-01-01T00:00:00.000Z", "lastUpdated": "2026-01-02T00:00:00.000Z",
            "lastMembershipUpdated": "2026-01-03T00:00:00.000Z", "objectClass": ["okta:user_group"],
            "type": group_type, "profile": {"name": name, "description": description},
            "_links": {"self": {"href": f"{ORG_URL}/api/v1/groups/{group_id}"}}}


def app(app_id: str = APP_ID, label: str = "App Horey", name: str = "oidc_client", status: str = "ACTIVE",
        sign_on_mode: str = "OPENID_CONNECT") -> dict[str, Any]:
    """
    A /api/v1/apps item of an OIDC app, with secrets at several levels.

    :return:
    """

    return {"id": app_id, "name": name, "label": label, "status": status, "signOnMode": sign_on_mode,
            "created": "2026-01-01T00:00:00.000Z", "lastUpdated": "2026-01-02T00:00:00.000Z",
            "credentials": {"oauthClient": {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                                            "autoKeyRotation": True, "token_endpoint_auth_method": "client_secret_basic",
                                            "pkce_required": True},
                            "signing": {"kid": "kid-horey", "privateKey": "private-key-horey"},
                            "userNameTemplate": {"template": "${source.login}", "type": "BUILT_IN"}},
            "settings": {"app": {"secretKey": "secret-key-horey", "url": "https://horey.com/app-horey"},
                         "oauthClient": {"redirect_uris": ["https://horey.com/app-horey/callback"],
                                         "post_logout_redirect_uris": ["https://horey.com/app-horey"],
                                         "grant_types": ["authorization_code", "refresh_token"],
                                         "response_types": ["code"], "application_type": "web",
                                         "initiate_login_uri": "https://horey.com/app-horey/login",
                                         "client_secret_rotation": "secret-rotation-horey",
                                         "jwks": {"keys": [{"kid": "kid-horey", "privateExponent": "d-horey"}]}}},
            "_links": {"self": {"href": f"{ORG_URL}/api/v1/apps/{app_id}"}}}


def log_event(event_uuid: str = "uuid-horey-1", event_type: str = "user.session.start",
              message: str = "User login to Okta", outcome: str = "SUCCESS", targets: int = 1) -> dict[str, Any]:
    """
    A /api/v1/logs item.

    :return:
    """

    return {"uuid": event_uuid, "published": "2026-06-01T10:00:00.000Z", "eventType": event_type, "version": "0",
            "severity": "INFO", "displayMessage": message, "legacyEventType": "core.user_auth.login_success",
            "outcome": {"result": outcome, "reason": None if outcome == "SUCCESS" else "INVALID_CREDENTIALS"},
            "actor": {"id": USER_ID, "type": "User", "alternateId": LOGIN, "displayName": "User Horey",
                      "detailEntry": None},
            "client": {"ipAddress": "192.0.2.1", "userAgent": {"rawUserAgent": "agent-horey"}},
            "debugContext": {"debugData": {"requestUri": "/idp/idx/authenticate"}},
            "target": [{"id": f"{APP_ID[:-2]}{index:02d}", "type": "AppInstance", "alternateId": f"app-horey-{index}",
                        "displayName": f"App Horey {index}"} for index in range(targets)]}


# endregion

# region RSA keys and OIDC


def generate_rsa_key() -> rsa.RSAPrivateKey:
    """
    A 2048 bit RSA key.

    :return:
    """

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def private_pem(key: rsa.RSAPrivateKey) -> str:
    """
    A private key as PEM text.

    :param key:
    :return:
    """

    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")


def public_jwk(key: rsa.RSAPrivateKey, kid: str) -> dict[str, Any]:
    """
    The public JWK of a key, with kid, alg and use.

    :param key:
    :param kid:
    :return:
    """

    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**jwk, "kid": kid, "alg": "RS256", "use": "sig"}


@pytest.fixture(name="rsa_keys", scope="session")
def fixture_rsa_keys() -> list[rsa.RSAPrivateKey]:
    """
    Three RSA keys, generated once.

    :return:
    """

    return [generate_rsa_key() for _ in range(3)]


class FakeOIDC:
    """
    An httpx.MockTransport handler serving discovery, JWKS, token, revocation and userinfo endpoints for the issuer
    https://org-horey.okta.com. Responses are configurable per test, requests are recorded.

    """

    def __init__(self, keys: list[dict[str, Any]], issuer: str = ORG_URL) -> None:
        self.issuer = issuer
        self.discovery: dict[str, Any] = {
            "issuer": issuer, "authorization_endpoint": f"{issuer}/oauth2/v1/authorize",
            "token_endpoint": f"{issuer}/oauth2/v1/token", "jwks_uri": f"{issuer}/oauth2/v1/keys",
            "userinfo_endpoint": f"{issuer}/oauth2/v1/userinfo", "revocation_endpoint": f"{issuer}/oauth2/v1/revoke",
            "end_session_endpoint": f"{issuer}/oauth2/v1/logout",
            "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"]}
        self.keys = keys
        # (HTTP status, JSON payload or None): a fresh httpx.Response is built per request.
        self.token_responses: list[tuple[int, Any]] = [(200, {
            "token_type": "Bearer", "expires_in": 3600, "scope": "openid profile email offline_access",
            "access_token": "access-token-horey", "id_token": "id-token-horey", "refresh_token": "refresh-token-horey"})]
        self.revoke_response: tuple[int, Any] = (200, None)
        self.userinfo_response: tuple[int, Any] = (200, {"sub": USER_ID, "email": LOGIN})
        self.requests: list[httpx.Request] = []

    @property
    def transport(self) -> httpx.MockTransport:
        """
        The transport to pass to OktaOIDC.

        :return:
        """

        return httpx.MockTransport(self.handle)

    def requests_to(self, path: str) -> list[httpx.Request]:
        """
        The recorded requests of a path.

        :param path: e.g. "/oauth2/v1/keys"
        :return:
        """

        return [request for request in self.requests if request.url.path == path]

    @staticmethod
    def form(request: httpx.Request) -> dict[str, str]:
        """
        The form fields of a POST.

        :param request:
        :return:
        """

        return dict(urllib.parse.parse_qsl(request.content.decode("utf-8")))

    async def handle(self, request: httpx.Request) -> httpx.Response:
        """
        Answer a request. Yields to the event loop first, so concurrent callers interleave.

        :param request:
        :return:
        """

        await asyncio.sleep(0)
        self.requests.append(request)
        routes: dict[str, Callable[[], tuple[int, Any]]] = {
            "/.well-known/openid-configuration": lambda: (200, self.discovery),
            "/oauth2/v1/keys": lambda: (200, {"keys": self.keys}),
            "/oauth2/v1/token": lambda: (self.token_responses.pop(0) if len(self.token_responses) > 1
                                         else self.token_responses[0]),
            "/oauth2/v1/revoke": lambda: self.revoke_response,
            "/oauth2/v1/userinfo": lambda: self.userinfo_response,
        }
        path = request.url.path.removeprefix(urllib.parse.urlsplit(self.issuer).path)
        status_code, payload = routes[path]() if path in routes else (404, {"error": "not_found"})
        if isinstance(payload, str):
            return httpx.Response(status_code, text=payload)
        return httpx.Response(status_code) if payload is None else httpx.Response(status_code, json=payload)


# endregion
