"""
Testing the Okta OAuth provider of the horey MCP server. Offline: a fake Okta (discovery, JWKS, token, revoke) on
httpx.MockTransport, ID tokens signed with an RSA key generated in the test.

Every test using the okta fixture checks at teardown that no secret (the Okta client secret, Okta codes and tokens,
the PKCE verifier) is in a response body, a redirect or the server log, and no horey token in the log.
"""

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from horey.mcp.mcp_server import CallbackQueryRedactingFilter, HoreyMCPServer
from horey.mcp.mcp_server_configuration_policy import DEFAULT_OKTA_SCOPES, MCPServerConfigurationPolicy
from horey.mcp.okta_oauth_provider import OktaIdentityError, OktaOAuthProvider
from horey.okta_api.okta_oidc import OktaOIDC

# pylint: disable= missing-function-docstring

pytestmark = pytest.mark.unit

ISSUER = "https://org-horey.okta.com"
OKTA_CLIENT_ID = "client-horey"
OKTA_CLIENT_SECRET = "secret-horey"
OKTA_CODE = "okta-code-horey"
OKTA_SUB = "00uHOREY000000000001"
LOGIN = "user-horey@horey.com"
ALLOWED_GROUPS = ["group-horey", "group-horey-admins"]
PUBLIC_URL = "http://localhost:8090"
CLIENT_REDIRECT_URI = "http://localhost:33418/callback"
KID = "kid-horey"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}

FAKE_MCP_TOOLS = '''
def register_mcp_tools(registry) -> None:
    @registry.tool(read_only=True)
    def get_status(name: str) -> dict:
        """Get the status."""
        return {"name": name}
'''


@pytest.fixture(name="fake_package")
def fixture_fake_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """
    horey.horey_fake_api exposing a single tool, with its configuration file (as in test_mcp_server.py).
    """

    package_dir_path = tmp_path / "horey" / "horey_fake_api"
    package_dir_path.mkdir(parents=True)
    (package_dir_path / "__init__.py").write_text("")
    (package_dir_path / "mcp_tools.py").write_text(FAKE_MCP_TOOLS)

    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    (configurations_dir_path / "horey_fake_api_configuration.json").write_text("{}")

    monkeypatch.syspath_prepend(str(tmp_path))
    return configurations_dir_path


@pytest.fixture(name="rsa_keys", scope="module")
def fixture_rsa_keys() -> list[rsa.RSAPrivateKey]:
    return [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)]


def private_pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")


# pylint: disable-next=too-many-instance-attributes
class FakeOkta:
    """
    The Okta org authorization server endpoints, configurable per test. Records every request and every secret it
    issues or receives.

    """

    def __init__(self, keys: list[rsa.RSAPrivateKey]) -> None:
        self.key = keys[0]
        self.signing_key = keys[0]
        self.requests: list[httpx.Request] = []
        self.nonce: str | None = None
        self.login_claims: dict[str, Any] = {}
        self.refresh_claims: dict[str, Any] = {}
        self.issue_refresh_token = True
        self.rotate_refresh_token = False
        self.refresh_error: tuple[int, dict[str, Any]] | None = None
        self.refresh_raises = False
        self.current_refresh_token: str | None = None
        self.used_refresh_tokens: list[str] = []
        self.code_verifiers: list[str] = []
        self.issued: list[str] = []
        self.revoked: list[dict[str, str]] = []
        self.counter = 0

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def oidc(self) -> OktaOIDC:
        return OktaOIDC(ISSUER, OKTA_CLIENT_ID, OKTA_CLIENT_SECRET, transport=self.transport)

    def new_value(self, prefix: str) -> str:
        self.counter += 1
        value = f"{prefix}-{self.counter}-{secrets.token_hex(4)}"
        self.issued.append(value)
        return value

    def id_token(self, overrides: dict[str, Any], nonce: str | None) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {"iss": ISSUER, "aud": OKTA_CLIENT_ID, "sub": OKTA_SUB, "iat": now, "exp": now + 3600,
                                  "auth_time": now, "preferred_username": LOGIN, "email": LOGIN,
                                  "groups": ["group-horey", "group-horey-other"], "amr": ["pwd"]}
        if nonce:
            claims["nonce"] = nonce
        claims.update(overrides)
        claims = {key: value for key, value in claims.items() if value is not None}
        token = jwt.encode(claims, private_pem(self.signing_key), algorithm="RS256", headers={"kid": KID})
        self.issued.append(token)
        return token

    def requests_to(self, path: str) -> list[httpx.Request]:
        return [request for request in self.requests if request.url.path == path]

    @staticmethod
    def form(request: httpx.Request) -> dict[str, str]:
        return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/oauth2/v1/authorize",
                "token_endpoint": f"{ISSUER}/oauth2/v1/token", "jwks_uri": f"{ISSUER}/oauth2/v1/keys",
                "revocation_endpoint": f"{ISSUER}/oauth2/v1/revoke", "userinfo_endpoint": f"{ISSUER}/oauth2/v1/userinfo"})
        if path == "/oauth2/v1/keys":
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            return httpx.Response(200, json={"keys": [{**jwk, "kid": KID, "alg": "RS256", "use": "sig"}]})
        expected_auth = "Basic " + base64.b64encode(f"{OKTA_CLIENT_ID}:{OKTA_CLIENT_SECRET}".encode()).decode()
        if request.headers.get("Authorization") != expected_auth:
            return httpx.Response(401, json={"error": "invalid_client"})
        if path == "/oauth2/v1/token":
            return self.token(self.form(request))
        if path == "/oauth2/v1/revoke":
            self.revoked.append(self.form(request))
            return httpx.Response(200)
        return httpx.Response(404)

    def token(self, form: dict[str, str]) -> httpx.Response:
        if form.get("grant_type") == "authorization_code":
            self.code_verifiers.append(form.get("code_verifier", ""))
            if form.get("code") != OKTA_CODE or not form.get("code_verifier"):
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "bad code"})
            payload = {"token_type": "Bearer", "expires_in": 3600, "scope": " ".join(DEFAULT_OKTA_SCOPES),
                       "access_token": self.new_value("okta-access-horey"),
                       "id_token": self.id_token(self.login_claims, self.nonce)}
            if self.issue_refresh_token:
                self.current_refresh_token = self.new_value("okta-refresh-horey")
                payload["refresh_token"] = self.current_refresh_token
            return httpx.Response(200, json=payload)

        if form.get("grant_type") == "refresh_token":
            self.used_refresh_tokens.append(form.get("refresh_token", ""))
            if self.refresh_raises:
                raise httpx.ConnectError("connection refused")
            if self.refresh_error:
                return httpx.Response(self.refresh_error[0], json=self.refresh_error[1])
            if form.get("refresh_token") != self.current_refresh_token:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "unknown token"})
            payload = {"token_type": "Bearer", "expires_in": 3600, "scope": form.get("scope", ""),
                       "access_token": self.new_value("okta-access-horey"),
                       "id_token": self.id_token(self.refresh_claims, None)}
            if self.rotate_refresh_token:
                self.current_refresh_token = self.new_value("okta-refresh-horey")
                payload["refresh_token"] = self.current_refresh_token
            return httpx.Response(200, json=payload)
        return httpx.Response(400, json={"error": "unsupported_grant_type"})


def okta_configuration(configurations_dir_path: Path, **overrides: Any) -> MCPServerConfigurationPolicy:
    configuration = MCPServerConfigurationPolicy()
    configuration.configurations_dir_path = str(configurations_dir_path)
    configuration.packages = "horey_fake_api"
    configuration.public_url = PUBLIC_URL
    configuration.okta_issuer = ISSUER
    configuration.okta_client_id = OKTA_CLIENT_ID
    configuration.okta_client_secret = OKTA_CLIENT_SECRET
    configuration.okta_allowed_groups = list(ALLOWED_GROUPS)
    for name, value in overrides.items():
        setattr(configuration, name, value)
    return configuration


def make_okta_server(configurations_dir_path: Path, fake: FakeOkta, **overrides: Any) -> HoreyMCPServer:
    server = HoreyMCPServer(okta_configuration(configurations_dir_path, **overrides))
    server.load_tools()
    assert isinstance(server.oauth_provider, OktaOAuthProvider)
    # The test hook: the fake Okta, before the first login.
    server.oauth_provider.oidc = fake.oidc()
    return server


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


class Harness:
    """
    A TestClient on the server, recording every response.

    """

    def __init__(self, client: TestClient, server: HoreyMCPServer, fake: FakeOkta) -> None:
        self.client = client
        self.server = server
        self.fake = fake
        self.responses: list[httpx.Response] = []
        self.horey_tokens: list[str] = []

    @property
    def provider(self) -> OktaOAuthProvider:
        assert isinstance(self.server.oauth_provider, OktaOAuthProvider)
        return self.server.oauth_provider

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = self.client.request(method, path, follow_redirects=False, **kwargs)
        self.responses.append(response)
        return response

    def register(self) -> str:
        registration = self.request("POST", "/register", json={
            "redirect_uris": [CLIENT_REDIRECT_URI], "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "client_name": "client-horey"})
        assert registration.status_code == 201, registration.text
        return registration.json()["client_id"]

    def authorize(self, client_id: str) -> tuple[str, str, dict[str, list[str]]]:
        """
        :return: the MCP client PKCE verifier and challenge, the Okta authorize query.
        """

        verifier, challenge = pkce_pair()
        authorize = self.request("GET", "/authorize", params={
            "response_type": "code", "client_id": client_id, "redirect_uri": CLIENT_REDIRECT_URI,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "state-horey", "scope": "mcp"})
        assert authorize.status_code == 302, authorize.text
        okta_url = urlparse(authorize.headers["location"])
        assert f"{okta_url.scheme}://{okta_url.netloc}{okta_url.path}" == f"{ISSUER}/oauth2/v1/authorize"
        okta_query = parse_qs(okta_url.query)
        self.fake.nonce = okta_query["nonce"][0]
        return verifier, challenge, okta_query

    def callback(self, state: str, **params: str) -> httpx.Response:
        return self.request("GET", OktaOAuthProvider.CALLBACK_PATH, params={"state": state, **params})

    def login(self) -> tuple[str, str, httpx.Response]:
        """
        Register, authorize, Okta callback with OKTA_CODE.

        :return: client id, MCP client PKCE verifier, the callback response.
        """

        client_id = self.register()
        verifier, _, okta_query = self.authorize(client_id)
        return client_id, verifier, self.callback(okta_query["state"][0], code=OKTA_CODE)

    def token(self, client_id: str, verifier: str, callback: httpx.Response) -> httpx.Response:
        assert callback.status_code == 302, callback.text
        query = parse_qs(urlparse(callback.headers["location"]).query)
        assert "error" not in query, query
        response = self.request("POST", "/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "code": query["code"][0],
            "redirect_uri": CLIENT_REDIRECT_URI, "code_verifier": verifier})
        self.remember_tokens(response)
        return response

    def full_login(self) -> tuple[str, dict[str, Any]]:
        client_id, verifier, callback = self.login()
        response = self.token(client_id, verifier, callback)
        assert response.status_code == 200, response.text
        return client_id, response.json()

    def refresh(self, client_id: str, refresh_token: str) -> httpx.Response:
        response = self.request("POST", "/token", data={"grant_type": "refresh_token", "client_id": client_id,
                                                        "refresh_token": refresh_token})
        self.remember_tokens(response)
        return response

    def remember_tokens(self, response: httpx.Response) -> None:
        if response.status_code == 200:
            self.horey_tokens += [value for key, value in response.json().items() if key.endswith("_token") and value]

    def access_token(self, value: str) -> Any:
        return asyncio.run(self.provider.load_access_token(value))

    def mcp(self, access_token: str, payload: dict[str, Any], session_id: str | None = None) -> httpx.Response:
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access_token}"}
        if session_id:
            headers["mcp-session-id"] = session_id
        return self.request("POST", "/mcp", json=payload, headers=headers)

    def initialize(self, access_token: str) -> httpx.Response:
        return self.mcp(access_token, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "client-horey", "version": "1.0.0"}}})


def assert_no_secrets(harness: Harness, caplog: pytest.LogCaptureFixture) -> None:
    """
    Test 16: no Okta secret in any response or server log line, no horey token in the log.
    The test client's own request log lines (its callback URL carries the Okta code) are not server logs.
    Called in the fixture teardown: caplog.records holds the teardown records only, the setup and call ones are read
    explicitly.
    """

    records = [*caplog.get_records("setup"), *caplog.get_records("call"), *caplog.records]
    assert records
    server_log = "\n".join(record.getMessage() for record in records
                           if not (record.name.startswith("httpx") and f"{PUBLIC_URL}/" in record.getMessage()))
    responses = [f"{response.text} {response.headers.get('location', '')}" for response in harness.responses]
    okta_secrets = [OKTA_CLIENT_SECRET, OKTA_CODE, *harness.fake.issued, *harness.fake.code_verifiers]
    for secret in okta_secrets:
        assert secret not in server_log, secret
        for text in responses:
            assert secret not in text, secret
    for token in harness.horey_tokens:
        assert token not in server_log


@pytest.fixture(name="fake")
def fixture_fake(rsa_keys: list[rsa.RSAPrivateKey]) -> FakeOkta:
    return FakeOkta(rsa_keys)


@pytest.fixture(name="okta")
def fixture_okta(fake_package: Path, fake: FakeOkta, caplog: pytest.LogCaptureFixture,
                 request: pytest.FixtureRequest) -> Iterator[Harness]:
    """
    One server per test, its TestClient, the fake Okta. Server configuration overrides: parametrize "okta"
    indirectly with a dict.
    """

    caplog.set_level(logging.DEBUG)
    server = make_okta_server(fake_package, fake, **getattr(request, "param", {}))
    with TestClient(server.mcp_server.streamable_http_app(), base_url=PUBLIC_URL) as client:
        harness = Harness(client, server, fake)
        yield harness
    assert_no_secrets(harness, caplog)


def redirect_query(response: httpx.Response) -> dict[str, list[str]]:
    assert response.status_code == 302, response.text
    redirect = urlparse(response.headers["location"])
    assert f"{redirect.scheme}://{redirect.netloc}{redirect.path}" == CLIENT_REDIRECT_URI
    return parse_qs(redirect.query)


# region login


def test_unauthenticated(okta: Harness) -> None:
    response = okta.request("POST", "/mcp", json={})
    assert response.status_code == 401
    assert "resource_metadata" in response.headers["www-authenticate"]
    assert okta.request("GET", "/.well-known/oauth-authorization-server").json()["issuer"] == PUBLIC_URL
    assert okta.request("GET", "/.well-known/oauth-protected-resource/mcp").json()["resource"] == f"{PUBLIC_URL}/mcp"
    health = okta.request("GET", HoreyMCPServer.HEALTH_CHECK_PATH)
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "loaded_packages": ["horey_fake_api"]}
    unknown = okta.callback("unknown-horey", code=OKTA_CODE)
    assert unknown.status_code == 400
    assert unknown.text == "Unknown or expired login, start the authentication again"
    assert not okta.fake.requests_to("/oauth2/v1/token")


def test_authorize_redirect(okta: Harness) -> None:
    _, _, okta_query = okta.authorize(okta.register())
    assert okta_query["client_id"] == [OKTA_CLIENT_ID]
    assert okta_query["redirect_uri"] == [f"{PUBLIC_URL}/oauth/okta/callback"]
    assert okta_query["response_type"] == ["code"]
    assert okta_query["scope"] == ["openid email profile groups offline_access"]
    assert okta_query["code_challenge_method"] == ["S256"]
    assert len(okta_query["state"][0]) >= 43 and len(okta_query["nonce"][0]) >= 43
    assert len(okta_query["code_challenge"][0]) == 43


def test_login_flow(okta: Harness) -> None:
    client_id = okta.register()
    verifier, _, okta_query = okta.authorize(client_id)
    callback = okta.callback(okta_query["state"][0], code=OKTA_CODE)
    query = redirect_query(callback)
    assert query["state"] == ["state-horey"] and query["code"]

    response = okta.token(client_id, verifier, callback)
    assert response.status_code == 200, response.text
    tokens = response.json()
    assert tokens["refresh_token"]
    access_token = okta.access_token(tokens["access_token"])
    assert access_token.subject == LOGIN
    assert access_token.claims == {"groups": ["group-horey"], "okta_sub": OKTA_SUB}
    assert okta.initialize(tokens["access_token"]).status_code == 200

    # The Okta token request: Basic client authentication (the fake answers 401 otherwise) and the PKCE verifier of
    # the challenge sent to Okta.
    token_request = okta.fake.requests_to("/oauth2/v1/token")[-1]
    form = FakeOkta.form(token_request)
    assert form["grant_type"] == "authorization_code" and form["code"] == OKTA_CODE
    assert form["redirect_uri"] == f"{PUBLIC_URL}/oauth/okta/callback"
    assert token_request.headers["Authorization"].startswith("Basic ")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
    assert challenge == okta_query["code_challenge"][0]
    assert len(okta.provider.sessions) == 1 and len(okta.provider.refresh_token_sessions) == 1
    assert not okta.provider.code_sessions


def test_audit_log(okta: Harness, caplog: pytest.LogCaptureFixture) -> None:
    _, tokens = okta.full_login()
    initialize = okta.initialize(tokens["access_token"])
    assert initialize.status_code == 200, initialize.text
    session_id = initialize.headers["mcp-session-id"]
    okta.mcp(tokens["access_token"], {"jsonrpc": "2.0", "method": "notifications/initialized"}, session_id)
    call = okta.mcp(tokens["access_token"], {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "horey_fake_api_get_status", "arguments": {"name": "repo-horey-argument"}}}, session_id)
    assert call.status_code == 200 and "repo-horey-argument" in call.text, call.text

    audit = [record.getMessage() for record in caplog.records if record.getMessage().startswith("MCP tool call:")]
    assert len(audit) == 1, audit
    assert audit[0].startswith(f"MCP tool call: user={LOGIN} tool=horey_fake_api_get_status result=ok duration_ms=")
    assert "repo-horey-argument" not in audit[0]

    # Not over HTTP: no access token.
    caplog.clear()
    asyncio.run(okta.server.mcp_server.call_tool("horey_fake_api_get_status", {"name": "repo-horey"}))
    assert any(record.getMessage().startswith("MCP tool call: user=anonymous tool=horey_fake_api_get_status "
                                              "result=ok") for record in caplog.records)


def assert_denied(okta: Harness, callback: httpx.Response, description: str) -> dict[str, list[str]]:
    query = redirect_query(callback)
    assert query["error"] == ["access_denied"], query
    assert description in query["error_description"][0], query
    assert "code" not in query
    assert not okta.provider.authorization_codes
    assert not okta.provider.sessions
    return query


def test_user_not_in_allowed_group(okta: Harness) -> None:
    okta.fake.login_claims = {"groups": ["group-horey-other"]}
    _, _, callback = okta.login()
    assert_denied(okta, callback, f"{LOGIN} is not in an allowed group")


def test_no_groups_claim(okta: Harness, caplog: pytest.LogCaptureFixture) -> None:
    okta.fake.login_claims = {"groups": None}
    _, _, callback = okta.login()
    assert_denied(okta, callback, "no groups claim")
    assert "configure the Okta app's groups claim filter and request the groups scope" in caplog.text


def test_okta_error_access_denied(okta: Harness, caplog: pytest.LogCaptureFixture) -> None:
    client_id = okta.register()
    _, _, okta_query = okta.authorize(client_id)
    callback = okta.callback(okta_query["state"][0], error="access_denied",
                             error_description="User is not assigned to the client application.\r\nInjected")
    query = assert_denied(okta, callback, "Okta login failed: access_denied")
    assert query["error_description"] == ["Okta login failed: access_denied: User is not assigned to the client "
                                          "application.Injected"]
    assert "Okta login failed: access_denied" in caplog.text
    assert not okta.fake.requests_to("/oauth2/v1/token")


@pytest.mark.parametrize("claims, signed_by_other_key", [
    ({"nonce": "nonce-horey-other"}, False),
    ({"aud": "client-horey-other"}, False),
    ({"iss": f"{ISSUER}/oauth2/default"}, False),
    ({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200}, False),
    ({}, True),
])
def test_invalid_id_token(okta: Harness, rsa_keys: list[rsa.RSAPrivateKey], claims: dict[str, Any],
                          signed_by_other_key: bool) -> None:
    okta.fake.login_claims = claims
    if signed_by_other_key:
        okta.fake.signing_key = rsa_keys[1]
    _, _, callback = okta.login()
    assert_denied(okta, callback, "Okta ID token rejected")


def test_okta_code_exchange_failure(okta: Harness) -> None:
    client_id = okta.register()
    _, _, okta_query = okta.authorize(client_id)
    query = redirect_query(okta.callback(okta_query["state"][0], code="okta-code-horey-wrong"))
    assert query["error"] == ["server_error"]
    assert query["error_description"] == ["Okta code exchange failed"]
    assert not okta.provider.authorization_codes


@pytest.mark.parametrize("okta", [{"okta_required_amr": ["mfa"]}], indirect=True)
@pytest.mark.parametrize("amr, allowed", [(["pwd"], False), (["pwd", "mfa"], True), (None, False)])
def test_required_amr(okta: Harness, amr: list[str] | None, allowed: bool) -> None:
    okta.fake.login_claims = {"amr": amr}
    client_id, verifier, callback = okta.login()
    if allowed:
        assert okta.token(client_id, verifier, callback).status_code == 200
    else:
        assert_denied(okta, callback, "did not authenticate with one of the required methods")


def test_replayed_callback(okta: Harness) -> None:
    client_id = okta.register()
    _, _, okta_query = okta.authorize(client_id)
    first = okta.callback(okta_query["state"][0], code=OKTA_CODE)
    assert first.status_code == 302 and "code" in redirect_query(first)
    assert okta.callback(okta_query["state"][0], code=OKTA_CODE).status_code == 400
    assert len(okta.fake.requests_to("/oauth2/v1/token")) == 1


def test_no_okta_refresh_token(okta: Harness, caplog: pytest.LogCaptureFixture) -> None:
    okta.fake.issue_refresh_token = False
    _, tokens = okta.full_login()
    assert "refresh_token" not in tokens
    assert okta.access_token(tokens["access_token"]).subject == LOGIN
    assert not okta.provider.sessions and not okta.provider.refresh_token_sessions
    assert "offline_access not granted" in caplog.text


# endregion

# region refresh and revoke


def test_refresh(okta: Harness) -> None:
    okta.fake.rotate_refresh_token = True
    client_id, tokens = okta.full_login()
    first_okta_refresh_token = okta.fake.current_refresh_token

    refreshed = okta.refresh(client_id, tokens["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text
    new_tokens = refreshed.json()
    assert okta.fake.used_refresh_tokens == [first_okta_refresh_token]
    assert okta.fake.current_refresh_token != first_okta_refresh_token
    assert okta.access_token(tokens["access_token"]) is None
    new_access_token = okta.access_token(new_tokens["access_token"])
    assert new_access_token.subject == LOGIN
    assert new_access_token.claims == {"groups": ["group-horey"], "okta_sub": OKTA_SUB}
    assert okta.initialize(new_tokens["access_token"]).status_code == 200
    assert okta.refresh(client_id, tokens["refresh_token"]).status_code == 400

    # The rotated Okta refresh token is used next time.
    rotated = okta.fake.current_refresh_token
    assert okta.refresh(client_id, new_tokens["refresh_token"]).status_code == 200
    assert okta.fake.used_refresh_tokens == [first_okta_refresh_token, rotated]
    assert len(okta.provider.sessions) == 1 and len(okta.provider.refresh_token_sessions) == 1


def test_refresh_without_okta_rotation(okta: Harness) -> None:
    client_id, tokens = okta.full_login()
    okta_refresh_token = okta.fake.current_refresh_token
    second = okta.refresh(client_id, tokens["refresh_token"]).json()
    assert okta.refresh(client_id, second["refresh_token"]).status_code == 200
    assert okta.fake.used_refresh_tokens == [okta_refresh_token, okta_refresh_token]


def assert_refresh_fails_closed(okta: Harness, client_id: str, tokens: dict[str, Any]) -> None:
    refreshed = okta.refresh(client_id, tokens["refresh_token"])
    assert refreshed.status_code == 400, refreshed.text
    assert refreshed.json() == {"error": "invalid_grant",
                                "error_description": "Okta session is no longer valid, log in again"}
    assert not okta.provider.sessions and not okta.provider.refresh_token_sessions
    assert okta.access_token(tokens["access_token"]) is None
    second = okta.refresh(client_id, tokens["refresh_token"])
    assert second.status_code == 400 and second.json()["error"] == "invalid_grant"


def test_refresh_after_removal_from_group(okta: Harness, caplog: pytest.LogCaptureFixture) -> None:
    client_id, tokens = okta.full_login()
    okta.fake.refresh_claims = {"groups": ["group-horey-other"]}
    assert_refresh_fails_closed(okta, client_id, tokens)
    assert f"Okta refresh rejected for {LOGIN}: OktaIdentityError {LOGIN} is not in an allowed group" in caplog.text


@pytest.mark.parametrize("failure", ["invalid_grant", "server_error", "transport", "other_user"])
def test_refresh_okta_failure(okta: Harness, failure: str) -> None:
    client_id, tokens = okta.full_login()
    if failure == "invalid_grant":
        okta.fake.refresh_error = (400, {"error": "invalid_grant", "error_description": "The refresh token is invalid"})
    elif failure == "server_error":
        okta.fake.refresh_error = (503, {"error": "temporarily_unavailable"})
    elif failure == "transport":
        okta.fake.refresh_raises = True
    else:
        okta.fake.refresh_claims = {"sub": "00uHOREY000000000002"}
    assert_refresh_fails_closed(okta, client_id, tokens)


def test_revoke(okta: Harness) -> None:
    client_id, tokens = okta.full_login()
    okta_refresh_token = okta.fake.current_refresh_token
    # The SDK RevocationRequest declares client_secret without a default: a public client sends it empty.
    revoked = okta.request("POST", "/revoke", data={"token": tokens["access_token"], "client_id": client_id,
                                                    "client_secret": ""})
    assert revoked.status_code == 200, revoked.text
    assert okta.fake.revoked == [{"token": okta_refresh_token, "token_type_hint": "refresh_token"}]
    assert okta.access_token(tokens["access_token"]) is None
    assert not okta.provider.sessions and not okta.provider.refresh_token_sessions
    assert okta.refresh(client_id, tokens["refresh_token"]).status_code == 400
    assert okta.initialize(tokens["access_token"]).status_code == 401


# endregion

# region configuration


def test_configuration_from_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOREY_MCP_AUTH_PROVIDER", "okta")
    monkeypatch.setenv("HOREY_MCP_OKTA_ISSUER", "https://org-horey.okta.com/")
    monkeypatch.setenv("HOREY_MCP_OKTA_CLIENT_ID", OKTA_CLIENT_ID)
    monkeypatch.setenv("HOREY_MCP_OKTA_CLIENT_SECRET", OKTA_CLIENT_SECRET)
    monkeypatch.setenv("HOREY_MCP_OKTA_ALLOWED_GROUPS", "group-horey, group-horey-admins")
    monkeypatch.setenv("HOREY_MCP_OKTA_SCOPES", "openid,groups,email")
    monkeypatch.setenv("HOREY_MCP_OKTA_REQUIRED_AMR", "mfa")
    configuration = MCPServerConfigurationPolicy()
    configuration.init_from_environ()
    assert configuration.resolve_auth_provider() == "okta"
    assert configuration.okta_issuer == ISSUER
    assert configuration.okta_allowed_groups == ALLOWED_GROUPS
    assert configuration.okta_scopes == ["openid", "groups", "email"]
    assert configuration.okta_required_amr == ["mfa"]


def test_configuration_from_file(tmp_path: Path) -> None:
    file_path = tmp_path / "mcp_server_configuration.json"
    file_path.write_text(json.dumps({"okta_issuer": ISSUER, "okta_client_id": OKTA_CLIENT_ID,
                                     "okta_allowed_groups": ["group-horey"], "public_url": "https://mcp.horey.com:1443"}))
    configuration = MCPServerConfigurationPolicy()
    configuration.configuration_file_full_path = str(file_path)
    configuration.init_from_file()
    assert configuration.resolve_auth_provider() == "okta"
    assert configuration.okta_allowed_groups == ["group-horey"]
    assert configuration.okta_scopes == list(DEFAULT_OKTA_SCOPES)
    assert configuration.okta_required_amr is None
    assert configuration.public_url == "https://mcp.horey.com:1443"


def test_auth_provider_resolution(fake_package: Path) -> None:
    configuration = MCPServerConfigurationPolicy()
    assert configuration.resolve_auth_provider() is None
    configuration.google_oauth_client_id = "client-horey.apps.googleusercontent.com"
    assert configuration.resolve_auth_provider() == "google"
    configuration.okta_client_id = OKTA_CLIENT_ID
    with pytest.raises(ValueError, match="configure one auth provider"):
        configuration.resolve_auth_provider()
    with pytest.raises(ValueError, match="configure one auth provider"):
        HoreyMCPServer(okta_configuration(fake_package, google_oauth_client_id="client-horey.apps.googleusercontent.com",
                                          google_oauth_client_secret="secret-horey-google",
                                          google_oauth_allowed_emails=LOGIN))

    configuration = MCPServerConfigurationPolicy()
    configuration.auth_provider = "OKTA"
    with pytest.raises(ValueError, match="okta_client_id must be set when auth_provider is okta"):
        configuration.resolve_auth_provider()
    with pytest.raises(ValueError, match="auth_provider must be one of"):
        configuration.auth_provider = "github"
    configuration.auth_provider = ""
    assert configuration.auth_provider is None


@pytest.mark.parametrize("overrides, key", [
    ({"okta_allowed_groups": None}, "okta_allowed_groups"),
    ({"okta_client_secret": None}, "okta_client_secret"),
    ({"public_url": None}, "public_url"),
    ({"okta_issuer": None}, "okta_issuer"),
    ({"okta_issuer": "http://org-horey.okta.com"}, "okta_issuer"),
])
def test_okta_configuration_required(fake_package: Path, overrides: dict[str, Any], key: str) -> None:
    with pytest.raises(ValueError, match=f"^{key} must be set when Okta OAuth is enabled") as error_info:
        HoreyMCPServer(okta_configuration(fake_package, **overrides))
    assert OKTA_CLIENT_SECRET not in str(error_info.value)


def test_okta_configuration_invalid_values() -> None:
    configuration = MCPServerConfigurationPolicy()
    with pytest.raises(ValueError, match="without ','"):
        configuration.okta_allowed_groups = ["group-horey,group-horey-admins"]
    with pytest.raises(ValueError, match="okta_scopes must contain openid, groups, missing: groups"):
        configuration.okta_scopes = "openid email offline_access"
    configuration.okta_scopes = ""
    assert configuration.okta_scopes == list(DEFAULT_OKTA_SCOPES)


def test_okta_server_startup(fake_package: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    server = HoreyMCPServer(okta_configuration(fake_package))
    assert server.auth_provider == "okta"
    assert isinstance(server.oauth_provider, OktaOAuthProvider)
    assert server.oauth_provider.oidc.issuer == ISSUER
    assert server.oauth_provider.oidc.token_endpoint_auth_method == "client_secret_basic"
    assert (f"Authentication: okta (issuer {ISSUER}, allowed groups: ['group-horey', 'group-horey-admins'])"
            in caplog.text)
    assert OKTA_CLIENT_SECRET not in caplog.text
    assert OKTA_CLIENT_SECRET not in repr(server.oauth_provider.oidc)


def test_no_authentication_logged(fake_package: Path, caplog: pytest.LogCaptureFixture) -> None:
    configuration = MCPServerConfigurationPolicy()
    configuration.configurations_dir_path = str(fake_package)
    HoreyMCPServer(configuration)
    assert [record.levelname for record in caplog.records if "Authentication: NONE" in record.getMessage()] == [
        "WARNING"]


def test_check_identity(fake_package: Path, fake: FakeOkta) -> None:
    server = make_okta_server(fake_package, fake)
    assert isinstance(server.oauth_provider, OktaOAuthProvider)
    provider = server.oauth_provider
    claims = {"sub": OKTA_SUB, "preferred_username": "USER-HOREY@horey.com", "groups": ["group-horey-admins"]}
    assert provider.check_identity(claims) == LOGIN
    assert provider.check_claims({**claims, "preferred_username": None, "email": LOGIN}) == (
        LOGIN, ["group-horey-admins"])
    for bad_claims in ({**claims, "sub": None}, {**claims, "preferred_username": None},
                       {**claims, "groups": "group-horey"}, {**claims, "groups": ["Group-Horey"]}):
        with pytest.raises(OktaIdentityError):
            provider.check_identity(bad_claims)


def test_callback_query_redacted_in_access_log() -> None:
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:5000", "GET", f"/oauth/okta/callback?state=s&code={OKTA_CODE}", "1.1", 302),
                               None)
    other = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                              ("127.0.0.1:5000", "GET", "/health?probe=1", "1.1", 200), None)
    log_filter = CallbackQueryRedactingFilter([OktaOAuthProvider.CALLBACK_PATH])
    assert log_filter.filter(record) and log_filter.filter(other)
    assert record.getMessage() == '127.0.0.1:5000 - "GET /oauth/okta/callback?[redacted] HTTP/1.1" 302'
    assert other.getMessage() == '127.0.0.1:5000 - "GET /health?probe=1 HTTP/1.1" 200'


# endregion


def test_expired_tokens_purged_with_their_session(okta: Harness) -> None:
    client_id, tokens = okta.full_login()
    assert len(okta.provider.sessions) == 1
    okta.provider.refresh_tokens[tokens["refresh_token"]].expires_at = int(time.time()) - 1
    okta.provider.access_tokens[tokens["access_token"]].expires_at = int(time.time()) - 1
    # The next login purges them.
    okta.authorize(client_id)
    assert not okta.provider.refresh_tokens and not okta.provider.access_tokens
    assert not okta.provider.sessions and not okta.provider.refresh_token_sessions
