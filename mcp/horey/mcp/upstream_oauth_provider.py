"""
Base of the OAuth providers of the horey MCP server: the server is the OAuth authorization server of its MCP
clients (dynamic client registration, PKCE, its own opaque tokens kept in memory) and an upstream identity provider
(Google, Okta) logs the user in:

    MCP client -> /authorize -> upstream login -> <CALLBACK_PATH> -> MCP client redirect_uri?code=<horey code>
    MCP client -> /token -> horey access + refresh token -> /mcp with Bearer

The upstream provider issues no tokens to the MCP clients. A subclass builds the upstream login URL (authorize),
handles the upstream redirect (handle_callback) and may keep upstream state per horey refresh token through the hooks:

    issue_refresh_token_for_code  whether the tokens of a horey authorization code include a refresh token
    on_issue_tokens               new horey tokens were issued from a code or an older refresh token
    on_refresh                    called before a refresh token is rotated: may re-check the user upstream
    on_revoke                     upstream revocation, best effort
    on_drop_refresh_token         a horey refresh token was removed (expiry, rotation, revocation, failed refresh)
    on_drop_authorization_code    a horey authorization code expired unused

Claims (AccessToken.claims) flow from the authorization code to the tokens through code_claims, a server-side map
keyed by the code, and are kept with the refresh token (refresh_token_claims), so refreshed access tokens carry the
latest claims.
"""

import abc
import dataclasses
import secrets
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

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


@dataclasses.dataclass
class PendingAuthorization:
    """
    An upstream login in progress, keyed by its upstream state.

    nonce and code_verifier: of the upstream OIDC request, when the provider uses them.
    """

    client_id: str
    params: AuthorizationParams
    expires_at: float
    nonce: str | None = None
    code_verifier: str | None = dataclasses.field(default=None, repr=False)


class UpstreamOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """
    Abstract base: the MCP server is the authorization server, an upstream identity provider logs the user in.

    """

    CALLBACK_PATH: str = ""
    SCOPE: str = "mcp"
    # Lifetime of a pending upstream login and of an issued authorization code.
    AUTHORIZATION_TTL_SECONDS: int = 600

    def __init__(self, configuration: MCPServerConfigurationPolicy) -> None:
        self.configuration: MCPServerConfigurationPolicy = configuration
        self.clients: dict[str, OAuthClientInformationFull] = {}
        # upstream state -> the MCP authorization waiting for the upstream login.
        self.pending_authorizations: dict[str, PendingAuthorization] = {}
        self.authorization_codes: dict[str, AuthorizationCode] = {}
        self.access_tokens: dict[str, AccessToken] = {}
        self.refresh_tokens: dict[str, RefreshToken] = {}
        # access token -> its refresh token, to revoke both together.
        self.token_pairs: dict[str, str] = {}
        # horey authorization code -> the claims of the tokens it is exchanged for.
        self.code_claims: dict[str, dict[str, Any]] = {}
        # horey refresh token -> the claims of the access tokens it is exchanged for.
        self.refresh_token_claims: dict[str, dict[str, Any]] = {}

    @property
    def callback_url(self) -> str:
        """
        The upstream redirect URI, registered in the upstream OAuth client.

        :return:
        """

        return f"{self.configuration.public_url}{self.CALLBACK_PATH}"

    # region subclass hooks

    @abc.abstractmethod
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """
        Store a PendingAuthorization and return the upstream login URL.

        :param client:
        :param params:
        :return:
        """

    @abc.abstractmethod
    async def handle_callback(self, request: Request) -> Response:
        """
        The upstream redirects the browser here after the login (CALLBACK_PATH, a custom route without
        authentication): check the user, redirect to the MCP client with a horey authorization code.

        :param request:
        :return:
        """

    def issue_refresh_token_for_code(self, code: str) -> bool:
        """
        Whether the tokens of a horey authorization code include a horey refresh token.

        :param code: the horey authorization code being exchanged.
        :return: Default: True.
        """

        del code
        return True

    def on_issue_tokens(self, origin: str, refresh_token: str | None) -> None:
        """
        New horey tokens were issued. Synchronous on purpose: nothing runs between issuing the tokens and binding the
        upstream state to them.

        :param origin: the horey authorization code, or the horey refresh token being rotated.
        :param refresh_token: the new horey refresh token, None when none was issued.
        :return:
        """

    async def on_refresh(self, refresh_token: RefreshToken, scopes: list[str]) -> dict[str, Any] | None:
        """
        Called by exchange_refresh_token before rotating, after the refresh token was claimed: a concurrent
        exchange of the same refresh token already fails. May re-check the user upstream.

        :param refresh_token: the horey refresh token being exchanged.
        :param scopes: the requested scopes.
        :return: the claims of the new tokens, None to keep the current ones. Raise TokenError to refuse: the refresh
            token and its access tokens are then removed.
        """

        del refresh_token, scopes
        return None

    async def on_revoke(self, refresh_token: str) -> None:
        """
        Upstream revocation of the upstream state of a horey refresh token, best effort: log failures, don't raise.

        :param refresh_token: the horey refresh token being revoked.
        :return:
        """

        del refresh_token

    def on_drop_refresh_token(self, refresh_token: str) -> None:
        """
        A horey refresh token was removed: expired, rotated, revoked or refused on refresh.
        Drop the upstream state bound to it.

        :param refresh_token:
        :return:
        """

    def on_drop_authorization_code(self, code: str) -> None:
        """
        A horey authorization code expired unused. Drop the upstream state bound to it.

        :param code:
        :return:
        """

    # endregion

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if client_info.client_id is None:
            raise ValueError("client_id was not set")
        self.clients[client_info.client_id] = client_info

    def add_pending_authorization(self, client: OAuthClientInformationFull, params: AuthorizationParams,
                                  nonce: str | None = None, code_verifier: str | None = None) -> str:
        """
        Remember an MCP authorization while the user logs in upstream.

        :param client:
        :param params:
        :param nonce:
        :param code_verifier:
        :return: the upstream state.
        """

        self._purge_expired()
        state = secrets.token_urlsafe(32)
        self.pending_authorizations[state] = PendingAuthorization(
            client_id=str(client.client_id), params=params, expires_at=time.time() + self.AUTHORIZATION_TTL_SECONDS,
            nonce=nonce, code_verifier=code_verifier)
        return state

    def pop_pending_authorization(self, request: Request) -> PendingAuthorization | None:
        """
        The pending authorization of the callback state, removed: a replayed callback finds nothing.

        :param request:
        :return: None for an unknown or expired state.
        """

        self._purge_expired()
        return self.pending_authorizations.pop(request.query_params.get("state", ""), None)

    def issue_authorization_code(self, pending: PendingAuthorization, subject: str,
                                 claims: dict[str, Any] | None = None) -> AuthorizationCode:
        """
        A horey authorization code for the MCP client of a pending authorization.

        :param pending:
        :param subject: the user.
        :param claims: the claims of the tokens the code is exchanged for.
        :return:
        """

        params = pending.params
        authorization_code = AuthorizationCode(
            code=secrets.token_urlsafe(32),
            client_id=pending.client_id,
            scopes=params.scopes or [self.SCOPE],
            expires_at=time.time() + self.AUTHORIZATION_TTL_SECONDS,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=subject,
        )
        self.authorization_codes[authorization_code.code] = authorization_code
        if claims:
            self.code_claims[authorization_code.code] = dict(claims)
        return authorization_code

    @staticmethod
    def redirect_with_code(params: AuthorizationParams, authorization_code: AuthorizationCode) -> Response:
        """
        Redirect to the MCP client with the horey authorization code.

        :param params:
        :param authorization_code:
        :return:
        """

        return RedirectResponse(
            construct_redirect_uri(str(params.redirect_uri), code=authorization_code.code, state=params.state),
            status_code=302)

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        code = self.authorization_codes.get(authorization_code)
        if code is None or code.client_id != client.client_id or code.expires_at < time.time():
            return None
        return code

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        claims = self.code_claims.pop(authorization_code.code, None)
        if self.authorization_codes.pop(authorization_code.code, None) is None:
            raise TokenError(error="invalid_grant", error_description="Authorization code was already used")
        token = self._issue_tokens(str(client.client_id), authorization_code.scopes, authorization_code.resource,
                                   authorization_code.subject, claims=claims,
                                   issue_refresh_token=self.issue_refresh_token_for_code(authorization_code.code))
        self.on_issue_tokens(authorization_code.code, token.refresh_token)
        return token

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
        # Claim the refresh token before any await: a concurrent exchange of the same token fails.
        if self.refresh_tokens.pop(refresh_token.token, None) is None:
            raise TokenError(error="invalid_grant", error_description="Refresh token was already used")

        try:
            claims = await self.on_refresh(refresh_token, scopes)
        except TokenError:
            self._remove_refresh_token(refresh_token.token)
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            # Fail closed: no token on any doubt.
            logger.exception("Refresh token exchange failed")
            self._remove_refresh_token(refresh_token.token)
            raise TokenError(error="invalid_grant", error_description="Refresh failed, log in again") from None

        if claims is None:
            claims = self.refresh_token_claims.get(refresh_token.token)
        # Rotate: the old refresh token and its access tokens stop working.
        token = self._issue_tokens(str(client.client_id), scopes or refresh_token.scopes, refresh_token.resource,
                                   refresh_token.subject, claims=claims)
        self.on_issue_tokens(refresh_token.token, token.refresh_token)
        self._remove_refresh_token(refresh_token.token)
        return token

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
            refresh_token = self.token_pairs.pop(token.token, None)
            self.access_tokens.pop(token.token, None)
        else:
            refresh_token = token.token
        if refresh_token:
            await self.on_revoke(refresh_token)
            self._remove_refresh_token(refresh_token)

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def _issue_tokens(self, client_id: str, scopes: list[str], resource: str | None, subject: str | None,
                      claims: dict[str, Any] | None = None, issue_refresh_token: bool = True) -> OAuthToken:
        """
        New access token, and refresh token unless issue_refresh_token is False.

        :param client_id:
        :param scopes:
        :param resource:
        :param subject:
        :param claims: AccessToken.claims, kept with the refresh token for the refreshed access tokens.
        :param issue_refresh_token: False - the client logs in again when the access token expires.
        :return:
        """

        now = int(time.time())
        access_token = AccessToken(token=secrets.token_urlsafe(32), client_id=client_id, scopes=scopes,
                                   expires_at=now + self.configuration.access_token_ttl_seconds,
                                   resource=resource, subject=subject, claims=dict(claims) if claims else None)
        self.access_tokens[access_token.token] = access_token
        if not issue_refresh_token:
            return OAuthToken(access_token=access_token.token, expires_in=self.configuration.access_token_ttl_seconds,
                              scope=" ".join(scopes))

        refresh_token = RefreshToken(token=secrets.token_urlsafe(32), client_id=client_id, scopes=scopes,
                                     expires_at=now + self.configuration.refresh_token_ttl_seconds,
                                     resource=resource, subject=subject)
        self.refresh_tokens[refresh_token.token] = refresh_token
        self.token_pairs[access_token.token] = refresh_token.token
        if claims:
            self.refresh_token_claims[refresh_token.token] = dict(claims)
        return OAuthToken(access_token=access_token.token, expires_in=self.configuration.access_token_ttl_seconds,
                          scope=" ".join(scopes), refresh_token=refresh_token.token)

    def _remove_refresh_token(self, refresh_token: str) -> None:
        """
        Remove the refresh token, its claims, the access tokens issued with it and its upstream state.

        :param refresh_token:
        :return:
        """

        self.refresh_tokens.pop(refresh_token, None)
        self.refresh_token_claims.pop(refresh_token, None)
        for access_token in [key for key, value in self.token_pairs.items() if value == refresh_token]:
            self.token_pairs.pop(access_token, None)
            self.access_tokens.pop(access_token, None)
        self.on_drop_refresh_token(refresh_token)

    def _purge_expired(self) -> None:
        """
        Drop abandoned logins, unused authorization codes and expired tokens, with their upstream state.
        Expired tokens are refused anyway: this frees the memory of the ones never presented again.

        :return:
        """

        now = time.time()
        for state in [key for key, value in self.pending_authorizations.items() if value.expires_at < now]:
            del self.pending_authorizations[state]
        for code in [key for key, value in self.authorization_codes.items() if value.expires_at < now]:
            del self.authorization_codes[code]
            self.code_claims.pop(code, None)
            self.on_drop_authorization_code(code)
        for refresh_token in [key for key, value in self.refresh_tokens.items()
                              if value.expires_at is not None and value.expires_at < now]:
            self._remove_refresh_token(refresh_token)
        for access_token in [key for key, value in self.access_tokens.items()
                             if value.expires_at is not None and value.expires_at < now]:
            self.access_tokens.pop(access_token, None)
            self.token_pairs.pop(access_token, None)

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
