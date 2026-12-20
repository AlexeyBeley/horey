"""
Okta API: read-only access to the Okta management API (users, groups, applications, System Log) with an API token
(SSWS) or an OAuth 2.0 API service app (client credentials with private_key_jwt client authentication).

Every management call is a GET to <org_url>/api/v1. The only POST is the service app token request.
"""

import math
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

import requests
from horey.h_logger import get_logger
from horey.okta_api import __version__
from horey.okta_api.okta_api_configuration_policy import AUTH_MODE_SERVICE_APP, OktaAPIConfigurationPolicy
from horey.okta_api.okta_objects import OktaApplication, OktaGroup, OktaLogEvent, OktaUser, sanitize
from horey.okta_api.okta_oidc import CLIENT_ASSERTION_TYPE, build_client_assertion
from horey.okta_api.time_utils import to_okta_time

logger = get_logger()

API_PATH = "/api/v1"
TOKEN_PATH = "/oauth2/v1/token"
# The page size we request: Okta caps it per endpoint.
PAGE_SIZE = 200
# Hard cap of any paginate() call.
MAX_ITEMS = 10000
# HTTP 429: the attempts in total and the cap of each sleep until X-Rate-Limit-Reset.
RATE_LIMIT_ATTEMPTS = 3
MAX_RATE_LIMIT_SLEEP_SECONDS = 60
# Sleeps before retrying a request that failed with a connection error, a timeout or HTTP 5xx.
# Every management call is a GET: retrying is safe.
READ_RETRY_SLEEPS_SECONDS = (1, 2)
TOKEN_EXPIRY_MARGIN_SECONDS = 60
DEFAULT_TOKEN_EXPIRES_IN_SECONDS = 3600
OKTA_ID_REGEX = re.compile(r"^(00u|00g|0oa)[A-Za-z0-9]{17}$")
LOG_SORT_ORDERS = ("ASCENDING", "DESCENDING")
ERROR_SUMMARY_LENGTH = 300
USER_AGENT = f"horey.okta_api/{__version__}"


class OktaAPIError(Exception):
    """
    An Okta management API or token request failed: an Okta error, an OAuth error, an HTTP error, or Okta could not
    be reached. str() is a one line message saying what to do. It never contains the query string (search expressions
    can contain user data), the request headers nor any token.

    """

    AUTH_HINT = "Check api_token / the service app credentials in the okta_api configuration."
    PERMISSION_HINT = ("The token lacks the permission or scope: Okta admin role / service app scopes (okta.users.read, "
                       "okta.groups.read, okta.apps.read, okta.logs.read).")
    NOT_FOUND_HINT = "Check the id, login or name."
    RATE_LIMIT_HINT = "Okta rate limit: retry later."
    UNREACHABLE_HINT = "Okta could not be reached or failed: retry later."
    DPOP_HINT = ("The Okta service app requires DPoP, which horey.okta_api does not support: disable \"Require "
                 "Demonstrating Proof of Possession (DPoP) header in token requests\" in the app settings.")
    HINTS = {
        "E0000011": AUTH_HINT,
        "invalid_client": AUTH_HINT,
        "E0000006": PERMISSION_HINT,
        "E0000015": PERMISSION_HINT,
        "invalid_scope": PERMISSION_HINT,
        "E0000007": NOT_FOUND_HINT,
        "E0000047": RATE_LIMIT_HINT,
    }
    STATUS_HINTS = {401: AUTH_HINT, 403: PERMISSION_HINT, 404: NOT_FOUND_HINT, 429: RATE_LIMIT_HINT}
    UNREACHABLE_ERRORS = ("connection_error", "timeout")

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def __init__(self, method: str, path: str, status_code: int | None = None, error_code: str = "unknown_error",
                 error_summary: str | None = None, error_id: str | None = None, error_causes: list[str] | None = None,
                 retry_after: int | None = None) -> None:
        self.method = method
        self.path = path.split("?", 1)[0]
        self.status_code = status_code
        self.error_code = error_code
        self.error_summary = error_summary
        self.error_id = error_id
        self.error_causes = list(error_causes or [])
        self.retry_after = retry_after
        super().__init__(self.generate_message())

    def __reduce__(self) -> tuple[Any, ...]:
        return self.__class__, (self.method, self.path, self.status_code, self.error_code, self.error_summary,
                                self.error_id, self.error_causes, self.retry_after)

    def hint(self) -> str:
        """
        What to do about the error.

        :return: "" if there is nothing specific.
        """

        if "dpop" in f"{self.error_code} {self.error_summary or ''}".lower():
            return self.DPOP_HINT
        if self.error_code in self.HINTS:
            return self.HINTS[self.error_code]
        status_code = self.status_code or 0
        if status_code in self.STATUS_HINTS:
            return self.STATUS_HINTS[status_code]
        if self.error_code in self.UNREACHABLE_ERRORS or status_code >= 500:
            return self.UNREACHABLE_HINT
        return ""

    def generate_message(self) -> str:
        """
        One line: the request, the error code, its summary and causes, the HTTP status and the hint.

        :return:
        """

        def one_line(text: str) -> str:
            return " ".join(text.split())[:ERROR_SUMMARY_LENGTH]

        message = f"Okta {self.method} {self.path} failed: {self.error_code}"
        if self.error_summary:
            message += f" {one_line(self.error_summary).rstrip('.')}"
        details = [one_line(cause).rstrip(".") for cause in self.error_causes if cause]
        if self.retry_after is not None:
            details.append(f"retry after {self.retry_after}s")
        if self.status_code is not None and not self.error_code.startswith("http_"):
            details.append(f"HTTP {self.status_code}")
        message += (f" ({', '.join(details)})" if details else "") + "."
        hint = self.hint()
        return f"{message} {hint}" if hint else message


# pylint: disable-next=too-many-instance-attributes
class OktaAPI:
    """
    Read-only Okta management API client. Thread safe: the MCP server calls it from worker threads.

    """

    def __init__(self, configuration: OktaAPIConfigurationPolicy, clock: Callable[[], float] = time.time) -> None:
        """
        :param configuration: validated here.
        :param clock: epoch seconds, for the service app token expiry and X-Rate-Limit-Reset.
        """

        configuration.validate()
        self.org_url: str = configuration.org_url
        self.auth_mode: str = configuration.auth_mode()
        self.scopes: list[str] = list(configuration.scopes)
        self.timeout: int = configuration.request_timeout_seconds
        self._api_token = configuration.api_token
        self._client_id = configuration.client_id
        self._private_key = configuration.private_key
        self._private_key_file_path = configuration.private_key_file_path
        self._private_key_id = configuration.private_key_id
        self._clock = clock
        self._token_lock = threading.Lock()
        self._access_token: str | None = None
        self._token_expires_at = 0.0
        self._granted_scopes: list[str] | None = None

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(org_url={self.org_url!r}, auth_mode={self.auth_mode!r})"

    # region auth

    def _authorization_header(self) -> str:
        """
        The Authorization header value.

        :return: "SSWS <token>" or "Bearer <service app access token>".
        """

        if self.auth_mode == AUTH_MODE_SERVICE_APP:
            return f"Bearer {self._get_service_app_token()}"
        return f"SSWS {self._api_token}"

    def _load_private_key(self) -> str:
        """
        The service app private key, read from private_key_file_path on the first token request.

        :return:
        """

        if self._private_key is None:
            with open(str(self._private_key_file_path), encoding="utf-8") as file_handler:
                self._private_key = file_handler.read()
        return self._private_key

    def _get_service_app_token(self) -> str:
        """
        The service app access token, cached until TOKEN_EXPIRY_MARGIN_SECONDS before it expires.

        :return:
        """

        with self._token_lock:
            now = self._clock()
            if self._access_token and now < self._token_expires_at - TOKEN_EXPIRY_MARGIN_SECONDS:
                return self._access_token

            access_token, expires_in = self._request_service_app_token()
            self._access_token = access_token
            self._token_expires_at = now + expires_in
            return access_token

    def _invalidate_service_app_token(self, authorization: str) -> None:
        """
        Drop the cached token after a 401, unless another thread already replaced it.

        :param authorization: the Authorization header the 401 answered.
        :return:
        """

        with self._token_lock:
            if self._access_token and authorization == f"Bearer {self._access_token}":
                self._access_token = None

    def _request_service_app_token(self) -> tuple[str, int]:
        """
        POST {org_url}/oauth2/v1/token: client credentials with a private_key_jwt client assertion.

        :return: (access token, expires_in seconds). Raises OktaAPIError.
        """

        token_url = self.org_url + TOKEN_PATH
        assertion = build_client_assertion(str(self._client_id), token_url, self._load_private_key(),
                                           key_id=self._private_key_id, clock=self._clock)
        data = {"grant_type": "client_credentials", "scope": " ".join(self.scopes),
                "client_assertion_type": CLIENT_ASSERTION_TYPE, "client_assertion": assertion}
        logger.info(f"Requesting an Okta service app access token from {token_url}")
        try:
            response = requests.post(token_url, data=data, headers={"Accept": "application/json",
                                                                    "User-Agent": USER_AGENT},
                                     timeout=self.timeout)
        except requests.exceptions.RequestException as error_inst:
            # from None: the requests exception holds the request, the client assertion is in its body.
            raise OktaAPIError("POST", TOKEN_PATH, error_code=self._request_error_code(error_inst)) from None

        payload = self._json_or_none(response)
        if response.status_code != 200:
            raise self._error_from_response("POST", TOKEN_PATH, response)
        if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
            raise OktaAPIError("POST", TOKEN_PATH, response.status_code, "invalid_response",
                               "the token response has no access_token")

        expires_in = payload.get("expires_in")
        if not isinstance(expires_in, (int, float)) or isinstance(expires_in, bool) or expires_in <= 0:
            expires_in = DEFAULT_TOKEN_EXPIRES_IN_SECONDS
        if isinstance(payload.get("scope"), str):
            self._granted_scopes = payload["scope"].split()
        return payload["access_token"], int(expires_in)

    # endregion

    # region transport

    def _request_url(self, path: str, url: str | None) -> str:
        """
        The URL of a GET: org_url + path, or an absolute "next" link, which must stay under org_url + API_PATH so a
        forged Link header can't send the token elsewhere.

        :param path: e.g. "/api/v1/users"
        :param url: an absolute URL overriding path.
        :return:
        """

        if url is None:
            if not path.startswith(f"{API_PATH}/"):
                raise ValueError(f"Okta API path must start with {API_PATH}/, received: {path.split('?', 1)[0]!r}")
            return self.org_url + path

        parts, org_parts = urlsplit(url), urlsplit(self.org_url)
        if (parts.scheme != org_parts.scheme or parts.netloc != org_parts.netloc
                or not (parts.path == API_PATH or parts.path.startswith(f"{API_PATH}/"))):
            raise ValueError(f"Refusing to follow a link outside {self.org_url}{API_PATH}: "
                             f"{parts.scheme}://{parts.netloc}{parts.path}")
        return url

    def _get(self, path: str, params: dict[str, Any] | None = None, url: str | None = None) -> requests.Response:
        """
        GET a management API URL: every management call goes through here.
        HTTP 429 sleeps until X-Rate-Limit-Reset, RATE_LIMIT_ATTEMPTS attempts in total. Connection errors, timeouts
        and HTTP 5xx are retried after READ_RETRY_SLEEPS_SECONDS. A 401 in the service_app mode renews the token and
        retries once. Other 4xx raise immediately.

        :param path: e.g. "/api/v1/users"
        :param params: the query parameters.
        :param url: an absolute URL (a "next" link) overriding path and params.
        :return: the response, HTTP 2xx. Raises OktaAPIError otherwise.
        """

        request_url = self._request_url(path, url)
        error_path = urlsplit(request_url).path
        retry_sleeps = list(READ_RETRY_SLEEPS_SECONDS)
        rate_limited_attempts = 0
        token_renewed = False
        while True:
            authorization = self._authorization_header()
            headers = {"Authorization": authorization, "Accept": "application/json", "User-Agent": USER_AGENT}
            try:
                response = requests.get(request_url, params=params, headers=headers, timeout=self.timeout)
            except requests.exceptions.RequestException as error_inst:
                error = OktaAPIError("GET", error_path, error_code=self._request_error_code(error_inst))
                if not retry_sleeps:
                    # from None: the requests exception text contains the URL with its query string.
                    raise error from None
                self._sleep_before_retry(error, retry_sleeps.pop(0))
                continue

            if response.status_code == 429:
                rate_limited_attempts += 1
                error = self._error_from_response("GET", error_path, response)
                if rate_limited_attempts >= RATE_LIMIT_ATTEMPTS:
                    raise error
                self._sleep_before_retry(error, self._rate_limit_sleep_seconds(response))
                continue

            if response.status_code >= 500 and retry_sleeps:
                self._sleep_before_retry(self._error_from_response("GET", error_path, response), retry_sleeps.pop(0))
                continue

            if response.status_code == 401 and self.auth_mode == AUTH_MODE_SERVICE_APP and not token_renewed:
                token_renewed = True
                logger.warning(f"Okta GET {error_path} answered HTTP 401: renewing the service app token")
                self._invalidate_service_app_token(authorization)
                continue

            if response.status_code >= 400:
                raise self._error_from_response("GET", error_path, response)
            return response

    @staticmethod
    def _request_error_code(error_inst: requests.exceptions.RequestException) -> str:
        """
        The OktaAPIError code of a request that got no response.

        :param error_inst:
        :return:
        """

        if isinstance(error_inst, requests.exceptions.Timeout):
            return "timeout"
        return "connection_error"

    def _rate_limit_sleep_seconds(self, response: requests.Response) -> int:
        """
        Seconds until X-Rate-Limit-Reset (epoch seconds), clamped to [1, MAX_RATE_LIMIT_SLEEP_SECONDS].

        :param response: a 429 response.
        :return: 1 without the header.
        """

        try:
            seconds = math.ceil(float(response.headers.get("X-Rate-Limit-Reset")) - self._clock())
        except (TypeError, ValueError, OverflowError):
            return 1
        return max(1, min(seconds, MAX_RATE_LIMIT_SLEEP_SECONDS))

    @staticmethod
    def _sleep_before_retry(error: OktaAPIError, seconds: float) -> None:
        """
        Log and sleep before a retry. Logs the path without the query string.

        :param error: the failure being retried.
        :param seconds:
        :return:
        """

        logger.warning(f"Okta {error.method} {error.path} failed: {error.error_code}, retrying in {seconds}s")
        time.sleep(seconds)

    @staticmethod
    def _json_or_none(response: requests.Response) -> Any:
        """
        The JSON body, None when it is not JSON.

        :param response:
        :return:
        """

        try:
            return response.json()
        except ValueError:
            return None

    def _error_from_response(self, method: str, path: str, response: requests.Response) -> OktaAPIError:
        """
        The OktaAPIError of an HTTP error response: an Okta error body {"errorCode", "errorSummary", "errorId",
        "errorCauses": [{"errorSummary"}]}, an OAuth error body {"error", "error_description"}, or http_<status>.

        :param method:
        :param path: without the query string.
        :param response:
        :return:
        """

        status_code = response.status_code
        retry_after = self._rate_limit_sleep_seconds(response) if status_code == 429 else None
        payload = self._json_or_none(response)
        if isinstance(payload, dict) and payload.get("errorCode"):
            causes = [str(cause["errorSummary"]) for cause in payload.get("errorCauses") or []
                      if isinstance(cause, dict) and cause.get("errorSummary")]
            return OktaAPIError(method, path, status_code, str(payload["errorCode"]),
                                str(payload["errorSummary"]) if payload.get("errorSummary") else None,
                                str(payload["errorId"]) if payload.get("errorId") else None, causes, retry_after)
        if isinstance(payload, dict) and payload.get("error"):
            return OktaAPIError(method, path, status_code, str(payload["error"]),
                                str(payload["error_description"]) if payload.get("error_description") else None,
                                retry_after=retry_after)
        return OktaAPIError(method, path, status_code, f"http_{status_code}", retry_after=retry_after)

    def _parse_json(self, response: requests.Response, path: str) -> Any:
        """
        The JSON of a successful response.

        :param response:
        :param path: for the error.
        :return:
        """

        payload = self._json_or_none(response)
        if payload is None:
            raise OktaAPIError("GET", urlsplit(path).path, response.status_code, "invalid_response",
                               "the response is not JSON")
        return payload

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """
        GET and parse the JSON.

        :param path: e.g. "/api/v1/users/00uHOREY000000000001"
        :param params:
        :return:
        """

        return self._parse_json(self._get(path, params), path)

    def _get_object(self, path: str) -> dict[str, Any]:
        """
        GET a single object.

        :param path:
        :return:
        """

        payload = self._get_json(path)
        if not isinstance(payload, dict):
            raise OktaAPIError("GET", path, 200, "invalid_response", "a JSON object was expected")
        return payload

    def paginate(self, path: str, params: dict[str, Any] | None = None,
                 max_items: int = MAX_ITEMS) -> Iterator[dict[str, Any]]:
        """
        The items of a list endpoint, following the Link rel="next" headers.
        Stops at max_items (capped at MAX_ITEMS), without a next link, or on an empty page: the System Log returns a
        next link forever when polling.

        :param path: e.g. "/api/v1/users"
        :param params: the first page query parameters. limit defaults to PAGE_SIZE (max_items when smaller).
        :param max_items:
        :return:
        """

        max_items = min(max_items, MAX_ITEMS)
        if max_items <= 0:
            return

        page_params = dict(params or {})
        page_params.setdefault("limit", min(PAGE_SIZE, max_items))
        next_url: str | None = None
        count = 0
        while True:
            response = self._get(path, params=None if next_url else page_params, url=next_url)
            items = self._parse_json(response, path)
            if not isinstance(items, list):
                raise OktaAPIError("GET", path, response.status_code, "invalid_response", "a JSON list was expected")
            if not items:
                return

            for item in items:
                if not isinstance(item, dict):
                    continue
                yield item
                count += 1
                if count >= max_items:
                    return

            next_url = (response.links.get("next") or {}).get("url")
            if not next_url:
                return

    # endregion

    # region users

    @staticmethod
    def _check_value(name: str, value: Any) -> str:
        """
        A non empty string argument.

        :param name:
        :param value:
        :return: value
        """

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non empty string")
        return value

    @staticmethod
    def _search_params(query: str | None, search: str | None, query_meaning: str) -> dict[str, str]:
        """
        q and search parameters: Okta does not combine them.

        :param query:
        :param search:
        :param query_meaning: for the error message.
        :return:
        """

        if query and search:
            raise ValueError(f"query ({query_meaning}) and search can not be combined: Okta does not combine q with "
                             f"search")
        params = {}
        if query:
            params["q"] = query
        if search:
            params["search"] = search
        return params

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def list_users(self, query: str | None = None, search: str | None = None, filter_expression: str | None = None,
                   max_items: int = MAX_ITEMS) -> list[OktaUser]:
        """
        GET /api/v1/users.

        :param query: Okta "q": prefix match on first name, last name and email.
        :param search: Okta search expression, e.g. 'status eq "ACTIVE"', passed as is. Not with query.
        :param filter_expression: Okta "filter" expression, passed as is.
        :param max_items:
        :return:
        """

        params = self._search_params(query, search, "a name or email prefix")
        if filter_expression:
            params["filter"] = filter_expression
        return [OktaUser.from_dict(item) for item in self.paginate(f"{API_PATH}/users", params, max_items)]

    def get_user(self, user: str) -> OktaUser:
        """
        GET /api/v1/users/{user}.

        :param user: an Okta user id or a login, e.g. "user-horey@horey.com".
        :return:
        """

        user = self._check_value("user", user).strip()
        return OktaUser.from_dict(self._get_object(f"{API_PATH}/users/{quote(user, safe='')}"))

    def list_user_groups(self, user_id: str, max_items: int = MAX_ITEMS) -> list[OktaGroup]:
        """
        GET /api/v1/users/{id}/groups.

        :param user_id: an Okta user id (a login works too).
        :param max_items:
        :return:
        """

        return [OktaGroup.from_dict(item) for item in self._iter_user_groups(user_id, max_items)]

    def _iter_user_groups(self, user_id: str, max_items: int = MAX_ITEMS) -> Iterator[dict[str, Any]]:
        """
        The groups of a user, lazily.

        :param user_id:
        :param max_items:
        :return:
        """

        user_id = self._check_value("user_id", user_id).strip()
        return self.paginate(f"{API_PATH}/users/{quote(user_id, safe='')}/groups", max_items=max_items)

    # endregion

    # region groups

    def list_groups(self, query: str | None = None, search: str | None = None,
                    max_items: int = MAX_ITEMS) -> list[OktaGroup]:
        """
        GET /api/v1/groups.

        :param query: Okta "q": group name prefix.
        :param search: Okta search expression, e.g. 'type eq "OKTA_GROUP"', passed as is. Not with query.
        :param max_items:
        :return:
        """

        params = self._search_params(query, search, "a group name prefix")
        return [OktaGroup.from_dict(item) for item in self.paginate(f"{API_PATH}/groups", params, max_items)]

    def get_group(self, group_id: str) -> OktaGroup:
        """
        GET /api/v1/groups/{id}.

        :param group_id:
        :return:
        """

        group_id = self._check_value("group_id", group_id).strip()
        return OktaGroup.from_dict(self._get_object(f"{API_PATH}/groups/{quote(group_id, safe='')}"))

    def find_groups_by_name(self, name: str) -> list[OktaGroup]:
        """
        The groups named exactly name (case-sensitive): search profile.name eq, then filtered client-side, the
        server-side match semantics vary.

        :param name: e.g. "group-horey"
        :return: several groups can share a name.
        """

        name = self._check_value("name", name)
        escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        return [group for group in self.list_groups(search=f'profile.name eq "{escaped}"') if group.name == name]

    def resolve_group(self, group: str) -> OktaGroup:
        """
        A group by id (00g...) or exact name.

        :param group:
        :return: raises ValueError when no group or several groups have the name.
        """

        group = self._check_value("group", group)
        if OKTA_ID_REGEX.match(group) and group.startswith("00g"):
            return self.get_group(group)

        matches = self.find_groups_by_name(group)
        if not matches:
            raise ValueError(f"group {group} not found")
        if len(matches) > 1:
            raise ValueError(f"{len(matches)} groups are named {group}, pass the group id instead: "
                             f"{', '.join(str(match.id) for match in matches)}")
        return matches[0]

    def list_group_users(self, group_id: str, max_items: int = MAX_ITEMS, status: str | None = None) -> list[OktaUser]:
        """
        GET /api/v1/groups/{id}/users.

        :param group_id:
        :param max_items: the number of users returned.
        :param status: keep only the users with that status (client-side filter, scans up to MAX_ITEMS members).
        :return:
        """

        group_id = self._check_value("group_id", group_id).strip()
        path = f"{API_PATH}/groups/{quote(group_id, safe='')}/users"
        users: list[OktaUser] = []
        for item in self.paginate(path, max_items=MAX_ITEMS if status else max_items):
            user = OktaUser.from_dict(item)
            if status and user.status != status:
                continue
            users.append(user)
            if len(users) >= max_items:
                break
        return users

    def is_user_in_group(self, user: str, group: str) -> tuple[OktaUser, OktaGroup, bool]:
        """
        Is the user a member of the group. Scans the user's groups, not the group's members: users have far fewer
        groups than big groups have members.

        :param user: an Okta user id or a login.
        :param group: a group id or exact name.
        :return: (user, group, is_member)
        """

        okta_user = self.get_user(user)
        okta_group = self.resolve_group(group)
        is_member = any(item.get("id") == okta_group.id for item in self._iter_user_groups(str(okta_user.id)))
        return okta_user, okta_group, is_member

    # endregion

    # region applications

    def list_apps(self, query: str | None = None, include_inactive: bool = False,
                  max_items: int = MAX_ITEMS) -> list[OktaApplication]:
        """
        GET /api/v1/apps.

        :param query: Okta "q": name or label prefix.
        :param include_inactive: Default: ACTIVE apps only.
        :param max_items:
        :return:
        """

        params = {}
        if query:
            params["q"] = query
        if not include_inactive:
            params["filter"] = 'status eq "ACTIVE"'
        return [OktaApplication.from_dict(item) for item in self.paginate(f"{API_PATH}/apps", params, max_items)]

    def get_app(self, app_id: str) -> OktaApplication:
        """
        GET /api/v1/apps/{id}.

        :param app_id:
        :return:
        """

        app_id = self._check_value("app_id", app_id).strip()
        return OktaApplication.from_dict(self._get_object(f"{API_PATH}/apps/{quote(app_id, safe='')}"))

    def resolve_app(self, app: str) -> OktaApplication:
        """
        An app by id (0oa...) or exact label or name (case-insensitive), active or not.

        :param app:
        :return: raises ValueError when no app or several apps match.
        """

        app = self._check_value("app", app).strip()
        if OKTA_ID_REGEX.match(app) and app.startswith("0oa"):
            return self.get_app(app)

        needle = app.casefold()
        matches = {okta_app.id: okta_app for okta_app in self.list_apps(query=app, include_inactive=True)
                   if needle in (str(okta_app.label or "").casefold(), str(okta_app.name or "").casefold())}
        if not matches:
            raise ValueError(f"app {app} not found")
        if len(matches) > 1:
            raise ValueError(f"{len(matches)} apps are labeled or named {app}, pass the app id instead: "
                             f"{', '.join(str(app_id) for app_id in matches)}")
        return next(iter(matches.values()))

    def list_app_group_assignments(self, app_id: str, max_items: int = MAX_ITEMS) -> list[dict[str, Any]]:
        """
        GET /api/v1/apps/{id}/groups.

        :param app_id:
        :param max_items:
        :return: sanitized assignments [{"id": group id, "priority": ...}]. The caller resolves the group names.
        """

        app_id = self._check_value("app_id", app_id).strip()
        return [sanitize(item) for item in self.paginate(f"{API_PATH}/apps/{quote(app_id, safe='')}/groups",
                                                         max_items=max_items)]

    def list_app_user_assignments(self, app_id: str, max_items: int = MAX_ITEMS,
                                  scope: str | None = None) -> list[dict[str, Any]]:
        """
        GET /api/v1/apps/{id}/users. Never returns credentials.password nor the app user profile.

        :param app_id:
        :param max_items: the number of assignments returned.
        :param scope: keep only USER (direct) or GROUP assignments (client-side filter, scans up to MAX_ITEMS).
        :return: [{"id": user id, "scope": USER | GROUP, "status", "user_name": credentials.userName}]
        """

        app_id = self._check_value("app_id", app_id).strip()
        path = f"{API_PATH}/apps/{quote(app_id, safe='')}/users"
        assignments: list[dict[str, Any]] = []
        for item in self.paginate(path, max_items=MAX_ITEMS if scope else max_items):
            if scope and item.get("scope") != scope:
                continue
            credentials = item.get("credentials") if isinstance(item.get("credentials"), dict) else {}
            assignments.append({"id": item.get("id"), "scope": item.get("scope"), "status": item.get("status"),
                                "user_name": credentials.get("userName")})
            if len(assignments) >= max_items:
                break
        return assignments

    # endregion

    # region system log

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def list_log_events(self, since: datetime, until: datetime, filter_expression: str | None = None,
                        query: str | None = None, max_items: int = 1000,
                        sort_order: str = "DESCENDING") -> list[OktaLogEvent]:
        """
        GET /api/v1/logs. until is always sent: the request is bounded, never a poll.

        :param since: naive datetimes are UTC.
        :param until: after since.
        :param filter_expression: Okta System Log filter, e.g. 'eventType eq "user.session.start"', passed as is.
        :param query: Okta "q": keywords.
        :param max_items:
        :param sort_order: DESCENDING (newest first) or ASCENDING.
        :return:
        """

        since_text, until_text = to_okta_time(since), to_okta_time(until)
        if since_text >= until_text:
            raise ValueError(f"since {since_text} must be before until {until_text}")
        if sort_order not in LOG_SORT_ORDERS:
            raise ValueError(f"sort_order must be one of {list(LOG_SORT_ORDERS)}, received: {sort_order!r}")

        params = {"since": since_text, "until": until_text, "sortOrder": sort_order}
        if filter_expression:
            params["filter"] = filter_expression
        if query:
            params["q"] = query
        return [OktaLogEvent.from_dict(item) for item in self.paginate(f"{API_PATH}/logs", params, max_items)]

    # endregion

    def check_connection(self) -> dict[str, Any]:
        """
        One GET /api/v1/groups?limit=1: the credentials work and can read groups.

        :return: {"org_url", "auth_mode", "ok": True, "scopes": the granted scopes (service_app mode only)}
        """

        payload = self._get_json(f"{API_PATH}/groups", params={"limit": 1})
        if not isinstance(payload, list):
            raise OktaAPIError("GET", f"{API_PATH}/groups", 200, "invalid_response", "a JSON list was expected")

        ret: dict[str, Any] = {"org_url": self.org_url, "auth_mode": self.auth_mode, "ok": True}
        if self.auth_mode == AUTH_MODE_SERVICE_APP:
            ret["scopes"] = list(self._granted_scopes or self.scopes)
        return ret
