"""
Unit tests of GithubAPI.get_conditional, with a mocked requests.get (no network).

"""

import json
from unittest import mock

import pytest
import requests

from horey.github_api.github_api import GithubAPI, GithubAPIConfigurationPolicy

# pylint: disable=missing-function-docstring


def make_api():
    configuration = GithubAPIConfigurationPolicy()
    configuration.owner = "org-horey"
    configuration.pat = "pat-horey"
    return GithubAPI(configuration=configuration)


def make_response(status_code, json_body=None, headers=None):
    response = requests.Response()
    response.status_code = status_code
    response.headers.update(headers or {})
    content = json.dumps(json_body).encode() if json_body is not None else b""
    response._content = content  # pylint: disable=protected-access
    return response


@pytest.mark.unit
def test_get_conditional_sends_if_none_match_and_returns_headers():
    api = make_api()
    response = make_response(200, {"total_count": 0}, {"ETag": '"etag-new"', "X-RateLimit-Remaining": "4999"})
    with mock.patch("horey.github_api.github_api.requests.get", return_value=response) as get:
        status, etag, body, headers = api.get_conditional("/repos/org-horey/repo-horey/actions/runs",
                                                          params={"per_page": 100}, etag='"etag-old"', timeout=5)
    kwargs = get.call_args.kwargs
    assert kwargs["headers"]["If-None-Match"] == '"etag-old"'
    assert kwargs["headers"]["Authorization"] == "Bearer pat-horey"
    assert kwargs["timeout"] == 5
    assert kwargs["params"] == {"per_page": 100}
    assert status == 200
    assert etag == '"etag-new"'
    assert body == {"total_count": 0}
    assert headers["X-RateLimit-Remaining"] == "4999"


@pytest.mark.unit
def test_get_conditional_no_etag_no_header():
    api = make_api()
    response = make_response(200, {}, {})
    with mock.patch("horey.github_api.github_api.requests.get", return_value=response) as get:
        api.get_conditional("/repos/org-horey/repo-horey/actions/runs")
    assert "If-None-Match" not in get.call_args.kwargs["headers"]


@pytest.mark.unit
def test_get_conditional_304_body_none():
    api = make_api()
    response = make_response(304, None, {"X-RateLimit-Limit": "5000"})
    with mock.patch("horey.github_api.github_api.requests.get", return_value=response):
        status, etag, body, headers = api.get_conditional("/x", etag='"etag-old"')
    assert status == 304
    assert body is None
    assert etag == '"etag-old"'
    assert headers["X-RateLimit-Limit"] == "5000"


@pytest.mark.unit
def test_get_conditional_raises_on_500():
    api = make_api()
    response = make_response(500, {"message": "error"}, {})
    with mock.patch("horey.github_api.github_api.requests.get", return_value=response):
        with pytest.raises(requests.HTTPError):
            api.get_conditional("/x")
