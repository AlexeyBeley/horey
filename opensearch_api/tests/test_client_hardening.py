"""
Testing the hardened OpenSearch client against a fake HTTP layer: the read-only guard (reads pass, every write is
refused before it is sent), retries with backoff on 429 / 502 / 503 / 504 honoring Retry-After, the timeout and the
deadline, typed errors without secrets, the request counters, and that the MCP tools use the read-only client.
Offline.
"""

import json
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from horey.opensearch_api import mcp_tools
from horey.opensearch_api.opensearch_api import OpensearchAPI, OpensearchAPIError, OpensearchDeadlineError, OpensearchReadOnlyError

# pylint: disable= missing-function-docstring

URL = "https://search.horey.com"


class FakeHTTP:
    """requests.get / post / put / patch / delete: answers popped per path (status, payload, headers), else 200 {}."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.answers: dict[str, list[tuple[int, Any, dict[str, str]]]] = {}
        self.delay = 0.0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "FakeHTTP":
        for method in ("get", "post", "put", "patch", "delete"):
            monkeypatch.setattr(f"horey.opensearch_api.opensearch_api.requests.{method}", lambda url, method=method, **kwargs: self.answer(method.upper(), url, kwargs))
        return self

    def answer(self, method: str, url: str, kwargs: dict[str, Any]) -> MagicMock:
        self.calls.append((method, url, kwargs))
        if self.delay:
            time.sleep(self.delay)
        path = url[len(URL) + 1:].partition("?")[0]
        queue = self.answers.get(path) or []
        status, payload, headers = queue.pop(0) if queue else (200, {}, {})
        response = MagicMock()
        response.status_code = status
        response.headers = headers
        if isinstance(payload, str):
            response.json.side_effect = ValueError("not JSON")
            response.text = payload
        else:
            response.json.return_value = payload
            response.text = json.dumps(payload)
        return response


def client(**kwargs: Any) -> OpensearchAPI:
    api = OpensearchAPI(MagicMock(server_address=URL, user="user-horey", password="password-horey"), **kwargs)
    api.slept = []  # type: ignore[attr-defined]
    api.sleep = api.slept.append  # type: ignore[attr-defined]
    return api


@pytest.fixture(name="http")
def fixture_http(monkeypatch: pytest.MonkeyPatch) -> FakeHTTP:
    return FakeHTTP().install(monkeypatch)


@pytest.mark.unit
@pytest.mark.parametrize("method, path", [
    ("GET", ""), ("GET", "_cluster/health"), ("GET", "_cluster/settings?include_defaults=true"), ("GET", "_cat/indices?format=json"),
    ("GET", "_nodes/stats/jvm"), ("GET", "_tasks"), ("GET", "_snapshot/repository-horey/_all"), ("GET", "_index_template/template-horey"),
    ("GET", "_data_stream"), ("GET", "index_horey-2026.12/_mapping"), ("GET", "index_horey-*/_settings"), ("GET", "index_horey-1/_stats"),
    ("GET", "_plugins/_ism/explain/index_horey-1"), ("GET", "_plugins/_alerting/monitors/monitor-horey"), ("GET", "_plugins/_alerting/monitors/alerts"),
    ("GET", "_plugins/_security/api/roles"), ("GET", "_plugins/_notifications/configs"), ("GET", "_dashboards/api/saved_objects/_find?type=dashboard"),
    ("POST", "index_horey-*/_search?ignore_unavailable=true"), ("POST", "_count"), ("POST", "_msearch"), ("POST", "_plugins/_alerting/monitors/_search"),
    ("POST", "_plugins/_alerting/monitors/monitor-horey/_execute?dryrun=true"), ("POST", "_search/scroll"), ("DELETE", "_search/scroll"),
])
def test_guard_lets_reads_through(http: FakeHTTP, method: str, path: str) -> None:
    client(read_only=True).send(method, path)
    assert len(http.calls) == 1


@pytest.mark.unit
@pytest.mark.parametrize("method, path", [
    ("PUT", "index_horey-1"), ("DELETE", "index_horey-1"), ("POST", "_bulk"), ("POST", "index_horey-1/_doc"), ("PATCH", "_plugins/_security/api/roles"),
    ("POST", "_plugins/_alerting/monitors/monitor-horey/_execute"), ("POST", "index_horey-1/_refresh"), ("GET", "index_horey-1/_refresh"),
    ("GET", "_flush"), ("POST", "_cluster/reroute"), ("PUT", "_cluster/settings"), ("POST", "_plugins/_ism/add/index_horey-1"),
    ("POST", "index_horey-1/_delete_by_query"), ("DELETE", "_plugins/_alerting/monitors/monitor-horey"),
])
def test_guard_refuses_writes_before_sending(http: FakeHTTP, method: str, path: str) -> None:
    with pytest.raises(OpensearchReadOnlyError, match=f"refuses {method}"):
        client(read_only=True).send(method, path)
    assert not http.calls
    client().send(method, path)  # a client that is not read-only sends it
    assert len(http.calls) == 1


@pytest.mark.unit
def test_retries_with_backoff_and_retry_after(http: FakeHTTP) -> None:
    api = client()
    http.answers["_cluster/health"] = [(503, {}, {}), (502, {}, {}), (200, {"status": "green"}, {})]
    assert api.get("_cluster/health") == {"status": "green"} and api.slept == [1.0, 2.0]  # type: ignore[attr-defined]
    http.answers["_cat/indices"] = [(429, {}, {"Retry-After": "3"}), (200, [], {})]
    assert api.get("_cat/indices") == [] and api.slept[-1] == 3.0  # type: ignore[attr-defined]
    http.answers["_nodes"] = [(503, {}, {})] * 3
    with pytest.raises(OpensearchAPIError) as error_info:
        api.get("_nodes")
    assert error_info.value.status_code == 503 and api.requests_total == 3 + 2 + 3
    http.answers["_tasks"] = [(500, {"error": "boom"}, {})]
    with pytest.raises(OpensearchAPIError, match="returned an error 500"):
        api.get("_tasks")
    assert len([call for call in http.calls if "_tasks" in call[1]]) == 1, "500 is not retried by the client"


@pytest.mark.unit
def test_timeout_and_deadline(http: FakeHTTP) -> None:
    api = client(request_timeout=30)
    now = [100.0]
    api.clock = lambda: now[0]
    api.get("_cluster/health")
    assert http.calls[-1][2]["timeout"] == 30
    api.deadline = 110.0
    api.get("_cluster/health")
    assert http.calls[-1][2]["timeout"] == 10.0, "never past the deadline"
    now[0] = 111.0
    with pytest.raises(OpensearchDeadlineError):
        api.get("_cluster/health")
    now[0] = 109.5
    http.answers["_cluster/health"] = [(503, {}, {})]
    with pytest.raises(OpensearchDeadlineError, match="no time left to retry"):
        api.get("_cluster/health")


@pytest.mark.unit
def test_typed_errors_without_secrets(http: FakeHTTP) -> None:
    http.answers["index_horey-1/_search"] = [(403, "no permissions for user-horey@horey.com: password=password-horey https://user-horey:password-horey@search.horey.com", {})]
    with pytest.raises(OpensearchAPIError) as error_info:
        client().post("index_horey-1/_search", {})
    error = error_info.value
    assert (error.status_code, error.method, error.request_path) == (403, "POST", "index_horey-1/_search")
    assert "password-horey" not in str(error) and "user-horey@horey.com" not in str(error)
    http.answers["_cluster/health"] = [(200, "<html>proxy</html>", {})]
    with pytest.raises(OpensearchAPIError, match="the answer is not JSON"):
        client().get_json("_cluster/health")
    assert client().get_json("_cat/indices", {"format": "json", "h": "index"}) == {}
    assert http.calls[-1][1] == f"{URL}/_cat/indices?format=json&h=index"


@pytest.mark.unit
def test_in_flight_counters(http: FakeHTTP) -> None:
    api = client()
    http.delay = 0.02
    threads = [threading.Thread(target=api.get, args=("_cluster/health",)) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert api.requests_total == 5 and api.requests_in_flight == 0 and 2 <= api.max_in_flight <= 5


@pytest.mark.unit
def test_mcp_tools_use_the_read_only_client(tmp_path: Path) -> None:
    (tmp_path / "opensearch_api_configuration.json").write_text(json.dumps({"server_address": URL, "user": "user-horey", "password": "password-horey"}))
    captured = {}

    class Registry:
        """The registry methods register_mcp_tools uses."""

        @staticmethod
        def cached_per_configuration(build: Any) -> Any:
            captured["build"] = build
            return build

        @staticmethod
        def tool(**_: Any) -> Any:
            return lambda function: function

        @staticmethod
        def get_configuration(configuration_class: Any, configuration_name: Any) -> Any:
            del configuration_name
            configuration = configuration_class()
            configuration.configuration_file_full_path = str(tmp_path / "opensearch_api_configuration.json")
            configuration.init_from_file()
            return configuration

    mcp_tools.register_mcp_tools(Registry())  # type: ignore[arg-type]
    api = captured["build"](None)
    assert api.read_only and api.request_timeout == mcp_tools.MCP_REQUEST_TIMEOUT_SECONDS
    with pytest.raises(OpensearchReadOnlyError):
        api.put("index_horey-1", {})
