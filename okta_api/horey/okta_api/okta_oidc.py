"""
Generic async OpenID Connect client for Okta: the org authorization server (issuer = the org URL) or a custom one
(issuer = <org URL>/oauth2/<id>). Authorization Code + PKCE, ID token validation against the JWKS, refresh,
revocation. Needs no Okta admin permission.

build_client_assertion is the private_key_jwt client assertion, also used by OktaAPI in the service_app auth mode.

Secrets (client secret, private key, client assertions, authorization codes, PKCE verifiers, access, refresh and ID
tokens) never appear in logs, exception messages or repr().
"""

import asyncio
import base64
import dataclasses
import hashlib
import hmac
import secrets
import time
import uuid
from collections.abc import Callable
from types import TracebackType
from typing import Any, Self
from urllib.parse import quote, urlencode, urlsplit

import httpx
import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from horey.h_logger import get_logger
from horey.okta_api import __version__

logger = get_logger()

CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
# Okta rejects client assertions whose exp is more than one hour after iat.
MAX_CLIENT_ASSERTION_LIFETIME_SECONDS = 3600
DISCOVERY_PATH = "/.well-known/openid-configuration"
REQUIRED_DISCOVERY_KEYS = ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri")
TOKEN_ENDPOINT_AUTH_METHODS = ("client_secret_basic", "client_secret_post", "private_key_jwt", "none")
CLIENT_SECRET_METHODS = ("client_secret_basic", "client_secret_post")
LOCAL_HOSTS = ("localhost", "127.0.0.1")
PKCE_METHOD = "S256"
REQUIRED_ID_TOKEN_CLAIMS = ["exp", "iat", "iss", "aud", "sub"]
ERROR_DESCRIPTION_LENGTH = 300
USER_AGENT = f"horey.okta_api/{__version__}"


# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def build_client_assertion(client_id: str, audience: str, private_key_pem: str, key_id: str | None = None,
                           lifetime_seconds: int = 300, clock: Callable[[], float] = time.time) -> str:
    """
    A private_key_jwt client assertion (RFC 7523): an RS256 JWT signed with the client's private key.

    :param client_id: iss and sub.
    :param audience: aud: the URL of the endpoint the assertion is sent to, e.g. the token endpoint.
    :param private_key_pem: PEM RSA private key text.
    :param key_id: the "kid" header, the id of the public key registered in Okta. Omitted when None.
    :param lifetime_seconds: exp - iat, at most 3600 (Okta's limit).
    :param clock: epoch seconds.
    :return: the JWT. Raises ValueError for an invalid key, without the key text.
    """

    if not isinstance(lifetime_seconds, int) or not 0 < lifetime_seconds <= MAX_CLIENT_ASSERTION_LIFETIME_SECONDS:
        raise ValueError(f"lifetime_seconds must be between 1 and {MAX_CLIENT_ASSERTION_LIFETIME_SECONDS}, "
                         f"received: {lifetime_seconds!r}")

    issued_at = int(clock())
    claims = {"iss": client_id, "sub": client_id, "aud": audience, "iat": issued_at,
              "exp": issued_at + lifetime_seconds, "jti": uuid.uuid4().hex}
    try:
        return jwt.encode(claims, private_key_pem, algorithm="RS256", headers={"kid": key_id} if key_id else None)
    except (ValueError, TypeError, jwt.PyJWTError, UnsupportedAlgorithm):
        # from None: never chain anything derived from the key.
        raise ValueError("The private key is not a valid PEM RSA private key") from None


@dataclasses.dataclass(frozen=True)
class PKCEPair:
    """
    A PKCE code verifier (secret, not in repr) and its S256 challenge.

    """

    verifier: str = dataclasses.field(repr=False)
    challenge: str
    method: str = PKCE_METHOD


@dataclasses.dataclass(frozen=True)
class OIDCTokens:
    """
    A token endpoint response. The token values are not in repr().
    refresh_token is None when Okta did not return one: no rotation, keep the previous refresh token.

    """

    token_type: str
    expires_in: int | None
    scope: str | None
    access_token: str = dataclasses.field(repr=False)
    id_token: str | None = dataclasses.field(default=None, repr=False)
    refresh_token: str | None = dataclasses.field(default=None, repr=False)


def generate_pkce_pair() -> PKCEPair:
    """
    A PKCE pair (RFC 7636): the verifier is 86 characters (43-128 allowed), challenge = base64url(sha256(verifier))
    without "=" padding.

    :return:
    """

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return PKCEPair(verifier=verifier, challenge=challenge, method=PKCE_METHOD)


def generate_state() -> str:
    """
    An OAuth state value.

    :return:
    """

    return secrets.token_urlsafe(32)


def generate_nonce() -> str:
    """
    An OIDC nonce value.

    :return:
    """

    return secrets.token_urlsafe(32)


def is_forbidden_algorithm(algorithm: str) -> bool:
    """
    "none" and the HMAC algorithms are never accepted for ID tokens: a client secret must not verify a token.

    :param algorithm:
    :return:
    """

    return algorithm.lower() == "none" or algorithm.upper().startswith("HS")


class OktaOIDCError(Exception):
    """
    An OIDC operation failed.

    error: the OAuth error code (invalid_grant, invalid_client, ...) or a local one: invalid_id_token,
    discovery_failed, jwks_failed, token_request_failed, revocation_failed, revocation_not_supported,
    userinfo_failed, userinfo_not_supported.
    str() never contains token values.
    """

    def __init__(self, error: str, description: str | None = None, status_code: int | None = None) -> None:
        self.error = error
        self.description = " ".join(str(description).split())[:ERROR_DESCRIPTION_LENGTH] if description else None
        self.status_code = status_code
        super().__init__(self.generate_message())

    def __reduce__(self) -> tuple[Any, ...]:
        return self.__class__, (self.error, self.description, self.status_code)

    @property
    def is_invalid_grant(self) -> bool:
        """
        The code, refresh token or verifier was rejected: the user must log in again.

        :return:
        """

        return self.error == "invalid_grant"

    def generate_message(self) -> str:
        """
        One line: the error, its description and the HTTP status.

        :return:
        """

        message = f"Okta OIDC {self.error}"
        if self.description:
            message += f": {self.description}"
        if self.status_code is not None:
            message += f" (HTTP {self.status_code})"
        return message


# pylint: disable-next=too-many-instance-attributes
class OktaOIDC:
    """
    Async OIDC client of one Okta app. Safe to share between concurrent requests: discovery and the JWKS are fetched
    once, under asyncio locks.

    """

    # pylint: disable-next=too-many-arguments
    def __init__(self, issuer: str, client_id: str, client_secret: str | None = None, *,
                 token_endpoint_auth_method: str = "client_secret_basic",
                 private_key_pem: str | None = None, private_key_id: str | None = None,
                 allowed_algorithms: tuple[str, ...] = ("RS256",),
                 leeway_seconds: int = 60,
                 jwks_cache_seconds: int = 3600,
                 min_jwks_refetch_interval_seconds: int = 60,
                 timeout_seconds: float = 30,
                 transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        """
        :param issuer: the authorization server issuer: the org URL for the org authorization server,
            <org URL>/oauth2/<id> for a custom one. A trailing "/" is stripped.
        :param client_id: the Okta app client ID.
        :param client_secret: for client_secret_basic and client_secret_post.
        :param token_endpoint_auth_method: client_secret_basic, client_secret_post, private_key_jwt or none.
        :param private_key_pem: for private_key_jwt.
        :param private_key_id: the "kid" of the client assertion, for private_key_jwt.
        :param allowed_algorithms: ID token signature algorithms. "none" and HS* are refused.
        :param leeway_seconds: clock skew allowed on exp, iat, nbf and auth_time.
        :param jwks_cache_seconds:
        :param min_jwks_refetch_interval_seconds: an unknown kid refetches the JWKS at most this often.
        :param timeout_seconds: of every HTTP request.
        :param transport: e.g. httpx.MockTransport in tests.
        :param clock: epoch seconds, used for the token times and the caches.
        """

        if not isinstance(issuer, str):
            raise ValueError(f"issuer must be a string, received type: {type(issuer).__name__}")
        if not isinstance(client_id, str) or not client_id:
            raise ValueError("client_id must be a non empty string")
        if token_endpoint_auth_method not in TOKEN_ENDPOINT_AUTH_METHODS:
            raise ValueError(f"token_endpoint_auth_method must be one of {list(TOKEN_ENDPOINT_AUTH_METHODS)}, "
                             f"received: {token_endpoint_auth_method!r}")
        self._check_credentials(token_endpoint_auth_method, client_secret, private_key_pem)

        allowed_algorithms = tuple(allowed_algorithms)
        if not allowed_algorithms or any(not isinstance(algorithm, str) or is_forbidden_algorithm(algorithm)
                                         for algorithm in allowed_algorithms):
            raise ValueError(f"allowed_algorithms must be asymmetric algorithms, e.g. ('RS256',), \"none\" and HS* "
                             f"are refused, received: {allowed_algorithms!r}")

        self.issuer = issuer.strip().rstrip("/")
        if not self._is_allowed_url(self.issuer, self.issuer):
            raise ValueError(f"issuer must be an https URL (http only for localhost), received: {self.issuer!r}")

        self.client_id = client_id
        self._client_secret = client_secret
        self.token_endpoint_auth_method = token_endpoint_auth_method
        self._private_key_pem = private_key_pem
        self.private_key_id = private_key_id
        self.allowed_algorithms = allowed_algorithms
        self.leeway_seconds = leeway_seconds
        self.jwks_cache_seconds = jwks_cache_seconds
        self.min_jwks_refetch_interval_seconds = min_jwks_refetch_interval_seconds
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self._clock = clock
        self._client: httpx.AsyncClient | None = None
        self._discovery: dict[str, Any] | None = None
        self._discovery_lock = asyncio.Lock()
        self._jwks: dict[str, jwt.PyJWK] = {}
        self._jwks_fetched_at: float | None = None
        self._jwks_lock = asyncio.Lock()

    def __repr__(self) -> str:
        return (f"{self.__class__.__name__}(issuer={self.issuer!r}, client_id={self.client_id!r}, "
                f"token_endpoint_auth_method={self.token_endpoint_auth_method!r})")

    @staticmethod
    def _check_credentials(token_endpoint_auth_method: str, client_secret: str | None,
                           private_key_pem: str | None) -> None:
        """
        client_secret for client_secret_*, private_key_pem for private_key_jwt, neither for none.

        :param token_endpoint_auth_method:
        :param client_secret:
        :param private_key_pem:
        :return: None, raises ValueError naming the parameters, never their values.
        """

        needs_secret = token_endpoint_auth_method in CLIENT_SECRET_METHODS
        needs_key = token_endpoint_auth_method == "private_key_jwt"
        if needs_secret != bool(client_secret):
            raise ValueError(f"client_secret is {'required' if needs_secret else 'not used'} with "
                             f"token_endpoint_auth_method {token_endpoint_auth_method}")
        if needs_key != bool(private_key_pem):
            raise ValueError(f"private_key_pem is {'required' if needs_key else 'not used'} with "
                             f"token_endpoint_auth_method {token_endpoint_auth_method}")

    @staticmethod
    def _is_allowed_url(url: Any, issuer: str) -> bool:
        """
        An https URL, or http on localhost when the issuer itself is http on localhost (tests).

        :param url:
        :param issuer:
        :return:
        """

        if not isinstance(url, str):
            return False
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname:
            return True
        issuer_parts = urlsplit(issuer)
        return (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS and issuer_parts.scheme == "http"
                and issuer_parts.hostname in LOCAL_HOSTS)

    # region HTTP

    def _http(self) -> httpx.AsyncClient:
        """
        The HTTP client, created on first use.

        :return:
        """

        if self._client is None:
            self._client = httpx.AsyncClient(transport=self._transport, timeout=self.timeout_seconds,
                                             headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        return self._client

    async def aclose(self) -> None:
        """
        Close the HTTP client.

        :return:
        """

        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None,
                        traceback: TracebackType | None) -> None:
        await self.aclose()

    async def _request(self, method: str, url: str, error: str, **kwargs: Any) -> httpx.Response:
        """
        One HTTP request. Transport failures raise OktaOIDCError(error) without chaining: the httpx exception may
        carry the request.

        :param method:
        :param url:
        :param error: the OktaOIDCError code of a transport failure.
        :param kwargs: passed to httpx.AsyncClient.request.
        :return:
        """

        try:
            return await self._http().request(method, url, **kwargs)
        except httpx.HTTPError as error_inst:
            raise OktaOIDCError(error, f"{type(error_inst).__name__}: {method} {urlsplit(url).netloc} failed") from None

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        """
        The JSON body, None when it is not JSON.

        :param response:
        :return:
        """

        try:
            return response.json()
        except ValueError:
            return None

    @classmethod
    def _oauth_error(cls, response: httpx.Response, default_error: str) -> OktaOIDCError:
        """
        The error of a failed token, revocation or userinfo request: the OAuth error JSON when there is one.

        :param response:
        :param default_error: the error code otherwise.
        :return:
        """

        payload = cls._json(response)
        if isinstance(payload, dict) and isinstance(payload.get("error"), str) and payload["error"]:
            description = payload.get("error_description")
            return OktaOIDCError(payload["error"], description if isinstance(description, str) else None,
                                 response.status_code)
        return OktaOIDCError(default_error, None, response.status_code)

    # endregion

    # region discovery

    async def discover(self) -> dict[str, Any]:
        """
        The OpenID Provider configuration, fetched once from {issuer}/.well-known/openid-configuration.
        Its issuer must equal the configured issuer exactly (OIDC Discovery 4.3) and every endpoint must be https.

        :return: the discovery document.
        """

        if self._discovery is not None:
            return self._discovery

        async with self._discovery_lock:
            if self._discovery is not None:
                return self._discovery

            response = await self._request("GET", self.issuer + DISCOVERY_PATH, "discovery_failed")
            if response.status_code != 200:
                raise OktaOIDCError("discovery_failed", "the discovery document request failed", response.status_code)
            document = self._json(response)
            if not isinstance(document, dict):
                raise OktaOIDCError("discovery_failed", "the discovery document is not a JSON object")

            missing = [key for key in REQUIRED_DISCOVERY_KEYS if not isinstance(document.get(key), str) or not document[key]]
            if missing:
                raise OktaOIDCError("discovery_failed", f"the discovery document misses {', '.join(missing)}")
            if document["issuer"] != self.issuer:
                raise OktaOIDCError("discovery_failed", f"issuer mismatch: the discovery document says "
                                                        f"{document['issuer']!r}, configured {self.issuer!r}")

            for key, value in document.items():
                if (key.endswith("_endpoint") or key == "jwks_uri") and not self._is_allowed_url(value, self.issuer):
                    raise OktaOIDCError("discovery_failed", f"{key} must be an https URL")

            logger.info(f"Okta OIDC discovery loaded for issuer {self.issuer}")
            self._discovery = document
            return document

    # endregion

    # region authorization code flow

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    async def build_authorization_url(self, redirect_uri: str, scopes: list[str], state: str, nonce: str,
                                      code_challenge: str, code_challenge_method: str = PKCE_METHOD,
                                      prompt: str | None = None, login_hint: str | None = None) -> str:
        """
        The URL to send the user's browser to.

        :param redirect_uri: registered in the Okta app.
        :param scopes: e.g. ["openid", "profile", "email", "groups", "offline_access"].
        :param state: generate_state(), checked by the caller on the callback.
        :param nonce: generate_nonce(), passed to validate_id_token.
        :param code_challenge: PKCEPair.challenge.
        :param code_challenge_method: S256 only.
        :param prompt: e.g. "login", "consent", "none".
        :param login_hint: e.g. "user-horey@horey.com".
        :return:
        """

        if code_challenge_method != PKCE_METHOD:
            raise ValueError(f"code_challenge_method must be {PKCE_METHOD}, received: {code_challenge_method!r}")

        document = await self.discover()
        params = {"response_type": "code", "client_id": self.client_id, "redirect_uri": redirect_uri,
                  "scope": " ".join(scopes), "state": state, "nonce": nonce, "code_challenge": code_challenge,
                  "code_challenge_method": code_challenge_method}
        if prompt:
            params["prompt"] = prompt
        if login_hint:
            params["login_hint"] = login_hint

        endpoint = document["authorization_endpoint"]
        separator = "&" if urlsplit(endpoint).query else "?"
        return f"{endpoint}{separator}{urlencode(params, quote_via=quote)}"

    def _client_authentication(self, data: dict[str, str], endpoint: str) -> tuple[dict[str, str], dict[str, Any]]:
        """
        Add the client authentication to a token or revocation request.

        :param data: the form fields.
        :param endpoint: the URL called: the audience of a private_key_jwt assertion.
        :return: (the form fields, extra httpx.request arguments: auth for client_secret_basic).
        """

        data = dict(data)
        method = self.token_endpoint_auth_method
        if method == "client_secret_basic":
            return data, {"auth": (self.client_id, self._client_secret)}

        data["client_id"] = self.client_id
        if method == "client_secret_post":
            data["client_secret"] = str(self._client_secret)
        elif method == "private_key_jwt":
            data["client_assertion_type"] = CLIENT_ASSERTION_TYPE
            data["client_assertion"] = build_client_assertion(self.client_id, endpoint, str(self._private_key_pem),
                                                              key_id=self.private_key_id, clock=self._clock)
        return data, {}

    async def _token_request(self, data: dict[str, str]) -> OIDCTokens:
        """
        POST the token endpoint with the client authentication.

        :param data: the grant form fields.
        :return:
        """

        endpoint = (await self.discover())["token_endpoint"]
        form, extra = self._client_authentication(data, endpoint)
        response = await self._request("POST", endpoint, "token_request_failed", data=form, **extra)
        if response.status_code != 200:
            raise self._oauth_error(response, "token_request_failed")

        payload = self._json(response)
        if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
            raise OktaOIDCError("token_request_failed", "the token response has no access_token", response.status_code)

        expires_in = payload.get("expires_in")
        return OIDCTokens(token_type=str(payload.get("token_type") or "Bearer"),
                          expires_in=int(expires_in) if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) else None,
                          scope=payload.get("scope") if isinstance(payload.get("scope"), str) else None,
                          access_token=payload["access_token"],
                          id_token=payload.get("id_token") if isinstance(payload.get("id_token"), str) else None,
                          refresh_token=payload.get("refresh_token") if isinstance(payload.get("refresh_token"), str) else None)

    async def exchange_code(self, code: str, redirect_uri: str, code_verifier: str) -> OIDCTokens:
        """
        Exchange the authorization code of the callback for tokens. The ID token is NOT validated here: call
        validate_id_token(tokens.id_token, nonce=...).

        :param code:
        :param redirect_uri: the same as in the authorization URL.
        :param code_verifier: PKCEPair.verifier.
        :return: raises OktaOIDCError: the OAuth error (e.g. invalid_grant) or token_request_failed.
        """

        return await self._token_request({"grant_type": "authorization_code", "code": code,
                                          "redirect_uri": redirect_uri, "code_verifier": code_verifier})

    async def refresh(self, refresh_token: str, scopes: list[str] | None = None) -> OIDCTokens:
        """
        Refresh the tokens. Okta returns a new ID token when "openid" is in scope.
        refresh_token of the result is None when Okta did not rotate it: the caller keeps the old refresh token.

        :param refresh_token:
        :param scopes: Default: the scopes of the original grant.
        :return: raises OktaOIDCError, is_invalid_grant when the refresh token is expired or revoked.
        """

        data = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        if scopes:
            data["scope"] = " ".join(scopes)
        return await self._token_request(data)

    async def revoke(self, token: str, token_type_hint: str = "refresh_token") -> None:
        """
        Revoke a refresh or access token. Okta answers 200 for unknown tokens too: any 200 is a success.

        :param token:
        :param token_type_hint: "refresh_token" or "access_token".
        :return: None, raises OktaOIDCError.
        """

        endpoint = (await self.discover()).get("revocation_endpoint")
        if not endpoint:
            raise OktaOIDCError("revocation_not_supported", "the discovery document has no revocation_endpoint")

        form, extra = self._client_authentication({"token": token, "token_type_hint": token_type_hint}, endpoint)
        response = await self._request("POST", endpoint, "revocation_failed", data=form, **extra)
        if response.status_code != 200:
            raise self._oauth_error(response, "revocation_failed")

    async def userinfo(self, access_token: str) -> dict[str, Any]:
        """
        The userinfo claims of an access token.

        :param access_token:
        :return:
        """

        endpoint = (await self.discover()).get("userinfo_endpoint")
        if not endpoint:
            raise OktaOIDCError("userinfo_not_supported", "the discovery document has no userinfo_endpoint")

        response = await self._request("GET", endpoint, "userinfo_failed",
                                       headers={"Authorization": f"Bearer {access_token}"})
        if response.status_code != 200:
            raise self._oauth_error(response, "userinfo_failed")
        payload = self._json(response)
        if not isinstance(payload, dict):
            raise OktaOIDCError("userinfo_failed", "the userinfo response is not a JSON object", response.status_code)
        return payload

    # endregion

    # region ID token

    async def _fetch_jwks(self) -> dict[str, jwt.PyJWK]:
        """
        The signing keys of the JWKS, by kid. Keys that are not signature keys or can't be parsed are skipped.

        :return:
        """

        jwks_uri = (await self.discover())["jwks_uri"]
        response = await self._request("GET", jwks_uri, "jwks_failed")
        if response.status_code != 200:
            raise OktaOIDCError("jwks_failed", "the JWKS request failed", response.status_code)
        payload = self._json(response)
        key_dicts = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(key_dicts, list):
            raise OktaOIDCError("jwks_failed", "the JWKS has no keys list")

        keys: dict[str, jwt.PyJWK] = {}
        for key_dict in key_dicts:
            if not isinstance(key_dict, dict) or not isinstance(key_dict.get("kid"), str):
                continue
            if key_dict.get("use") not in (None, "sig"):
                continue
            try:
                keys[key_dict["kid"]] = jwt.PyJWK(key_dict)
            except (jwt.PyJWTError, ValueError, KeyError, TypeError) as error_inst:
                logger.warning(f"Okta OIDC skipping JWKS key {key_dict['kid']}: {type(error_inst).__name__}")

        if not keys:
            raise OktaOIDCError("jwks_failed", "the JWKS has no usable signing key")
        logger.info(f"Okta OIDC JWKS loaded for issuer {self.issuer}: {len(keys)} keys")
        return keys

    async def _get_jwks(self, refetch_for_kid: str | None = None) -> dict[str, jwt.PyJWK]:
        """
        The cached JWKS, fetched when missing or older than jwks_cache_seconds.
        refetch_for_kid: a kid that is not in the cache. The JWKS is refetched for it, unless it was fetched less
        than min_jwks_refetch_interval_seconds ago.

        :param refetch_for_kid:
        :return:
        """

        def is_fresh(now: float) -> bool:
            return self._jwks_fetched_at is not None and now - self._jwks_fetched_at < self.jwks_cache_seconds

        if refetch_for_kid is None and is_fresh(self._clock()):
            return self._jwks

        async with self._jwks_lock:
            now = self._clock()
            if refetch_for_kid is None:
                if is_fresh(now):
                    return self._jwks
            elif refetch_for_kid in self._jwks or (
                    self._jwks_fetched_at is not None
                    and now - self._jwks_fetched_at < self.min_jwks_refetch_interval_seconds):
                # Refetched by a concurrent validation, or fetched too recently to refetch.
                return self._jwks

            self._jwks = await self._fetch_jwks()
            self._jwks_fetched_at = now
            return self._jwks

    async def _signing_key(self, kid: Any) -> jwt.PyJWK:
        """
        The JWKS key of a token kid. An unknown kid refetches the JWKS once (key rotation), rate limited.

        :param kid:
        :return:
        """

        if not isinstance(kid, str) or not kid:
            raise OktaOIDCError("invalid_id_token", "the token header has no kid")

        keys = await self._get_jwks()
        if kid not in keys:
            keys = await self._get_jwks(refetch_for_kid=kid)
        if kid not in keys:
            raise OktaOIDCError("invalid_id_token", "unknown signing key")
        return keys[kid]

    def _check_times(self, claims: dict[str, Any], max_age_seconds: int | None) -> None:
        """
        exp, iat, nbf and auth_time against the clock, with leeway_seconds.

        :param claims:
        :param max_age_seconds:
        :return: None, raises OktaOIDCError.
        """

        now = self._clock()
        leeway = self.leeway_seconds
        for name in ("exp", "iat", "nbf", "auth_time"):
            if name in claims and (not isinstance(claims[name], (int, float)) or isinstance(claims[name], bool)):
                raise OktaOIDCError("invalid_id_token", f"the {name} claim is not a number")

        if claims["exp"] + leeway <= now:
            raise OktaOIDCError("invalid_id_token", "the token is expired")
        if claims["iat"] - leeway > now:
            raise OktaOIDCError("invalid_id_token", "the token iat is in the future")
        if "nbf" in claims and claims["nbf"] - leeway > now:
            raise OktaOIDCError("invalid_id_token", "the token is not yet valid (nbf)")

        if max_age_seconds is not None:
            if "auth_time" not in claims:
                raise OktaOIDCError("invalid_id_token", "the auth_time claim is missing, max_age requires it")
            if claims["auth_time"] + max_age_seconds + leeway < now:
                raise OktaOIDCError("invalid_id_token", "the authentication is older than max_age")

    async def validate_id_token(self, id_token: str, nonce: str | None = None,
                                max_age_seconds: int | None = None) -> dict[str, Any]:
        """
        Validate an ID token: the signature against the issuer JWKS, alg in allowed_algorithms (never "none" nor HS*),
        iss, aud (and azp when there are several audiences), exp, iat, nbf, nonce and max_age.

        :param id_token:
        :param nonce: the nonce of the authorization URL. The claim must equal it. None: not checked (refresh).
        :param max_age_seconds: auth_time must be at most that old.
        :return: the claims. Raises OktaOIDCError("invalid_id_token") with a short reason, never the token.
        """

        if not isinstance(id_token, str) or not id_token:
            raise OktaOIDCError("invalid_id_token", "the ID token is missing")

        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise OktaOIDCError("invalid_id_token", "the token is malformed") from None

        algorithm = header.get("alg")
        if (not isinstance(algorithm, str) or is_forbidden_algorithm(algorithm)
                or algorithm not in self.allowed_algorithms):
            raise OktaOIDCError("invalid_id_token", f"algorithm {str(algorithm)[:20]!r} is not allowed")

        key = await self._signing_key(header.get("kid"))
        try:
            # exp, iat and nbf are checked against self._clock in _check_times: PyJWT reads the system clock.
            claims = jwt.decode(id_token, key, algorithms=list(self.allowed_algorithms), audience=self.client_id,
                                issuer=self.issuer, leeway=self.leeway_seconds,
                                options={"require": REQUIRED_ID_TOKEN_CLAIMS, "verify_exp": False,
                                         "verify_iat": False, "verify_nbf": False})
        except jwt.PyJWTError as error_inst:
            raise OktaOIDCError("invalid_id_token", f"{type(error_inst).__name__}: {str(error_inst)[:100]}") from None

        self._check_times(claims, max_age_seconds)

        audience = claims["aud"]
        if isinstance(audience, list) and len(audience) > 1 and "azp" not in claims:
            raise OktaOIDCError("invalid_id_token", "the token has several audiences and no azp claim")
        if "azp" in claims and claims["azp"] != self.client_id:
            raise OktaOIDCError("invalid_id_token", "the azp claim is not the client_id")

        if nonce is not None:
            claim = claims.get("nonce")
            if not isinstance(claim, str):
                raise OktaOIDCError("invalid_id_token", "the nonce claim is missing")
            if not hmac.compare_digest(claim.encode("utf-8"), nonce.encode("utf-8")):
                raise OktaOIDCError("invalid_id_token", "the nonce does not match")

        return claims

    # endregion
