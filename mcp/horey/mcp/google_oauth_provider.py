"""
Google OAuth for the horey MCP server.

The server is the OAuth authorization server of its MCP clients (dynamic client registration, PKCE, its own
tokens) and delegates the user login to Google:

    MCP client -> /authorize -> Google login -> /oauth/google/callback -> MCP client redirect_uri?code=...
    MCP client -> /token -> horey access token

Google issues no tokens to the MCP clients: the server exchanges the Google code for an ID token, checks the
user's email against the allow lists and issues its own opaque tokens, stored in memory.
"""

import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from horey.h_logger import get_logger
from horey.mcp.mcp_server_configuration_policy import MCPServerConfigurationPolicy

logger = get_logger()

# The OAuthAuthorizationServerProvider methods are documented by the SDK protocol.
# pylint: disable= missing-function-docstring


class GoogleOAuthIdentityError(ValueError):
    """
    The Google user is not allowed to use the server.
    """


class GoogleOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """
    Main class.

    """

    GOOGLE_AUTHORIZE_URL: str = "https://accounts.google.com/o/oauth2/v2/auth"
    GOOGLE_TOKEN_URL: str = "https://oauth2.googleapis.com/token"
    GOOGLE_ISSUERS: tuple[str, ...] = ("https://accounts.google.com", "accounts.google.com")
    CALLBACK_PATH: str = "/oauth/google/callback"
    SCOPE: str = "mcp"
    # Lifetime of a pending Google login and of an issued authorization code.
    AUTHORIZATION_TTL_SECONDS: int = 600

    def __init__(self, configuration: MCPServerConfigurationPolicy) -> None:
        if not configuration.public_url:
            raise ValueError("public_url must be set when Google OAuth is enabled")
        if not configuration.google_oauth_client_secret:
            raise ValueError("google_oauth_client_secret must be set when Google OAuth is enabled")
        if not configuration.google_oauth_allowed_emails and not configuration.google_oauth_allowed_domains:
            raise ValueError("google_oauth_allowed_emails or google_oauth_allowed_domains must be set: "
                             "otherwise any Google account can call every tool")

        self.configuration: MCPServerConfigurationPolicy = configuration
        self.clients: dict[str, OAuthClientInformationFull] = {}
        # Google state -> (MCP client id, MCP authorization params, expires_at)
        self.pending_authorizations: dict[str, tuple[str, AuthorizationParams, float]] = {}
        self.authorization_codes: dict[str, AuthorizationCode] = {}
        self.access_tokens: dict[str, AccessToken] = {}
        self.refresh_tokens: dict[str, RefreshToken] = {}
        # access token -> its refresh token, to revoke both together.
        self.token_pairs: dict[str, str] = {}

    @property
    def callback_url(self) -> str:
        """
        Google redirect URI, registered in the Google OAuth client.

        :return:
        """

        return f"{self.configuration.public_url}{self.CALLBACK_PATH}"

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if client_info.client_id is None:
            raise ValueError("client_id was not set")
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """
        Redirect the user to the Google login.

        :param client:
        :param params:
        :return:
        """

        self._purge_expired()
        state = secrets.token_urlsafe(32)
        self.pending_authorizations[state] = (str(client.client_id), params,
                                              time.time() + self.AUTHORIZATION_TTL_SECONDS)
        query = {
            "client_id": self.configuration.google_oauth_client_id,
            "redirect_uri": self.callback_url,
            "response_type": "code",
            "scope": "openid email",
            "state": state,
            "prompt": "select_account",
        }
        if len(self.configuration.google_oauth_allowed_domains or []) == 1:
            # Login page hint only, the domain is checked on the ID token.
            query["hd"] = self.configuration.google_oauth_allowed_domains[0]
        return f"{self.GOOGLE_AUTHORIZE_URL}?{urlencode(query)}"

    async def handle_google_callback(self, request: Request) -> Response:
        """
        Google redirects here after the login: exchange the Google code, check the user,
        redirect to the MCP client with a horey authorization code.

        :param request:
        :return:
        """

        self._purge_expired()
        pending = self.pending_authorizations.pop(request.query_params.get("state", ""), None)
        if pending is None:
            return PlainTextResponse("Unknown or expired login, start the authentication again", status_code=400)
        client_id, params, _ = pending

        if "error" in request.query_params:
            logger.warning(f"Google login failed: {request.query_params['error']}")
            return self._redirect_error(params, "access_denied", "Google login failed")

        code = request.query_params.get("code")
        if not code:
            return self._redirect_error(params, "invalid_request", "Google returned no code")

        try:
            claims = await self.exchange_google_code(code)
            email = self.check_identity(claims)
        except GoogleOAuthIdentityError as error_instance:
            logger.warning(f"Google login rejected: {error_instance}")
            return self._redirect_error(params, "access_denied", str(error_instance))
        except httpx.HTTPError as error_instance:
            logger.exception(f"Google code exchange failed: {error_instance}")
            return self._redirect_error(params, "server_error", "Google code exchange failed")

        authorization_code = AuthorizationCode(
            code=secrets.token_urlsafe(32),
            client_id=client_id,
            scopes=params.scopes or [self.SCOPE],
            expires_at=time.time() + self.AUTHORIZATION_TTL_SECONDS,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=email,
        )
        self.authorization_codes[authorization_code.code] = authorization_code
        logger.info(f"Google login: {email}")
        return RedirectResponse(
            construct_redirect_uri(str(params.redirect_uri), code=authorization_code.code, state=params.state),
            status_code=302)

    async def exchange_google_code(self, code: str) -> dict[str, Any]:
        """
        Exchange the Google authorization code for the ID token claims.

        The ID token comes directly from the Google token endpoint over TLS, so its signature
        is not checked (OpenID Connect Core 3.1.3.7). Issuer, audience and expiration are.

        :param code:
        :return:
        """

        async with httpx.AsyncClient(timeout=30) as http_client:
            response = await http_client.post(self.GOOGLE_TOKEN_URL, data={
                "code": code,
                "grant_type": "authorization_code",
                "client_id": self.configuration.google_oauth_client_id,
                "client_secret": self.configuration.google_oauth_client_secret,
                "redirect_uri": self.callback_url,
            })
        response.raise_for_status()
        id_token = response.json().get("id_token")
        if not id_token:
            raise GoogleOAuthIdentityError("Google returned no ID token")
        return jwt.decode(id_token, options={"verify_signature": False})

    def check_identity(self, claims: dict[str, Any]) -> str:
        """
        Check the Google ID token claims against the allow lists.

        :param claims:
        :return: the user's email.
        """

        if claims.get("iss") not in self.GOOGLE_ISSUERS:
            raise GoogleOAuthIdentityError(f"Unexpected ID token issuer: {claims.get('iss')}")
        if claims.get("aud") != self.configuration.google_oauth_client_id:
            raise GoogleOAuthIdentityError("ID token was issued to another client")
        if int(claims.get("exp", 0)) < time.time():
            raise GoogleOAuthIdentityError("ID token expired")

        email = str(claims.get("email") or "").lower()
        if not email or claims.get("email_verified") is not True:
            raise GoogleOAuthIdentityError("Google account email is missing or not verified")

        allowed_emails = [value.lower() for value in self.configuration.google_oauth_allowed_emails or []]
        allowed_domains = [value.lower() for value in self.configuration.google_oauth_allowed_domains or []]
        if email in allowed_emails:
            return email
        # hd is set for Google Workspace accounts only: a gmail.com address can't pass a domain check.
        if claims.get("hd") and str(claims["hd"]).lower() in allowed_domains:
            return email
        raise GoogleOAuthIdentityError(f"{email} is not allowed")

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        code = self.authorization_codes.get(authorization_code)
        if code is None or code.client_id != client.client_id or code.expires_at < time.time():
            return None
        return code

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        if self.authorization_codes.pop(authorization_code.code, None) is None:
            raise TokenError(error="invalid_grant", error_description="Authorization code was already used")
        return self._issue_tokens(str(client.client_id), authorization_code.scopes, authorization_code.resource,
                                  authorization_code.subject)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        token = self.refresh_tokens.get(refresh_token)
        if token is None or token.client_id != client.client_id:
            return None
        if token.expires_at is not None and token.expires_at < time.time():
            self._remove_refresh_token(token.token)
            return None
        return token

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        # Rotate: the old refresh token and its access token stop working.
        self._remove_refresh_token(refresh_token.token)
        return self._issue_tokens(str(client.client_id), scopes or refresh_token.scopes, refresh_token.resource,
                                  refresh_token.subject)

    async def load_access_token(self, token: str) -> AccessToken | None:
        access_token = self.access_tokens.get(token)
        if access_token is None:
            return None
        if access_token.expires_at is not None and access_token.expires_at < time.time():
            self.access_tokens.pop(token, None)
            self.token_pairs.pop(token, None)
            return None
        return access_token

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        if isinstance(token, AccessToken):
            refresh_token = self.token_pairs.get(token.token)
            if refresh_token:
                self._remove_refresh_token(refresh_token)
            self.access_tokens.pop(token.token, None)
            self.token_pairs.pop(token.token, None)
        else:
            self._remove_refresh_token(token.token)

    def _issue_tokens(self, client_id: str, scopes: list[str], resource: str | None,
                      subject: str | None) -> OAuthToken:
        """
        New access and refresh token pair.

        :param client_id:
        :param scopes:
        :param resource:
        :param subject:
        :return:
        """

        now = int(time.time())
        access_token = AccessToken(token=secrets.token_urlsafe(32), client_id=client_id, scopes=scopes,
                                   expires_at=now + self.configuration.access_token_ttl_seconds,
                                   resource=resource, subject=subject)
        refresh_token = RefreshToken(token=secrets.token_urlsafe(32), client_id=client_id, scopes=scopes,
                                     expires_at=now + self.configuration.refresh_token_ttl_seconds,
                                     resource=resource, subject=subject)
        self.access_tokens[access_token.token] = access_token
        self.refresh_tokens[refresh_token.token] = refresh_token
        self.token_pairs[access_token.token] = refresh_token.token
        return OAuthToken(access_token=access_token.token, expires_in=self.configuration.access_token_ttl_seconds,
                          scope=" ".join(scopes), refresh_token=refresh_token.token)

    def _remove_refresh_token(self, refresh_token: str) -> None:
        """
        Remove the refresh token and the access tokens issued with it.

        :param refresh_token:
        :return:
        """

        self.refresh_tokens.pop(refresh_token, None)
        for access_token in [key for key, value in self.token_pairs.items() if value == refresh_token]:
            self.token_pairs.pop(access_token, None)
            self.access_tokens.pop(access_token, None)

    def _purge_expired(self) -> None:
        """
        Drop abandoned logins and unused authorization codes.

        :return:
        """

        now = time.time()
        for state in [key for key, value in self.pending_authorizations.items() if value[2] < now]:
            del self.pending_authorizations[state]
        for code in [key for key, value in self.authorization_codes.items() if value.expires_at < now]:
            del self.authorization_codes[code]

    @staticmethod
    def _redirect_error(params: AuthorizationParams, error: str, description: str) -> Response:
        """
        OAuth error redirect to the MCP client.

        :param params:
        :param error:
        :param description:
        :return:
        """

        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), error=error,
                                                       error_description=description, state=params.state),
                                status_code=302)
