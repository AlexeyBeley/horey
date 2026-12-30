"""
Google OAuth for the horey MCP server.

The server is the OAuth authorization server of its MCP clients (dynamic client registration, PKCE, its own
tokens) and delegates the user login to Google:

    MCP client -> /authorize -> Google login -> /oauth/google/callback -> MCP client redirect_uri?code=...
    MCP client -> /token -> horey access token

Google issues no tokens to the MCP clients: the server exchanges the Google code for an ID token, checks the
user's email against the allow lists and issues its own opaque tokens, stored in memory.
The authorization server part is UpstreamOAuthProvider.
"""

import time
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull

from horey.h_logger import get_logger
from horey.mcp.mcp_server_configuration_policy import MCPServerConfigurationPolicy
from horey.mcp.upstream_oauth_provider import UpstreamOAuthProvider

logger = get_logger()


class GoogleOAuthIdentityError(ValueError):
    """
    The Google user is not allowed to use the server.
    """


class GoogleOAuthProvider(UpstreamOAuthProvider):
    """
    Main class.

    """

    GOOGLE_AUTHORIZE_URL: str = "https://accounts.google.com/o/oauth2/v2/auth"
    GOOGLE_TOKEN_URL: str = "https://oauth2.googleapis.com/token"
    GOOGLE_ISSUERS: tuple[str, ...] = ("https://accounts.google.com", "accounts.google.com")
    CALLBACK_PATH: str = "/oauth/google/callback"

    def __init__(self, configuration: MCPServerConfigurationPolicy) -> None:
        if not configuration.public_url:
            raise ValueError("public_url must be set when Google OAuth is enabled")
        if not configuration.google_oauth_client_secret:
            raise ValueError("google_oauth_client_secret must be set when Google OAuth is enabled")
        if not configuration.google_oauth_allowed_emails and not configuration.google_oauth_allowed_domains:
            raise ValueError("google_oauth_allowed_emails or google_oauth_allowed_domains must be set: "
                             "otherwise any Google account can call every tool")
        super().__init__(configuration)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """
        Redirect the user to the Google login.

        :param client:
        :param params:
        :return:
        """

        state = self.add_pending_authorization(client, params)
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

    async def handle_callback(self, request: Request) -> Response:
        """
        CALLBACK_PATH route: handle_google_callback.

        :param request:
        :return:
        """

        return await self.handle_google_callback(request)

    async def handle_google_callback(self, request: Request) -> Response:
        """
        Google redirects here after the login: exchange the Google code, check the user,
        redirect to the MCP client with a horey authorization code.

        :param request:
        :return:
        """

        pending = self.pop_pending_authorization(request)
        if pending is None:
            return PlainTextResponse("Unknown or expired login, start the authentication again", status_code=400)
        params = pending.params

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

        authorization_code = self.issue_authorization_code(pending, email)
        logger.info(f"Google login: {email}")
        return self.redirect_with_code(params, authorization_code)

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
