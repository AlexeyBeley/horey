"""
Testing OktaOIDC offline: httpx.MockTransport with the FakeOIDC of conftest.py, ID tokens signed in the test.

"""

import asyncio
import base64
import hashlib
import logging
import json
import pickle
import urllib.parse
from typing import Any

import httpx
import jwt
import pytest

from horey.okta_api.okta_oidc import (OIDCTokens, OktaOIDC, OktaOIDCError, PKCEPair, build_client_assertion,
                                      generate_nonce, generate_pkce_pair, generate_state)
from conftest import CLIENT_ID, CLIENT_SECRET, ORG_URL, USER_ID, FakeOIDC, private_pem, public_jwk

# pylint: disable= missing-function-docstring

pytestmark = pytest.mark.unit

NOW = 1767225600.0
NONCE = "nonce-horey"
REDIRECT_URI = "https://horey.com/callback"
TOKEN_PATH = "/oauth2/v1/token"
KEYS_PATH = "/oauth2/v1/keys"
DISCOVERY_PATH = "/.well-known/openid-configuration"


class Clock:
    """
    An injectable clock.

    """

    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture(name="fake")
def fixture_fake(rsa_keys) -> FakeOIDC:
    return FakeOIDC([public_jwk(rsa_keys[0], "kid-horey-1")])


def client(fake: FakeOIDC, clock: Clock | None = None, **kwargs: Any) -> OktaOIDC:
    kwargs.setdefault("client_secret", CLIENT_SECRET)
    return OktaOIDC(ORG_URL, CLIENT_ID, transport=fake.transport, clock=clock or Clock(), **kwargs)


def claims(**overrides: Any) -> dict[str, Any]:
    ret = {"iss": ORG_URL, "aud": CLIENT_ID, "sub": USER_ID, "iat": int(NOW) - 10, "exp": int(NOW) + 3600,
           "auth_time": int(NOW) - 20, "nonce": NONCE, "email": "user-horey@horey.com", "ver": 1,
           "jti": "ID.horey"}
    ret.update(overrides)
    return {key: value for key, value in ret.items() if value is not None}


def sign(key, kid: str = "kid-horey-1", **overrides: Any) -> str:
    return jwt.encode(claims(**overrides), private_pem(key), algorithm="RS256", headers={"kid": kid})


def unsigned_token(kid: str = "kid-horey-1") -> str:
    def encode(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    return f"{encode({'alg': 'none', 'kid': kid, 'typ': 'JWT'})}.{encode(claims())}."


def run(coroutine):
    return asyncio.run(coroutine)


async def validate(oidc: OktaOIDC, token: str, **kwargs: Any) -> dict[str, Any]:
    async with oidc:
        return await oidc.validate_id_token(token, **kwargs)


def validation_error(oidc: OktaOIDC, token: str, **kwargs: Any) -> OktaOIDCError:
    with pytest.raises(OktaOIDCError) as error_info:
        run(validate(oidc, token, **kwargs))
    assert error_info.value.error == "invalid_id_token"
    assert not token or token not in str(error_info.value)
    return error_info.value


# region constructor


@pytest.mark.parametrize("kwargs, error", [
    ({"client_secret": None}, "client_secret is required"),
    ({"token_endpoint_auth_method": "client_secret_post", "client_secret": None}, "client_secret is required"),
    ({"token_endpoint_auth_method": "private_key_jwt", "client_secret": None}, "private_key_pem is required"),
    ({"token_endpoint_auth_method": "none"}, "client_secret is not used"),
    ({"token_endpoint_auth_method": "none", "client_secret": None, "private_key_pem": "pem-horey"},
     "private_key_pem is not used"),
    ({"token_endpoint_auth_method": "tls_client_auth"}, "token_endpoint_auth_method must be one of"),
    ({"allowed_algorithms": ("RS256", "HS256")}, "allowed_algorithms"),
    ({"allowed_algorithms": ("none",)}, "allowed_algorithms"),
    ({"allowed_algorithms": ()}, "allowed_algorithms"),
])
def test_constructor_validation(fake, kwargs, error):
    with pytest.raises(ValueError, match=error) as error_info:
        client(fake, **kwargs)
    assert CLIENT_SECRET not in str(error_info.value)


def test_constructor_issuer(fake):
    assert OktaOIDC(f"{ORG_URL}/oauth2/default/", CLIENT_ID, CLIENT_SECRET).issuer == f"{ORG_URL}/oauth2/default"
    assert OktaOIDC("http://localhost:8080", CLIENT_ID, CLIENT_SECRET).issuer == "http://localhost:8080"
    with pytest.raises(ValueError, match="issuer must be an https URL"):
        OktaOIDC("http://org-horey.okta.com", CLIENT_ID, CLIENT_SECRET)
    oidc = client(fake)
    assert repr(oidc) == ("OktaOIDC(issuer='https://org-horey.okta.com', client_id='0oaHOREY000000000009', "
                          "token_endpoint_auth_method='client_secret_basic')")
    assert CLIENT_SECRET not in repr(oidc)


# endregion

# region discovery


def test_discover_cached(fake):
    async def main():
        async with client(fake) as oidc:
            first = await oidc.discover()
            second = await oidc.discover()
            return first, second

    first, second = run(main())
    assert first is second
    assert first["token_endpoint"] == f"{ORG_URL}/oauth2/v1/token"
    assert len(fake.requests_to(DISCOVERY_PATH)) == 1


def test_discover_custom_authorization_server(rsa_keys):
    fake = FakeOIDC([public_jwk(rsa_keys[0], "kid-horey-1")], issuer=f"{ORG_URL}/oauth2/default")

    async def main():
        async with OktaOIDC(f"{ORG_URL}/oauth2/default", CLIENT_ID, CLIENT_SECRET, transport=fake.transport) as oidc:
            return await oidc.discover()

    assert run(main())["issuer"] == f"{ORG_URL}/oauth2/default"
    assert fake.requests[0].url == f"{ORG_URL}/oauth2/default/.well-known/openid-configuration"


@pytest.mark.parametrize("change, error", [
    ({"issuer": f"{ORG_URL}/oauth2/default"}, "issuer mismatch"),
    ({"issuer": f"{ORG_URL}/"}, "issuer mismatch"),
    ({"token_endpoint": "http://org-horey.okta.com/oauth2/v1/token"}, "token_endpoint must be an https URL"),
    ({"jwks_uri": "http://org-horey.okta.com/oauth2/v1/keys"}, "jwks_uri must be an https URL"),
    ({"revocation_endpoint": "ftp://org-horey.okta.com/revoke"}, "revocation_endpoint must be an https URL"),
    ({"jwks_uri": None}, "misses jwks_uri"),
])
def test_discover_rejected(fake, change, error):
    fake.discovery.update(change)
    fake.discovery = {key: value for key, value in fake.discovery.items() if value is not None}
    with pytest.raises(OktaOIDCError, match=error) as error_info:
        run(client(fake).discover())
    assert error_info.value.error == "discovery_failed"


def test_discover_http_error(fake):
    fake.discovery = "not json"
    with pytest.raises(OktaOIDCError, match="discovery_failed"):
        run(client(fake).discover())


# endregion

# region PKCE and authorization URL


def test_generate_pkce_pair():
    pair = generate_pkce_pair()
    assert 43 <= len(pair.verifier) <= 128
    assert len(pair.verifier) == 86
    expected = base64.urlsafe_b64encode(hashlib.sha256(pair.verifier.encode()).digest()).rstrip(b"=").decode()
    assert pair.challenge == expected
    assert "=" not in pair.challenge
    assert pair.method == "S256"
    assert pair.verifier not in repr(pair)
    assert generate_pkce_pair().verifier != pair.verifier
    assert generate_state() != generate_state()
    assert len(generate_nonce()) >= 43


def test_build_authorization_url(fake):
    async def main():
        async with client(fake) as oidc:
            return await oidc.build_authorization_url(REDIRECT_URI, ["openid", "profile", "email", "groups"],
                                                      "state-horey", NONCE, "challenge-horey", prompt="login",
                                                      login_hint="user-horey@horey.com")

    url = run(main())
    parts = urllib.parse.urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{ORG_URL}/oauth2/v1/authorize"
    assert dict(urllib.parse.parse_qsl(parts.query)) == {
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
        "scope": "openid profile email groups", "state": "state-horey", "nonce": NONCE,
        "code_challenge": "challenge-horey", "code_challenge_method": "S256", "prompt": "login",
        "login_hint": "user-horey@horey.com"}
    assert "redirect_uri=https%3A%2F%2Fhorey.com%2Fcallback" in parts.query
    assert "scope=openid%20profile%20email%20groups" in parts.query
    assert "login_hint=user-horey%40horey.com" in parts.query


def test_build_authorization_url_requires_s256(fake):
    with pytest.raises(ValueError, match="S256"):
        run(client(fake).build_authorization_url(REDIRECT_URI, ["openid"], "s", "n", "c", code_challenge_method="plain"))


# endregion

# region token requests


def exchange(oidc: OktaOIDC) -> OIDCTokens:
    async def main():
        async with oidc:
            return await oidc.exchange_code("code-horey", REDIRECT_URI, "verifier-horey")
    return run(main())


def test_exchange_code_client_secret_basic(fake):
    tokens = exchange(client(fake))
    assert (tokens.access_token, tokens.id_token, tokens.refresh_token) == (
        "access-token-horey", "id-token-horey", "refresh-token-horey")
    assert (tokens.token_type, tokens.expires_in, tokens.scope) == ("Bearer", 3600, "openid profile email offline_access")
    request = fake.requests_to(TOKEN_PATH)[0]
    assert request.method == "POST"
    assert request.headers["Authorization"] == "Basic " + base64.b64encode(
        f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert fake.form(request) == {"grant_type": "authorization_code", "code": "code-horey",
                                  "redirect_uri": REDIRECT_URI, "code_verifier": "verifier-horey"}


def test_exchange_code_client_secret_post(fake):
    exchange(client(fake, token_endpoint_auth_method="client_secret_post"))
    request = fake.requests_to(TOKEN_PATH)[0]
    assert "Authorization" not in request.headers
    form = fake.form(request)
    assert (form["client_id"], form["client_secret"], form["code"]) == (CLIENT_ID, CLIENT_SECRET, "code-horey")


def test_exchange_code_private_key_jwt(fake, rsa_keys):
    clock = Clock()
    exchange(client(fake, clock, client_secret=None, token_endpoint_auth_method="private_key_jwt",
                    private_key_pem=private_pem(rsa_keys[1]), private_key_id="kid-horey-client"))
    form = fake.form(fake.requests_to(TOKEN_PATH)[0])
    assert form["client_id"] == CLIENT_ID
    assert form["client_assertion_type"] == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
    assert jwt.get_unverified_header(form["client_assertion"])["kid"] == "kid-horey-client"
    assertion = jwt.decode(form["client_assertion"], rsa_keys[1].public_key(), algorithms=["RS256"],
                           audience=f"{ORG_URL}/oauth2/v1/token", options={"verify_exp": False, "verify_iat": False})
    assert assertion["iss"] == assertion["sub"] == CLIENT_ID
    assert assertion["iat"] == int(NOW)
    assert assertion["exp"] - assertion["iat"] <= 3600
    assert assertion["jti"]
    assert "client_secret" not in form


def test_exchange_code_none(fake):
    exchange(client(fake, client_secret=None, token_endpoint_auth_method="none"))
    request = fake.requests_to(TOKEN_PATH)[0]
    assert "Authorization" not in request.headers
    form = fake.form(request)
    assert form["client_id"] == CLIENT_ID
    assert "client_secret" not in form and "client_assertion" not in form


def test_exchange_code_oauth_error(fake):
    fake.token_responses = [(400, {"error": "invalid_grant",
                                   "error_description": "The authorization code is invalid or has expired."})]
    with pytest.raises(OktaOIDCError) as error_info:
        exchange(client(fake, token_endpoint_auth_method="client_secret_post"))
    error = error_info.value
    assert (error.error, error.description, error.status_code) == (
        "invalid_grant", "The authorization code is invalid or has expired.", 400)
    assert error.is_invalid_grant
    assert str(error) == "Okta OIDC invalid_grant: The authorization code is invalid or has expired. (HTTP 400)"
    for secret in (CLIENT_SECRET, "code-horey", "verifier-horey"):
        assert secret not in str(error)
    assert str(pickle.loads(pickle.dumps(error))) == str(error)


@pytest.mark.parametrize("response", [(502, "<html>bad gateway</html>"), (200, {"token_type": "Bearer"})])
def test_exchange_code_other_failures(fake, response):
    fake.token_responses = [response]
    with pytest.raises(OktaOIDCError) as error_info:
        exchange(client(fake))
    assert error_info.value.error == "token_request_failed"
    assert not error_info.value.is_invalid_grant


def test_refresh_with_scope_and_without_rotation(fake):
    fake.token_responses = [(200, {"token_type": "Bearer", "expires_in": 3600, "scope": "openid offline_access",
                                   "access_token": "access-token-horey-2", "id_token": "id-token-horey-2"})]

    async def main():
        async with client(fake) as oidc:
            return await oidc.refresh("refresh-token-horey", scopes=["openid", "offline_access"])

    tokens = run(main())
    assert (tokens.access_token, tokens.id_token, tokens.refresh_token) == (
        "access-token-horey-2", "id-token-horey-2", None)
    assert fake.form(fake.requests_to(TOKEN_PATH)[0]) == {
        "grant_type": "refresh_token", "refresh_token": "refresh-token-horey", "scope": "openid offline_access"}


def test_refresh_without_scope(fake):
    async def main():
        async with client(fake) as oidc:
            return await oidc.refresh("refresh-token-horey")

    assert run(main()).refresh_token == "refresh-token-horey"
    assert "scope" not in fake.form(fake.requests_to(TOKEN_PATH)[0])


def test_tokens_repr_has_no_values():
    tokens = OIDCTokens(token_type="Bearer", expires_in=3600, scope="openid", access_token="access-token-horey",
                        id_token="id-token-horey", refresh_token="refresh-token-horey")
    text = repr(tokens)
    assert text == "OIDCTokens(token_type='Bearer', expires_in=3600, scope='openid')"
    pair = PKCEPair(verifier="verifier-horey", challenge="challenge-horey")
    assert "verifier-horey" not in repr(pair)


# endregion

# region ID token validation


def test_validate_id_token(fake, rsa_keys):
    token = sign(rsa_keys[0])
    result = run(validate(client(fake), token, nonce=NONCE, max_age_seconds=300))
    assert (result["sub"], result["email"]) == (USER_ID, "user-horey@horey.com")


def test_validate_id_token_within_leeway(fake, rsa_keys):
    token = sign(rsa_keys[0], exp=int(NOW) - 30, iat=int(NOW) + 30)
    assert run(validate(client(fake), token))["sub"] == USER_ID


@pytest.mark.parametrize("overrides, kwargs, reason", [
    ({"iss": "https://horey.com"}, {}, "InvalidIssuerError"),
    ({"aud": "0oaHOREY000000000007"}, {}, "InvalidAudienceError"),
    ({"exp": int(NOW) - 61}, {}, "expired"),
    ({"iat": int(NOW) + 61}, {}, "iat is in the future"),
    ({"nbf": int(NOW) + 120}, {}, "not yet valid"),
    ({"sub": None}, {}, "MissingRequiredClaimError"),
    ({"exp": None}, {}, "MissingRequiredClaimError"),
    ({"iat": "yesterday"}, {}, "iat claim is not a number"),
    ({"nonce": "nonce-horey-other"}, {"nonce": NONCE}, "nonce does not match"),
    ({"nonce": None}, {"nonce": NONCE}, "nonce claim is missing"),
    ({"aud": [CLIENT_ID, "0oaHOREY000000000007"]}, {}, "several audiences and no azp"),
    ({"aud": [CLIENT_ID, "0oaHOREY000000000007"], "azp": "0oaHOREY000000000007"}, {}, "azp claim is not the client_id"),
    ({"auth_time": int(NOW) - 1000}, {"max_age_seconds": 300}, "older than max_age"),
    ({"auth_time": None}, {"max_age_seconds": 300}, "auth_time claim is missing"),
])
def test_validate_id_token_rejected(fake, rsa_keys, overrides, kwargs, reason):
    error = validation_error(client(fake), sign(rsa_keys[0], **overrides), **kwargs)
    assert reason in str(error)


def test_validate_id_token_multiple_audiences_with_azp(fake, rsa_keys):
    token = sign(rsa_keys[0], aud=[CLIENT_ID, "0oaHOREY000000000007"], azp=CLIENT_ID)
    assert run(validate(client(fake), token))["azp"] == CLIENT_ID


def test_validate_id_token_alg_none(fake):
    error = validation_error(client(fake), unsigned_token())
    assert "algorithm 'none' is not allowed" in str(error)
    assert not fake.requests


def test_validate_id_token_hs256_signed_with_the_client_secret(fake):
    secret = CLIENT_SECRET * 2
    oidc = client(fake, client_secret=secret)
    token = jwt.encode(claims(), secret, algorithm="HS256", headers={"kid": "kid-horey-1"})
    error = validation_error(oidc, token)
    assert "algorithm 'HS256' is not allowed" in str(error)
    assert secret not in str(error)


def test_validate_id_token_algorithm_not_allowed(fake, rsa_keys):
    oidc = client(fake, allowed_algorithms=("RS256",))
    token = jwt.encode(claims(), private_pem(rsa_keys[0]), algorithm="RS512", headers={"kid": "kid-horey-1"})
    assert "algorithm 'RS512' is not allowed" in str(validation_error(oidc, token))


def test_validate_id_token_signed_by_another_key(fake, rsa_keys):
    error = validation_error(client(fake), sign(rsa_keys[1], kid="kid-horey-1"))
    assert "InvalidSignatureError" in str(error)


def test_validate_id_token_unknown_kid_even_after_refetch(fake, rsa_keys):
    clock = Clock()
    oidc = client(fake, clock)

    async def main():
        async with oidc:
            await oidc.validate_id_token(sign(rsa_keys[0]))
            clock.now += 120
            with pytest.raises(OktaOIDCError, match="unknown signing key"):
                await oidc.validate_id_token(sign(rsa_keys[1], kid="kid-horey-unknown"))

    run(main())
    assert len(fake.requests_to(KEYS_PATH)) == 2


def test_validate_id_token_key_rotation(fake, rsa_keys):
    clock = Clock()
    oidc = client(fake, clock)

    async def main():
        async with oidc:
            await oidc.validate_id_token(sign(rsa_keys[0]))
            # Okta rotates its keys: kid-horey-2 is published.
            fake.keys = [public_jwk(rsa_keys[0], "kid-horey-1"), public_jwk(rsa_keys[1], "kid-horey-2")]
            clock.now += 120
            first = await oidc.validate_id_token(sign(rsa_keys[1], kid="kid-horey-2"))
            assert len(fake.requests_to(KEYS_PATH)) == 2

            # A second unknown kid within min_jwks_refetch_interval_seconds: no refetch.
            clock.now += 10
            fake.keys.append(public_jwk(rsa_keys[2], "kid-horey-3"))
            with pytest.raises(OktaOIDCError, match="unknown signing key"):
                await oidc.validate_id_token(sign(rsa_keys[2], kid="kid-horey-3"))
            assert len(fake.requests_to(KEYS_PATH)) == 2

            # After the interval: refetched.
            clock.now += 60
            second = await oidc.validate_id_token(sign(rsa_keys[2], kid="kid-horey-3"))
            assert len(fake.requests_to(KEYS_PATH)) == 3
            return first, second

    first, second = run(main())
    assert first["sub"] == second["sub"] == USER_ID


def test_validate_id_token_jwks_cache_expires(fake, rsa_keys):
    clock = Clock()
    oidc = client(fake, clock, jwks_cache_seconds=600)

    async def main():
        async with oidc:
            await oidc.validate_id_token(sign(rsa_keys[0]))
            clock.now += 300
            await oidc.validate_id_token(sign(rsa_keys[0], iat=int(clock.now), exp=int(clock.now) + 3600))
            assert len(fake.requests_to(KEYS_PATH)) == 1
            clock.now += 301
            await oidc.validate_id_token(sign(rsa_keys[0], iat=int(clock.now), exp=int(clock.now) + 3600))
            assert len(fake.requests_to(KEYS_PATH)) == 2

    run(main())


def test_validate_id_token_skips_unusable_jwks_keys(rsa_keys):
    fake = FakeOIDC([{"kty": "RSA", "kid": "kid-horey-broken", "n": "x", "e": "AQAB"},
                     {**public_jwk(rsa_keys[1], "kid-horey-enc"), "use": "enc"},
                     public_jwk(rsa_keys[0], "kid-horey-1")])
    assert run(validate(client(fake), sign(rsa_keys[0])))["sub"] == USER_ID
    assert "unknown signing key" in str(validation_error(client(fake), sign(rsa_keys[1], kid="kid-horey-enc")))


def test_validate_id_token_no_usable_jwks_key(rsa_keys):
    fake = FakeOIDC([{"kty": "RSA", "kid": "kid-horey-broken", "n": "x", "e": "AQAB"}])
    with pytest.raises(OktaOIDCError) as error_info:
        run(validate(client(fake), sign(rsa_keys[0])))
    assert error_info.value.error == "jwks_failed"


def test_validate_id_token_malformed(fake):
    assert "malformed" in str(validation_error(client(fake), "not-a-jwt-horey"))
    assert "missing" in str(validation_error(client(fake), ""))


def test_concurrent_validation_fetches_once(fake, rsa_keys):
    token = sign(rsa_keys[0])

    async def main():
        async with client(fake) as oidc:
            return await asyncio.gather(*(oidc.validate_id_token(token, nonce=NONCE) for _ in range(10)))

    results = run(main())
    assert len(results) == 10 and all(result["sub"] == USER_ID for result in results)
    assert len(fake.requests_to(DISCOVERY_PATH)) == 1
    assert len(fake.requests_to(KEYS_PATH)) == 1


# endregion

# region revoke and userinfo


def test_revoke(fake):
    async def main():
        async with client(fake) as oidc:
            await oidc.revoke("refresh-token-horey")
            await oidc.revoke("access-token-horey", token_type_hint="access_token")

    run(main())
    first, second = fake.requests_to("/oauth2/v1/revoke")
    assert fake.form(first) == {"token": "refresh-token-horey", "token_type_hint": "refresh_token"}
    assert first.headers["Authorization"].startswith("Basic ")
    assert fake.form(second) == {"token": "access-token-horey", "token_type_hint": "access_token"}


def test_revoke_private_key_jwt_audience(fake, rsa_keys):
    async def main():
        async with client(fake, client_secret=None, token_endpoint_auth_method="private_key_jwt",
                          private_key_pem=private_pem(rsa_keys[1])) as oidc:
            await oidc.revoke("refresh-token-horey")

    run(main())
    form = fake.form(fake.requests_to("/oauth2/v1/revoke")[0])
    jwt.decode(form["client_assertion"], rsa_keys[1].public_key(), algorithms=["RS256"],
               audience=f"{ORG_URL}/oauth2/v1/revoke", options={"verify_exp": False, "verify_iat": False})


def test_revoke_not_supported(fake):
    del fake.discovery["revocation_endpoint"]
    with pytest.raises(OktaOIDCError) as error_info:
        run(client(fake).revoke("refresh-token-horey"))
    assert error_info.value.error == "revocation_not_supported"


def test_revoke_error(fake):
    fake.revoke_response = (401, {"error": "invalid_client", "error_description": "Client authentication failed."})
    with pytest.raises(OktaOIDCError) as error_info:
        run(client(fake, token_endpoint_auth_method="client_secret_post").revoke("refresh-token-horey"))
    assert (error_info.value.error, error_info.value.status_code) == ("invalid_client", 401)
    assert "refresh-token-horey" not in str(error_info.value) and CLIENT_SECRET not in str(error_info.value)


def test_userinfo(fake):
    async def main():
        async with client(fake) as oidc:
            return await oidc.userinfo("access-token-horey")

    assert run(main()) == {"sub": USER_ID, "email": "user-horey@horey.com"}
    assert fake.requests_to("/oauth2/v1/userinfo")[0].headers["Authorization"] == "Bearer access-token-horey"


def test_transport_error_does_not_chain():
    async def failing(request):
        raise httpx.ConnectError(f"connection refused {request.url}")

    oidc = OktaOIDC(ORG_URL, CLIENT_ID, CLIENT_SECRET,
                    transport=httpx.MockTransport(failing))
    with pytest.raises(OktaOIDCError) as error_info:
        run(oidc.discover())
    assert error_info.value.error == "discovery_failed"
    assert error_info.value.__cause__ is None and error_info.value.__suppress_context__


# endregion


def test_build_client_assertion(rsa_keys):
    assertion = build_client_assertion(CLIENT_ID, f"{ORG_URL}/oauth2/v1/token", private_pem(rsa_keys[0]),
                                       lifetime_seconds=3600, clock=lambda: NOW)
    header = jwt.get_unverified_header(assertion)
    assert "kid" not in header and header["alg"] == "RS256"
    decoded = jwt.decode(assertion, rsa_keys[0].public_key(), algorithms=["RS256"],
                         audience=f"{ORG_URL}/oauth2/v1/token", options={"verify_exp": False, "verify_iat": False})
    assert decoded["exp"] - decoded["iat"] == 3600
    with pytest.raises(ValueError, match="lifetime_seconds"):
        build_client_assertion(CLIENT_ID, ORG_URL, private_pem(rsa_keys[0]), lifetime_seconds=3601)
    with pytest.raises(ValueError, match="not a valid PEM RSA private key") as error_info:
        build_client_assertion(CLIENT_ID, ORG_URL, "private-key-horey")
    assert "private-key-horey" not in str(error_info.value)


def test_logs_have_no_secrets(fake, rsa_keys, caplog):
    caplog.set_level(logging.DEBUG)
    id_token = sign(rsa_keys[0])
    fake.token_responses = [(200, {"token_type": "Bearer", "expires_in": 3600, "access_token": "access-token-horey",
                                   "id_token": id_token, "refresh_token": "refresh-token-horey"})]
    fake.keys.append({"kty": "RSA", "kid": "kid-horey-broken", "n": "x", "e": "AQAB"})

    async def main():
        async with client(fake, client_secret=None, token_endpoint_auth_method="private_key_jwt",
                          private_key_pem=private_pem(rsa_keys[1])) as oidc:
            tokens = await oidc.exchange_code("code-horey", REDIRECT_URI, "verifier-horey")
            await oidc.validate_id_token(tokens.id_token, nonce=NONCE)
            await oidc.refresh("refresh-token-horey")
            await oidc.revoke("refresh-token-horey")

    run(main())
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "JWKS loaded" in log_text and "skipping JWKS key kid-horey-broken" in log_text
    assertions = [fake.form(request)["client_assertion"] for request in fake.requests
                  if request.method == "POST"]
    for secret in [id_token, "access-token-horey", "refresh-token-horey", "code-horey", "verifier-horey",
                   private_pem(rsa_keys[1]).splitlines()[5], *assertions]:
        assert secret not in log_text, secret
