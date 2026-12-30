"""
Okta OAuth for the horey MCP server.

The server is the OAuth authorization server of its MCP clients (UpstreamOAuthProvider) and delegates the user login
to Okta (OIDC Authorization Code + PKCE, horey.okta_api.okta_oidc.OktaOIDC):

    MCP client -> /authorize -> Okta login -> /oauth/okta/callback -> MCP client redirect_uri?code=<horey code>
    MCP client -> /token -> horey access + refresh token -> /mcp with Bearer
    MCP client -> /token (refresh) -> Okta refresh, groups re-checked -> new horey tokens

Only members of okta_allowed_groups get tokens: the groups claim of the Okta ID token is checked at login and at
every refresh. The Okta tokens never leave the server: they are kept in memory, in an OktaSession bound to the horey
refresh token, and dropped with it.
"""

import dataclasses
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from mcp.server.auth.provider import AuthorizationParams, RefreshToken, TokenError
from mcp.shared.auth import OAuthClientInformationFull

from horey.h_logger import get_logger
from horey.mcp.mcp_server_configuration_policy import DEFAULT_OKTA_SCOPES, MCPServerConfigurationPolicy
from horey.mcp.upstream_oauth_provider import PendingAuthorization, UpstreamOAuthProvider
from horey.okta_api.okta_oidc import OktaOIDC, OktaOIDCError, generate_nonce, generate_pkce_pair

logger = get_logger()

LOCAL_HOSTS = ("localhost", "127.0.0.1")
ERROR_CODE_LENGTH = 64
ERROR_DESCRIPTION_LENGTH = 200
REFRESH_FAILED_DESCRIPTION = "Okta session is no longer valid, log in again"


class OktaIdentityError(ValueError):
    """
    The Okta user is not allowed to use the server.
    """


@dataclasses.dataclass
class OktaSession:
    """
    The upstream Okta state of a horey login, bound to its horey authorization code, then to its horey refresh token.
    The Okta refresh token never leaves the server.

    """

    login: str
    okta_user_id: str
    groups: list[str]
    upstream_refresh_token: str | None = dataclasses.field(repr=False)
    upstream_scopes: list[str]
    created_at: float
    last_checked_at: float


def plain_text(value: Any, length: int) -> str:
    """
    A short single line text from a query parameter: control characters removed, cut.

    :param value:
    :param length:
    :return: "" for anything but a string.
    """

    if not isinstance(value, str):
        return ""
    return "".join(character for character in value if character.isprintable())[:length].strip()


# pylint: disable-next=too-many-instance-attributes
class OktaOAuthProvider(UpstreamOAuthProvider):
    """
    MCP clients log in with Okta. Only members of okta_allowed_groups get tokens.

    Every horey token refresh refreshes the Okta session too: the groups claim of the new Okta ID token is checked
    again, so a user removed from the allowed groups (or deactivated) loses access at the next refresh, at most
    access_token_ttl_seconds later.

    A refresh FAILS CLOSED: any failure (Okta invalid_grant, the user no longer in an allowed group, a network error,
    an Okta 5xx) drops the session and answers invalid_grant, the client logs in again. The MCP SDK TokenErrorCode
    has no server_error, and an unreachable Okta must not extend access.

    Without an Okta refresh token (offline_access not granted) the clients get no horey refresh token: they log in
    again when the access token expires.
    """

    CALLBACK_PATH: str = "/oauth/okta/callback"
    DEFAULT_UPSTREAM_SCOPES: tuple[str, ...] = DEFAULT_OKTA_SCOPES

    def __init__(self, configuration: MCPServerConfigurationPolicy, oidc: OktaOIDC | None = None) -> None:
        """
        :param configuration:
        :param oidc: Default: an OktaOIDC of okta_issuer with client_secret_basic. Tests inject one built on
            httpx.MockTransport.
        """

        if not configuration.public_url:
            raise ValueError("public_url must be set when Okta OAuth is enabled")
        if not self._is_allowed_issuer(configuration.okta_issuer):
            raise ValueError("okta_issuer must be set when Okta OAuth is enabled: an https URL, e.g. "
                             "https://org-horey.okta.com (http only for localhost)")
        if not configuration.okta_client_id:
            raise ValueError("okta_client_id must be set when Okta OAuth is enabled")
        if not configuration.okta_client_secret:
            raise ValueError("okta_client_secret must be set when Okta OAuth is enabled")
        if not configuration.okta_allowed_groups:
            raise ValueError("okta_allowed_groups must be set when Okta OAuth is enabled: "
                             "otherwise any Okta user of the org can call every tool")
        super().__init__(configuration)

        self.oidc: OktaOIDC = oidc or OktaOIDC(str(configuration.okta_issuer), configuration.okta_client_id,
                                               configuration.okta_client_secret,
                                               token_endpoint_auth_method="client_secret_basic")
        # session id -> Okta session
        self.sessions: dict[str, OktaSession] = {}
        # horey authorization code -> session id, until the code is exchanged or expires.
        self.code_sessions: dict[str, str] = {}
        # horey refresh token -> session id
        self.refresh_token_sessions: dict[str, str] = {}

    @staticmethod
    def _is_allowed_issuer(issuer: str | None) -> bool:
        """
        An https URL, or http on localhost (tests).

        :param issuer:
        :return:
        """

        if not issuer:
            return False
        parts = urlsplit(issuer)
        return bool(parts.hostname) and (parts.scheme == "https" or (parts.scheme == "http"
                                                                     and parts.hostname in LOCAL_HOSTS))

    @property
    def upstream_scopes(self) -> list[str]:
        """
        The scopes requested from Okta.

        :return:
        """

        return list(self.configuration.okta_scopes or self.DEFAULT_UPSTREAM_SCOPES)

    # region login

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """
        Redirect the user to the Okta login. The URL is never logged: it carries the state and the nonce.

        :param client:
        :param params:
        :return:
        """

        nonce, pkce = generate_nonce(), generate_pkce_pair()
        # The state is secrets.token_urlsafe(32), as okta_oidc.generate_state.
        state = self.add_pending_authorization(client, params, nonce=nonce, code_verifier=pkce.verifier)
        return await self.oidc.build_authorization_url(redirect_uri=self.callback_url, scopes=self.upstream_scopes,
                                                       state=state, nonce=nonce, code_challenge=pkce.challenge)

    async def handle_callback(self, request: Request) -> Response:
        """
        CALLBACK_PATH route: handle_okta_callback.

        :param request:
        :return:
        """

        return await self.handle_okta_callback(request)

    async def handle_okta_callback(self, request: Request) -> Response:
        """
        Okta redirects here after the login: exchange the Okta code, validate the ID token, check the groups,
        redirect to the MCP client with a horey authorization code.

        :param request:
        :return:
        """

        # Popped before any await: a replayed callback finds nothing.
        pending = self.pop_pending_authorization(request)
        if pending is None:
            return PlainTextResponse("Unknown or expired login, start the authentication again", status_code=400)

        if "error" in request.query_params:
            return self._okta_error_redirect(pending.params, request)

        code = request.query_params.get("code")
        if not code:
            return self._redirect_error(pending.params, "invalid_request", "Okta returned no code")
        return await self._login(pending, code)

    def _okta_error_redirect(self, params: AuthorizationParams, request: Request) -> Response:
        """
        Okta redirected with an error, e.g. access_denied when the user is not assigned to the Okta app.
        The error and its description are copied as short plain text only.

        :param params:
        :param request:
        :return:
        """

        error = plain_text(request.query_params["error"], ERROR_CODE_LENGTH) or "unknown_error"
        logger.warning(f"Okta login failed: {error}")
        description = f"Okta login failed: {error}"
        error_description = plain_text(request.query_params.get("error_description"), ERROR_DESCRIPTION_LENGTH)
        if error_description:
            description += f": {error_description}"
        return self._redirect_error(params, "access_denied", description)

    async def _login(self, pending: PendingAuthorization, code: str) -> Response:
        """
        Exchange the Okta code, validate the ID token against the nonce, check the user, create the session and
        redirect to the MCP client with a horey authorization code.

        :param pending:
        :param code: the Okta authorization code.
        :return:
        """

        params = pending.params
        try:
            tokens = await self.oidc.exchange_code(code, redirect_uri=self.callback_url,
                                                   code_verifier=str(pending.code_verifier))
            if not tokens.id_token:
                raise OktaIdentityError("Okta returned no ID token: request the openid scope")
            claims = await self.oidc.validate_id_token(tokens.id_token, nonce=pending.nonce)
            login, groups = self.check_claims(claims)
        except OktaIdentityError as error_instance:
            logger.warning(f"Okta login rejected: {error_instance}")
            return self._redirect_error(params, "access_denied", str(error_instance))
        except OktaOIDCError as error_instance:
            if error_instance.error == "invalid_id_token":
                logger.warning(f"Okta login rejected, invalid ID token: {error_instance}")
                return self._redirect_error(params, "access_denied", "Okta ID token rejected")
            logger.warning(f"Okta code exchange failed: {error_instance}")
            return self._redirect_error(params, "server_error", "Okta code exchange failed")

        now = time.time()
        session = OktaSession(login=login, okta_user_id=str(claims["sub"]), groups=groups,
                              upstream_refresh_token=tokens.refresh_token, upstream_scopes=self.upstream_scopes,
                              created_at=now, last_checked_at=now)
        session_id = secrets.token_urlsafe(32)
        self.sessions[session_id] = session
        authorization_code = self.issue_authorization_code(pending, login, claims=self.token_claims(session))
        self.code_sessions[authorization_code.code] = session_id
        logger.info(f"Okta login: {login}, groups: {groups}")
        return self.redirect_with_code(params, authorization_code)

    def check_claims(self, claims: dict[str, Any]) -> tuple[str, list[str]]:
        """
        Check the validated Okta ID token claims: sub, the login, the groups against okta_allowed_groups and the
        optional amr.

        :param claims:
        :return: (login, the matched allowed groups). Raises OktaIdentityError.
        """

        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise OktaIdentityError("the ID token has no sub claim")

        login = claims.get("preferred_username") or claims.get("email")
        if not isinstance(login, str) or not login.strip():
            raise OktaIdentityError("the ID token has no preferred_username nor email claim")
        login = login.strip().lower()

        groups = claims.get("groups")
        if not isinstance(groups, list) or not all(isinstance(group, str) for group in groups):
            raise OktaIdentityError("the ID token has no groups claim: configure the Okta app's groups claim filter "
                                    "and request the groups scope")
        matched = [group for group in self.configuration.okta_allowed_groups or [] if group in groups]
        if not matched:
            raise OktaIdentityError(f"{login} is not in an allowed group")

        required_amr = self.configuration.okta_required_amr
        if required_amr:
            amr = claims.get("amr")
            if not isinstance(amr, list) or not any(value in amr for value in required_amr):
                raise OktaIdentityError(f"{login} did not authenticate with one of the required methods "
                                        f"{required_amr}")
        return login, matched

    def check_identity(self, claims: dict[str, Any]) -> str:
        """
        Check the validated Okta ID token claims.

        :param claims:
        :return: the login (preferred_username or email, lower case). Raises OktaIdentityError.
        """

        return self.check_claims(claims)[0]

    @staticmethod
    def token_claims(session: OktaSession) -> dict[str, Any]:
        """
        AccessToken.claims of the horey tokens of a session.

        :param session:
        :return:
        """

        return {"groups": list(session.groups), "okta_sub": session.okta_user_id}

    # endregion

    # region base class hooks

    def _session_of_code(self, code: str) -> OktaSession | None:
        """
        The session bound to a horey authorization code.

        :param code:
        :return:
        """

        session_id = self.code_sessions.get(code)
        return self.sessions.get(session_id) if session_id else None

    def issue_refresh_token_for_code(self, code: str) -> bool:
        session = self._session_of_code(code)
        if session is None:
            return False
        if not session.upstream_refresh_token:
            logger.info(f"Okta returned no refresh token for {session.login} (offline_access not granted): no horey "
                        f"refresh token, the client logs in again after "
                        f"{self.configuration.access_token_ttl_seconds} seconds")
            return False
        return True

    def on_issue_tokens(self, origin: str, refresh_token: str | None) -> None:
        session_id = self.code_sessions.pop(origin, None) or self.refresh_token_sessions.pop(origin, None)
        if session_id is None:
            return
        if refresh_token:
            self.refresh_token_sessions[refresh_token] = session_id
        else:
            # No horey refresh token: the session can't be used anymore.
            self.sessions.pop(session_id, None)

    def on_drop_refresh_token(self, refresh_token: str) -> None:
        session_id = self.refresh_token_sessions.pop(refresh_token, None)
        if session_id:
            self.sessions.pop(session_id, None)

    def on_drop_authorization_code(self, code: str) -> None:
        session_id = self.code_sessions.pop(code, None)
        if session_id:
            self.sessions.pop(session_id, None)

    async def on_refresh(self, refresh_token: RefreshToken, scopes: list[str]) -> dict[str, Any] | None:
        """
        Refresh the Okta session and check the user again: the groups claim of the new ID token is evaluated by Okta
        now. Fails closed: any failure answers invalid_grant, the base class then drops the horey tokens and the
        session.

        :param refresh_token:
        :param scopes:
        :return: the claims of the new horey tokens.
        """

        del scopes
        session_id = self.refresh_token_sessions.get(refresh_token.token)
        session = self.sessions.get(session_id) if session_id else None
        if session is None or not session.upstream_refresh_token:
            logger.warning(f"Okta refresh rejected for {refresh_token.subject}: no Okta session")
            raise TokenError(error="invalid_grant", error_description=REFRESH_FAILED_DESCRIPTION)

        try:
            tokens = await self.oidc.refresh(session.upstream_refresh_token, scopes=session.upstream_scopes)
            if not tokens.id_token:
                raise OktaIdentityError("Okta returned no ID token on refresh")
            claims = await self.oidc.validate_id_token(tokens.id_token)
            if claims.get("sub") != session.okta_user_id:
                raise OktaIdentityError("the refreshed ID token belongs to another Okta user")
            login, groups = self.check_claims(claims)
        except OktaOIDCError as error_instance:
            logger.warning(f"Okta refresh rejected for {session.login}: OktaOIDCError {error_instance.error}")
            raise TokenError(error="invalid_grant", error_description=REFRESH_FAILED_DESCRIPTION) from None
        except OktaIdentityError as error_instance:
            logger.warning(f"Okta refresh rejected for {session.login}: OktaIdentityError {error_instance}")
            raise TokenError(error="invalid_grant", error_description=REFRESH_FAILED_DESCRIPTION) from None

        if tokens.refresh_token:
            # Okta rotated the refresh token. Not rotated: keep the old one.
            session.upstream_refresh_token = tokens.refresh_token
        session.login = login
        session.groups = groups
        session.last_checked_at = time.time()
        logger.info(f"Okta refresh: {login}, groups: {groups}")
        return self.token_claims(session)

    async def on_revoke(self, refresh_token: str) -> None:
        # Detach the session before awaiting: it can't be refreshed while Okta revokes its token.
        session_id = self.refresh_token_sessions.pop(refresh_token, None)
        session = self.sessions.pop(session_id, None) if session_id else None
        if session is None or not session.upstream_refresh_token:
            return
        try:
            await self.oidc.revoke(session.upstream_refresh_token, token_type_hint="refresh_token")
            logger.info(f"Okta refresh token revoked for {session.login}")
        except OktaOIDCError as error_instance:
            logger.warning(f"Okta revocation failed for {session.login}: {error_instance.error}")

    # endregion
