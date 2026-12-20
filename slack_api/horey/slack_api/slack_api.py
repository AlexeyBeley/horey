"""
Slack API: send messages with a Slack app bot token (chat.postMessage) or an incoming webhook, and read the public and
private channels the app is a member of, limited to readable_channels of the configuration.

Sending started from https://github.com/lukecyca/pyslack
"""

import dataclasses
import json
import re
import time
from collections.abc import Callable, Iterator
from typing import Any, TypedDict

import requests
from horey.h_logger import get_logger
from horey.slack_api.slack_api_configuration_policy import SlackAPIConfigurationPolicy
from horey.slack_api.slack_message import SlackMessage

logger = get_logger()

SLACK_API_URL = "https://slack.com/api"
REQUEST_TIMEOUT_SECONDS = 60
# HTTP 429: the attempts in total and the cap of each Retry-After sleep.
RATE_LIMIT_ATTEMPTS = 3
MAX_RETRY_AFTER_SECONDS = 30
# Sleeps before retrying a read that failed with a connection error, a timeout or HTTP 5xx.
# Writes are never retried on these: Slack may have posted the message already.
READ_RETRY_SLEEPS_SECONDS = (1, 2)
CHANNELS_CACHE_SECONDS = 900
# im and mpim (direct messages) are never listed nor read.
CHANNEL_TYPES = "public_channel,private_channel"
# users.conversations takes a limit under 1000.
CHANNELS_PAGE_SIZE = 999
MAX_CHANNELS = 20000
MAX_CHANNEL_PAGES = 50
HISTORY_PAGE_SIZE = 200
MAX_HISTORY_PAGES = 100
MAX_SCAN_MESSAGES = 2000
MAX_THREAD_MESSAGES = 1000
CHANNEL_ID_REGEX = re.compile(r"^[CG][A-Z0-9]{8,}$")
DIRECT_MESSAGE_ID_REGEX = re.compile(r"^D[A-Z0-9]{8,}$")
WEBHOOK_ERROR_LENGTH = 200
READING_DISABLED = ('Reading Slack is disabled: set readable_channels in the slack_api configuration, '
                    'e.g. ["channel-horey"] or ["*"]')


class SlackAPIError(Exception):
    """
    A Slack Web API or webhook call failed: Slack answered "ok": false, an HTTP error, or could not be reached.
    str() is a one line message saying what to do. It never contains the token, the request headers, the message
    body nor the webhook URL.

    """

    AUTH_ERRORS = ("invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive")
    UNREACHABLE_ERRORS = ("connection_error", "timeout")
    WRITE_METHODS = ("chat.postMessage", "webhook")
    HINTS = {
        "not_in_channel": "Invite the app to the channel (/invite @<app>).",
        "channel_not_found": "Check the channel id or name: a private channel is found only when the app is a member "
                             "of it.",
        "missing_scope": "Add the scope to the Slack app and reinstall it to the workspace.",
        "ratelimited": "Slack rate limit: retry later.",
        "is_archived": "The channel is archived: unarchive it or use another channel.",
        "channel_is_archived": "The channel is archived: unarchive it or use another channel.",
        "thread_not_found": "Check thread_ts: it must be the ts of the thread's parent message.",
        "invalid_token": "Check webhook_url in the slack_api configuration: the webhook is invalid or was revoked.",
        "no_service": "Check webhook_url in the slack_api configuration: the webhook was removed or disabled.",
        "invalid_payload": "Slack rejected the message JSON: check its blocks and attachments.",
        "invalid_url": "Check webhook_url in the slack_api configuration: it is not a valid URL.",
    }
    AUTH_HINT = ("Check bearer_token in the slack_api configuration: it must be the bot token (xoxb-...) of a Slack app "
                 "installed to the workspace.")
    WRITE_UNKNOWN_HINT = "The message may have been posted: check the channel before sending it again."
    UNREACHABLE_HINT = "Slack could not be reached or failed: retry later."

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def __init__(self, method: str, error: str, status_code: int | None = None, needed: str | None = None,
                 provided: str | None = None, retry_after: int | None = None) -> None:
        self.method = method
        self.error = error
        self.status_code = status_code
        self.needed = needed
        self.provided = provided
        self.retry_after = retry_after
        super().__init__(self.generate_message())

    def __reduce__(self) -> tuple[Any, ...]:
        return self.__class__, (self.method, self.error, self.status_code, self.needed, self.provided, self.retry_after)

    def hint(self) -> str:
        """
        What to do about the error.

        :return: "" if there is nothing specific.
        """

        if self.error in self.HINTS:
            return self.HINTS[self.error]
        if self.error in self.AUTH_ERRORS:
            return self.AUTH_HINT
        if self.error in self.UNREACHABLE_ERRORS or (self.status_code or 0) >= 500:
            return self.WRITE_UNKNOWN_HINT if self.method in self.WRITE_METHODS else self.UNREACHABLE_HINT
        return ""

    def generate_message(self) -> str:
        """
        One line: the method, the error code, its details and the hint.

        :return:
        """

        details = [f"{name}: {value}" for name, value in (("needed", self.needed), ("provided", self.provided)) if value]
        if self.retry_after is not None:
            details.append(f"retry after {self.retry_after}s")
        if self.status_code not in (None, 200, 429) and not self.error.startswith("http_"):
            details.append(f"HTTP {self.status_code}")
        message = f"Slack {self.method} failed: {self.error}" + (f" ({', '.join(details)})" if details else "") + "."
        hint = self.hint()
        return f"{message} {hint}" if hint else message


class ResolvedChannel(TypedDict):
    """
    A channel id and its name: None for a channel the app is not a member of.

    """

    id: str
    name: str | None


@dataclasses.dataclass
class HistoryScan:
    """
    Result of SlackAPI.scan_history.

    messages: the matching messages, newest first.
    scanned: the number of messages read.
    complete: the scan reached the oldest bound of the range.
    oldest_scanned_ts: ts of the last (oldest) message read, to continue below it when not complete.
    """

    messages: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    scanned: int = 0
    complete: bool = False
    oldest_scanned_ts: str | None = None


def build_permalink(workspace_url: str | None, channel_id: str, ts: str, thread_ts: str | None = None) -> str | None:
    """
    A message permalink, built locally (chat.getPermalink would cost a call per message).

    :param workspace_url: auth.test url, e.g. "https://horey.slack.com/"
    :param channel_id:
    :param ts:
    :param thread_ts: the parent ts. A reply (thread_ts != ts) links into the thread.
    :return: None without workspace_url.
    """

    if not workspace_url:
        return None
    url = workspace_url if workspace_url.endswith("/") else f"{workspace_url}/"
    ret = f"{url}archives/{channel_id}/p{ts.replace('.', '')}"
    if thread_ts and thread_ts != ts:
        ret += f"?thread_ts={thread_ts}&cid={channel_id}"
    return ret


class SlackAPI:
    """
    Slack API

    """

    def __init__(self, configuration: SlackAPIConfigurationPolicy = None):
        self.webhook_url = configuration.webhook_url
        self.bearer_token = configuration.bearer_token
        self.readable_channels: list[str] | None = getattr(configuration, "readable_channels", None)
        self._auth: dict[str, Any] | None = None
        # (time.monotonic() of the load, the member channels including the archived ones)
        self._channels_cache: tuple[float, list[dict[str, Any]]] | None = None

    # region send

    def send_message(self, message: SlackMessage) -> dict[str, Any] | bool:
        """
        Send message to slack: with the app bot token when bearer_token is configured, otherwise with the webhook.

        :param message:
        :return: {"channel": channel id, "ts": message ts} with the bot token, True with the webhook.
            Raises SlackAPIError when Slack did not accept the message.
        """

        if self.bearer_token:
            return self.send_message_app(message)
        return self.send_message_webhook(message)

    def send_message_app(self, message: SlackMessage) -> dict[str, Any]:
        """
        Send a message with chat.postMessage. Slack answers HTTP 200 to failed posts too: "ok" false raises.

        :param message:
        :return: {"channel": channel id, "ts": message ts}: pass them to get_message to confirm the delivery.
        """

        logger.info(f"Sending message using Slack APP to '{message.dst_channel}' from '{message.src_username}'")
        response = self._call("chat.postMessage", json_body=message.generate_send_request())
        ret = {"channel": response.get("channel"), "ts": response.get("ts")}
        logger.info(f"Sent message using Slack APP to channel '{ret['channel']}', ts '{ret['ts']}'")
        return ret

    def send_message_webhook(self, message: SlackMessage) -> bool:
        """
        Send message using webhook. Webhooks answer HTTP 200 "ok", and 4xx with the error in the body.
        The webhook URL is a secret: it is never logged nor raised.

        :param message:
        :return: True. Webhooks return no ts.
        """

        if not self.webhook_url:
            raise ValueError("Neither bearer_token nor webhook_url is configured: sending needs one of them")

        logger.info("Sending message using webhook")
        try:
            response = requests.post(
                self.webhook_url,
                data=message.generate_send_request(),
                headers={"Content-Type": "application/json"},
                timeout=REQUEST_TIMEOUT_SECONDS
            )
        except requests.exceptions.RequestException as error_inst:
            # from None: the requests exception text contains the webhook URL.
            raise SlackAPIError("webhook", self._request_error_code(error_inst)) from None

        if response.status_code != 200:
            error = " ".join(str(response.text or "").split())[:WEBHOOK_ERROR_LENGTH] or f"http_{response.status_code}"
            raise SlackAPIError("webhook", error, status_code=response.status_code)

        return True

    # endregion

    # region transport

    def _call(self, api_method: str, params: dict[str, Any] | None = None,
              json_body: dict[str, Any] | str | None = None) -> dict[str, Any]:
        """
        Call a Slack Web API method: every Web API call goes through here.
        A read (no json_body) is a GET with query parameters, a write is a POST with a JSON body.
        HTTP 429 is retried after Retry-After for every method: Slack did not process the request.
        Connection errors, timeouts and HTTP 5xx are retried for reads only: a write may have been processed,
        retrying chat.postMessage could post the message twice.

        :param api_method: e.g. "conversations.history"
        :param params: the query parameters of a read.
        :param json_body: the body of a write: a dict or a JSON string.
        :return: the response, its "ok" is true. Raises SlackAPIError otherwise.
        """

        if not self.bearer_token:
            raise ValueError("bearer_token is not configured: reading needs a Slack app bot token")

        retry_sleeps = list(READ_RETRY_SLEEPS_SECONDS) if json_body is None else []
        rate_limited_attempts = 0
        while True:
            try:
                response = self._send_request(api_method, params, json_body)
            except requests.exceptions.RequestException as error_inst:
                error = SlackAPIError(api_method, self._request_error_code(error_inst))
                if not retry_sleeps:
                    raise error from error_inst
                self._sleep_before_retry(error, retry_sleeps.pop(0))
                continue

            if response.status_code == 429:
                rate_limited_attempts += 1
                retry_after = self._retry_after(response)
                error = SlackAPIError(api_method, "ratelimited", status_code=429, retry_after=retry_after)
                if rate_limited_attempts >= RATE_LIMIT_ATTEMPTS:
                    raise error
                self._sleep_before_retry(error, min(retry_after, MAX_RETRY_AFTER_SECONDS))
                continue

            if response.status_code >= 500 and retry_sleeps:
                error = SlackAPIError(api_method, f"http_{response.status_code}", status_code=response.status_code)
                self._sleep_before_retry(error, retry_sleeps.pop(0))
                continue

            return self._parse_response(api_method, response)

    def _send_request(self, api_method: str, params: dict[str, Any] | None,
                      json_body: dict[str, Any] | str | None) -> requests.Response:
        """
        One HTTP request. Read methods get query parameters only: Slack ignores JSON bodies there.

        :param api_method:
        :param params:
        :param json_body:
        :return:
        """

        url = f"{SLACK_API_URL}/{api_method}"
        headers = {"Authorization": f"Bearer {self.bearer_token}"}
        if json_body is None:
            return requests.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)

        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json_body if isinstance(json_body, str) else json.dumps(json_body)
        return requests.post(url, data=data, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)

    @staticmethod
    def _request_error_code(error_inst: requests.exceptions.RequestException) -> str:
        """
        The SlackAPIError code of a request that got no response.

        :param error_inst:
        :return:
        """

        if isinstance(error_inst, requests.exceptions.Timeout):
            return "timeout"
        if isinstance(error_inst, (requests.exceptions.MissingSchema, requests.exceptions.InvalidSchema,
                                   requests.exceptions.InvalidURL)):
            return "invalid_url"
        return "connection_error"

    @staticmethod
    def _retry_after(response: requests.Response) -> int:
        """
        Seconds from the Retry-After header of a 429 response.

        :param response:
        :return: default 1
        """

        try:
            return max(0, int(float(response.headers.get("Retry-After", 1))))
        except (TypeError, ValueError, OverflowError):
            return 1

    @staticmethod
    def _sleep_before_retry(error: SlackAPIError, seconds: float) -> None:
        """
        Log and sleep before a retry.

        :param error: the failure being retried.
        :param seconds:
        :return:
        """

        logger.warning(f"Slack {error.method} failed: {error.error}, retrying in {seconds}s")
        time.sleep(seconds)

    @staticmethod
    def _parse_response(api_method: str, response: requests.Response) -> dict[str, Any]:
        """
        The JSON of a response. Slack answers HTTP 200 to failures: "ok" must be true.

        :param api_method:
        :param response:
        :return:
        """

        if response.status_code != 200:
            raise SlackAPIError(api_method, f"http_{response.status_code}", status_code=response.status_code)

        try:
            payload = response.json()
        except ValueError as error_inst:
            raise SlackAPIError(api_method, "invalid_response", status_code=response.status_code) from error_inst

        if not isinstance(payload, dict):
            raise SlackAPIError(api_method, "invalid_response", status_code=response.status_code)

        if payload.get("ok") is not True:
            raise SlackAPIError(api_method, str(payload.get("error") or "unknown_error"),
                                status_code=response.status_code,
                                needed=str(payload["needed"]) if payload.get("needed") else None,
                                provided=str(payload["provided"]) if payload.get("provided") else None)

        if payload.get("warning"):
            logger.debug(f"Slack {api_method} warning: {payload['warning']}")
        return payload

    def _iter_pages(self, api_method: str, params: dict[str, Any], items_key: str,
                    max_pages: int) -> Iterator[tuple[list[dict[str, Any]], bool]]:
        """
        Follow response_metadata.next_cursor: an empty or missing cursor means the last page.

        :param api_method:
        :param params: the first page parameters.
        :param items_key: e.g. "messages", "channels"
        :param max_pages:
        :return: per page: its items and whether more pages exist.
        """

        cursor = ""
        for _ in range(max_pages):
            response = self._call(api_method, params={**params, "cursor": cursor} if cursor else dict(params))
            cursor = (response.get("response_metadata") or {}).get("next_cursor") or ""
            yield list(response.get(items_key) or []), bool(cursor)
            if not cursor:
                return

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def _paginate(self, api_method: str, params: dict[str, Any], items_key: str, max_items: int,
                  max_pages: int) -> tuple[list[dict[str, Any]], bool]:
        """
        Collect the items of a paginated method.

        :param api_method:
        :param params: the first page parameters.
        :param items_key: e.g. "messages", "channels"
        :param max_items: stop after that many items.
        :param max_pages: stop after that many pages.
        :return: (items, complete): complete is False when it stopped before the last item.
        """

        items: list[dict[str, Any]] = []
        for page_items, has_more in self._iter_pages(api_method, params, items_key, max_pages):
            items.extend(page_items)
            if len(items) > max_items:
                return items[:max_items], False
            if not has_more:
                return items, True
            if len(items) == max_items:
                return items, False
        return items, False

    # endregion

    # region channels

    def auth_test(self) -> dict[str, Any]:
        """
        Check the bot token (auth.test). Cached: url builds the permalinks, user_id identifies the bot.

        :return: {"team", "team_id", "url", "user_id", "bot_id"}
        """

        if self._auth is None:
            response = self._call("auth.test")
            self._auth = {key: response.get(key) for key in ("team", "team_id", "url", "user_id", "bot_id")}
        return dict(self._auth)

    def permalink(self, channel_id: str, ts: str, thread_ts: str | None = None) -> str | None:
        """
        A message permalink, built locally from the auth.test workspace url.

        :param channel_id:
        :param ts:
        :param thread_ts: the parent ts of a thread reply.
        :return:
        """

        return build_permalink(self.auth_test()["url"], channel_id, ts, thread_ts)

    def list_member_channels(self, include_archived: bool = False) -> list[dict[str, Any]]:
        """
        The public and private channels the app is a member of (users.conversations): exactly the readable ones,
        a much smaller list than conversations.list in a large workspace.

        :param include_archived:
        :return: [{"id", "name", "is_private", "is_archived"}], plus num_members, topic and purpose when present.
        """

        params = {"types": CHANNEL_TYPES, "exclude_archived": "false" if include_archived else "true",
                  "limit": CHANNELS_PAGE_SIZE}
        channels, complete = self._paginate("users.conversations", params, "channels", MAX_CHANNELS, MAX_CHANNEL_PAGES)
        if not complete:
            logger.warning(f"Slack users.conversations: listed the first {len(channels)} channels only")
        return [self.channel_summary(channel) for channel in channels]

    @staticmethod
    def channel_summary(channel: dict[str, Any]) -> dict[str, Any]:
        """
        The fields of a channel object used here.

        :param channel: a users.conversations item.
        :return:
        """

        ret = {"id": channel.get("id"), "name": channel.get("name"), "is_private": bool(channel.get("is_private")),
               "is_archived": bool(channel.get("is_archived"))}
        if channel.get("num_members") is not None:
            ret["num_members"] = channel["num_members"]
        for key in ("topic", "purpose"):
            value = (channel.get(key) or {}).get("value")
            if value:
                ret[key] = value
        return ret

    def _member_channels(self, refresh: bool = False) -> tuple[list[dict[str, Any]], bool]:
        """
        The member channels, archived included, cached for CHANNELS_CACHE_SECONDS.

        :param refresh: reload even if the cache is valid.
        :return: (channels, loaded now)
        """

        cache = self._channels_cache
        if not refresh and cache is not None and time.monotonic() - cache[0] < CHANNELS_CACHE_SECONDS:
            return cache[1], False
        channels = self.list_member_channels(include_archived=True)
        self._channels_cache = (time.monotonic(), channels)
        return channels, True

    def _find_member_channel(self, match: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
        """
        A member channel from the cache, refreshing the cache once on a miss: the app may have joined it since.

        :param match:
        :return: None if the app is not a member of such a channel.
        """

        channels, loaded_now = self._member_channels()
        found = next((channel for channel in channels if match(channel)), None)
        if found is None and not loaded_now:
            channels, _ = self._member_channels(refresh=True)
            found = next((channel for channel in channels if match(channel)), None)
        return found

    def resolve_channel(self, channel: str) -> ResolvedChannel:
        """
        Resolve a channel id ("C0HOREY0001"), "#name" or "name". Names are matched case-insensitively against the
        channels the app is a member of. Membership is not required for an id: reading a channel the app is not in
        fails with not_in_channel.

        :param channel:
        :return: {"id", "name"}, the name is None for a channel the app is not a member of.
        """

        value = str(channel).strip().removeprefix("#").strip()
        if DIRECT_MESSAGE_ID_REGEX.fullmatch(value):
            raise ValueError(f"Channel {channel!r} is a direct message: only public and private channels can be read")

        if CHANNEL_ID_REGEX.fullmatch(value):
            found = self._find_member_channel(lambda item: item["id"] == value)
            return {"id": value, "name": found["name"] if found else None}

        if not value:
            raise ValueError("channel is empty: pass a channel id (e.g. C0HOREY0001) or name (e.g. #channel-horey)")

        name = value.lower()
        found = self._find_member_channel(lambda item: str(item["name"]).lower() == name)
        if found is None:
            raise ValueError(f"Channel {channel!r} not found among the channels the Slack app is a member of. "
                             f"Invite the app to it, or pass the channel id.")
        return {"id": found["id"], "name": found["name"]}

    # endregion

    # region readable_channels

    def _readable_channels(self) -> list[str]:
        """
        readable_channels of the configuration.

        :return: a copy. Raises ValueError when reading is disabled (not configured).
        """

        readable_channels = self.readable_channels
        if readable_channels is None:
            raise ValueError(READING_DISABLED)
        return list(readable_channels)

    @staticmethod
    def _is_allowed(readable_channels: list[str], channel_id: str, channel_name: str | None) -> bool:
        """
        The rule of readable_channels: the channel id, or its name (case-insensitive), is listed.
        "*" allows the channels the app is a member of: those have a name.

        :param readable_channels:
        :param channel_id:
        :param channel_name: None for a channel the app is not a member of.
        :return:
        """

        if channel_id in readable_channels:
            return True
        if channel_name is None:
            return False
        return "*" in readable_channels or channel_name.lower() in {entry.lower() for entry in readable_channels}

    def _check_allowed(self, channel_id: str, channel_name: str | None) -> None:
        """
        Raise unless readable_channels allows the channel.

        :param channel_id:
        :param channel_name: None for a channel the app is not a member of.
        :return:
        """

        readable_channels = self._readable_channels()
        if self._is_allowed(readable_channels, channel_id, channel_name):
            return
        if "*" in readable_channels:
            raise ValueError(f"Channel {channel_id} is not a public or private channel the Slack app is a member of. "
                             f"Invite the app to it (/invite @<app>).")
        raise ValueError(f"Channel {channel_name or channel_id} is not in readable_channels of this configuration")

    def check_channel_readable(self, channel_id: str, channel_name: str | None = None) -> None:
        """
        Enforce readable_channels: every read method calls it. Raises ValueError when reading is disabled
        (readable_channels not configured) or the channel is not allowed.

        :param channel_id:
        :param channel_name: as resolve_channel returned it. Default: looked up in the member channels.
        :return:
        """

        readable_channels = self._readable_channels()
        if channel_name is None and channel_id not in readable_channels:
            found = self._find_member_channel(lambda item: item["id"] == channel_id)
            channel_name = found["name"] if found else None
        self._check_allowed(channel_id, channel_name)

    def resolve_readable_channel(self, channel: str) -> ResolvedChannel:
        """
        resolve_channel, then check_channel_readable. Fails before any API call when reading is disabled.

        :param channel: an id, "#name" or "name".
        :return: {"id", "name"}
        """

        self._readable_channels()
        resolved = self.resolve_channel(channel)
        self._check_allowed(resolved["id"], resolved["name"])
        return resolved

    def list_readable_channels(self, include_archived: bool = False) -> list[dict[str, Any]]:
        """
        The member channels readable_channels allows. Reloads the channel cache.

        :param include_archived:
        :return: list_member_channels items.
        """

        readable_channels = self._readable_channels()
        channels, _ = self._member_channels(refresh=True)
        return [channel for channel in channels
                if (include_archived or not channel["is_archived"])
                and self._is_allowed(readable_channels, channel["id"], channel["name"])]

    # endregion

    # region read

    @staticmethod
    def _history_params(channel_id: str, oldest: str | None, latest: str | None, limit: int) -> dict[str, Any]:
        """
        conversations.history parameters. The bounds are inclusive.

        :param channel_id:
        :param oldest: ts
        :param latest: ts
        :param limit: per page.
        :return:
        """

        params: dict[str, Any] = {"channel": channel_id, "inclusive": "true", "limit": limit}
        if oldest is not None:
            params["oldest"] = oldest
        if latest is not None:
            params["latest"] = latest
        return params

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def get_history(self, channel_id: str, oldest: str | None = None, latest: str | None = None,
                    limit_per_page: int = HISTORY_PAGE_SIZE, max_messages: int = MAX_SCAN_MESSAGES,
                    max_pages: int = MAX_HISTORY_PAGES) -> tuple[list[dict[str, Any]], bool]:
        """
        Channel messages (conversations.history), newest first. Thread replies are not included.

        :param channel_id:
        :param oldest: ts, inclusive.
        :param latest: ts, inclusive.
        :param limit_per_page:
        :param max_messages:
        :param max_pages:
        :return: (messages, complete)
        """

        self.check_channel_readable(channel_id)
        return self._paginate("conversations.history", self._history_params(channel_id, oldest, latest, limit_per_page),
                              "messages", max_messages, max_pages)

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def scan_history(self, channel_id: str, oldest: str | None, latest: str | None,
                     match: Callable[[dict[str, Any]], bool], limit: int,
                     max_scan: int = MAX_SCAN_MESSAGES) -> HistoryScan:
        """
        Page through the channel history newest first, collecting the messages match accepts.
        Stops after limit matches or max_scan messages read, without fetching the pages it does not need.

        :param channel_id:
        :param oldest: ts, inclusive.
        :param latest: ts, inclusive.
        :param match: e.g. a text filter.
        :param limit: matches at most.
        :param max_scan: messages read at most.
        :return:
        """

        self.check_channel_readable(channel_id)
        scan = HistoryScan()
        params = self._history_params(channel_id, oldest, latest, min(HISTORY_PAGE_SIZE, max_scan))
        for page, has_more in self._iter_pages("conversations.history", params, "messages", MAX_HISTORY_PAGES):
            for position, message in enumerate(page):
                scan.scanned += 1
                scan.oldest_scanned_ts = message.get("ts")
                if match(message):
                    scan.messages.append(message)
                if len(scan.messages) >= limit or scan.scanned >= max_scan:
                    scan.complete = not has_more and position == len(page) - 1
                    return scan
            if not has_more:
                scan.complete = True
                return scan
        return scan

    def get_replies(self, channel_id: str, thread_ts: str,
                    max_messages: int = MAX_THREAD_MESSAGES) -> tuple[list[dict[str, Any]], bool]:
        """
        A thread (conversations.replies): the parent message first, then the replies oldest first.

        :param channel_id:
        :param thread_ts: the parent message ts.
        :param max_messages: the parent included.
        :return: (messages, complete)
        """

        self.check_channel_readable(channel_id)
        params = {"channel": channel_id, "ts": thread_ts, "limit": min(HISTORY_PAGE_SIZE, max_messages)}
        messages, complete = self._paginate("conversations.replies", params, "messages", max_messages,
                                            MAX_HISTORY_PAGES)
        # Every page may start with the parent again.
        seen: set[Any] = set()
        unique = []
        for message in messages:
            if message.get("ts") not in seen:
                seen.add(message.get("ts"))
                unique.append(message)
        return unique, complete

    def get_message(self, channel_id: str, ts: str) -> dict[str, Any] | None:
        """
        One channel message by its ts. Thread replies are not in the channel history: read them with get_replies.

        :param channel_id:
        :param ts:
        :return: None if not found.
        """

        self.check_channel_readable(channel_id)
        response = self._call("conversations.history", params={"channel": channel_id, "oldest": ts, "latest": ts,
                                                                "inclusive": "true", "limit": 1})
        return next((message for message in response.get("messages") or [] if message.get("ts") == ts), None)

    # endregion
