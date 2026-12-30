"""
Security tests: Host check, token, CORS, body type and size.
"""

# pylint: disable=missing-function-docstring

import pytest

from horey.github_ui.security import host_allowed, host_name, token_valid

from .conftest import CONTROL_TOKEN

ITEM = {"repo": "repo-horey", "workflow_file": "build.yml", "description": "component_horey"}


@pytest.mark.unit
def test_host_name_parsing():
    assert host_name("LocalHost:8080") == "localhost"
    assert host_name("127.0.0.1") == "127.0.0.1"
    assert host_name("[::1]:8080") == "::1"
    assert host_name(None) is None
    assert host_allowed("127.0.0.1:9999", ["127.0.0.1"])
    assert not host_allowed("horey.com", ["127.0.0.1", "localhost"])


@pytest.mark.unit
def test_token_valid():
    assert token_valid(CONTROL_TOKEN, CONTROL_TOKEN)
    assert not token_valid("wrong", CONTROL_TOKEN)
    assert not token_valid(None, CONTROL_TOKEN)
    assert not token_valid("", "")


@pytest.mark.unit
@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8080", "localhost", "localhost:1234"])
def test_allowed_host_passes(client, host):
    assert client.get("/api/summary", headers={"Host": host}).status_code == 200


@pytest.mark.unit
def test_other_host_forbidden(client):
    response = client.get("/api/summary", headers={"Host": "horey.com"})
    assert response.status_code == 403
    assert response.json() == {"error": "forbidden_host", "detail": "Host header is not allowed"}
    assert client.get("/", headers={"Host": "horey.com:8080"}).status_code == 403


@pytest.mark.unit
def test_health_check_exempt(client):
    response = client.get("/health-check", headers={"Host": "horey.com"})
    assert response.status_code == 200
    assert response.text == "ok"


@pytest.mark.unit
@pytest.mark.parametrize("method, path", [("POST", "/api/items"), ("PATCH", "/api/items/abc"),
                                          ("PUT", "/api/since"), ("DELETE", "/api/items/abc"),
                                          ("DELETE", "/api/items"), ("POST", "/api/refresh")])
@pytest.mark.parametrize("token", [None, "wrong-token-horey-000"])
def test_mutations_need_token(client, method, path, token):
    headers = {"X-GitHub-UI-Token": token} if token else {}
    response = client.request(method, path, headers=headers, json={})
    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"
    assert CONTROL_TOKEN not in response.text


@pytest.mark.unit
def test_correct_token_passes(client, auth):
    assert client.post("/api/items", headers=auth, json=ITEM).status_code == 200
    assert client.delete("/api/items", headers=auth).status_code == 200


@pytest.mark.unit
def test_get_needs_no_token(client):
    for path in ("/", "/api/fragment", "/api/state", "/api/summary", "/api/items"):
        assert client.get(path).status_code == 200


@pytest.mark.unit
def test_no_cors_headers(client, auth):
    origin = {"Origin": "https://horey.com"}
    responses = [client.get("/api/summary", headers=origin), client.get("/", headers=origin),
                 client.options("/api/items", headers={**origin, "Access-Control-Request-Method": "POST",
                                                       "Access-Control-Request-Headers": "x-github-ui-token"}),
                 client.post("/api/items", headers={**auth, **origin}, json=ITEM)]
    for response in responses:
        assert not any(name.lower().startswith("access-control-") for name in response.headers)
    assert responses[2].status_code == 405


@pytest.mark.unit
def test_non_json_body_415(client, auth):
    response = client.post("/api/items", headers={**auth, "Content-Type": "text/plain"}, content=b"repo=repo-horey")
    assert response.status_code == 415
    assert response.json()["error"] == "unsupported_media_type"


@pytest.mark.unit
def test_body_too_large_413(client, auth):
    body = b'{"description": "' + b"x" * (256 * 1024) + b'"}'
    response = client.post("/api/items", headers={**auth, "Content-Type": "application/json"}, content=body)
    assert response.status_code == 413
    assert response.json()["error"] == "payload_too_large"


@pytest.mark.unit
def test_chunked_body_too_large_413(client, auth):
    def chunks():
        for _ in range(300):
            yield b"x" * 1024

    response = client.post("/api/items", headers={**auth, "Content-Type": "application/json"}, content=chunks())
    assert response.status_code == 413
