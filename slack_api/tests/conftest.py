"""
Fixtures of the offline horey.slack_api tests: requests.get / requests.post replaced by a fake Slack Web API and
time.sleep by a recorder. test_slack_api.py does not use them: it needs the ignore directory configuration.

"""

import json
from typing import Any

import pytest

SLACK_API_URL_PREFIX = "https://slack.com/api/"
AUTH_RESPONSE = {"ok": True, "url": "https://horey.slack.com/", "team": "team-horey", "team_id": "T0HOREY0001",
                 "user": "user-horey", "user_id": "U0HOREY0001", "bot_id": "B0HOREY0001"}
CHANNELS = [
    {"id": "C0HOREY0001", "name": "channel-horey", "is_private": False, "is_archived": False, "num_members": 3,
     "topic": {"value": "topic-horey"}, "purpose": {"value": ""}},
    {"id": "C0HOREY0002", "name": "channel-horey-private", "is_private": True, "is_archived": False},
    {"id": "C0HOREY0003", "name": "channel-horey-other", "is_private": False, "is_archived": False},
    {"id": "C0HOREY0004", "name": "channel-horey-archived", "is_private": False, "is_archived": True},
]


class FakeResponse:
    """
    The requests.Response attributes SlackAPI uses.

    """

    def __init__(self, payload: Any = None, status_code: int = 200, headers: dict[str, str] | None = None,
                 text: str | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self.text = json.dumps(payload) if text is None else text

    def json(self) -> Any:
        """
        Raises ValueError for a body which is not JSON, as requests does.

        :return:
        """

        return json.loads(self.text)


class FakeSlack:
    """
    Responses are queued per API method name ("webhook" for any URL outside the Web API): a call takes the first
    queued response, the last one stays and is repeated. A queued exception is raised. A payload is answered with
    HTTP 200.

    """

    def __init__(self) -> None:
        self.responses: dict[str, list[Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.sleeps: list[float] = []

    @staticmethod
    def response(payload: Any = None, status_code: int = 200, headers: dict[str, str] | None = None,
                 text: str | None = None) -> FakeResponse:
        """
        A response other than HTTP 200 with a JSON payload.

        :return:
        """

        return FakeResponse(payload, status_code, headers, text)

    def add(self, api_method: str, *responses: Any) -> None:
        """
        Queue responses: payloads, FakeResponses or exceptions.

        :param api_method: e.g. "conversations.history"
        :param responses:
        :return:
        """

        self.responses.setdefault(api_method, []).extend(responses)

    def add_auth(self) -> None:
        """
        auth.test answers.

        :return:
        """

        self.add("auth.test", AUTH_RESPONSE)

    def add_channels(self, channels: list[dict[str, Any]] | None = None) -> None:
        """
        users.conversations answers, one page.

        :param channels: Default: CHANNELS
        :return:
        """

        self.add("users.conversations", {"ok": True, "channels": CHANNELS if channels is None else channels,
                                         "response_metadata": {"next_cursor": ""}})

    def calls_of(self, api_method: str) -> list[dict[str, Any]]:
        """
        The recorded calls of a method.

        :param api_method:
        :return:
        """

        return [call for call in self.calls if call["api_method"] == api_method]

    def get(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
            timeout: float | None = None, **_: Any) -> FakeResponse:
        """
        requests.get

        :return:
        """

        api_method = self.api_method(url)
        self.calls.append({"http_method": "GET", "api_method": api_method, "params": dict(params or {}),
                           "headers": dict(headers or {}), "timeout": timeout})
        return self.respond(api_method)

    def post(self, url: str, data: str | None = None, headers: dict[str, str] | None = None,
             timeout: float | None = None, **_: Any) -> FakeResponse:
        """
        requests.post

        :return:
        """

        api_method = self.api_method(url)
        self.calls.append({"http_method": "POST", "api_method": api_method, "body": json.loads(data) if data else None,
                           "headers": dict(headers or {}), "timeout": timeout})
        return self.respond(api_method)

    def respond(self, api_method: str) -> FakeResponse:
        """
        The next queued response.

        :param api_method:
        :return:
        """

        queue = self.responses.get(api_method)
        if not queue:
            raise AssertionError(f"Unexpected Slack call: {api_method}")
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, BaseException):
            raise response
        return response if isinstance(response, FakeResponse) else FakeResponse(response)

    @staticmethod
    def api_method(url: str) -> str:
        """
        The Web API method of a URL.

        :param url:
        :return:
        """

        return url.removeprefix(SLACK_API_URL_PREFIX) if url.startswith(SLACK_API_URL_PREFIX) else "webhook"


@pytest.fixture(name="http")
def fixture_http(monkeypatch: pytest.MonkeyPatch) -> FakeSlack:
    """
    The fake Slack: horey.slack_api.slack_api.requests.get / .post and time.sleep patched.

    :param monkeypatch:
    :return:
    """

    fake = FakeSlack()
    monkeypatch.setattr("horey.slack_api.slack_api.requests.get", fake.get)
    monkeypatch.setattr("horey.slack_api.slack_api.requests.post", fake.post)
    monkeypatch.setattr("horey.slack_api.slack_api.time.sleep", fake.sleeps.append)
    return fake
