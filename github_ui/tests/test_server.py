"""
Server tests: TestClient with a monitor built on FakeGithubClient.
"""

# pylint: disable=missing-function-docstring

import re
from unittest import mock

import pytest

from horey.github_ui import server

from .conftest import make_run

ITEM = {"repo": "repo-horey", "workflow_file": "build.yml", "description": "component_horey", "branch": "main"}


def add(client, auth, *items):
    response = client.post("/api/items", headers=auth, json={"items": list(items)})
    assert response.status_code == 200, response.text
    return response.json()["items"]


@pytest.mark.unit
def test_health_check(client):
    assert client.get("/health-check").text == "ok"


@pytest.mark.unit
def test_add_single_and_list(client, auth):
    response = client.post("/api/items", headers=auth, json={**ITEM, "since": "2026-01-01T00:00:00"})
    assert response.status_code == 200
    item_id = response.json()["items"][0]["item_id"]
    assert response.json()["items"][0]["created"] is True
    assert add(client, auth, ITEM) == [{"item_id": item_id, "created": False}]
    listed = client.get("/api/items").json()
    assert listed == [{"item_id": item_id, **ITEM, "event": None, "title_contains": None,
                       "since": "2026-01-01T00:00:00Z"}]


@pytest.mark.unit
def test_add_all_or_nothing(client, auth):
    response = client.post("/api/items", headers=auth, json={"items": [ITEM, {**ITEM, "repo": "bad repo"}]})
    assert response.status_code == 422
    assert response.json()["error"] == "invalid_input"
    assert "items[1]" in response.json()["detail"]
    assert client.get("/api/items").json() == []


@pytest.mark.unit
@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"items": []}', b'{"items": "x"}', b""])
def test_add_invalid_bodies(client, auth, body):
    response = client.post("/api/items", headers={**auth, "Content-Type": "application/json"}, content=body)
    assert response.status_code == 422
    assert set(response.json()) == {"error", "detail"}


@pytest.mark.unit
def test_add_max_items_409(client, auth, configuration):
    configuration.max_items = 1
    add(client, auth, ITEM)
    response = client.post("/api/items", headers=auth, json={**ITEM, "branch": "develop"})
    assert response.status_code == 409
    assert response.json()["error"] == "too_many_items"


@pytest.mark.unit
def test_patch(client, auth):
    item_id = add(client, auth, ITEM)[0]["item_id"]
    response = client.patch(f"/api/items/{item_id}", headers=auth,
                            json={"description": "new_horey", "since": "2026-02-01T00:00:00Z"})
    assert response.status_code == 200
    assert response.json()["description"] == "new_horey"
    assert response.json()["since"] == "2026-02-01T00:00:00Z"
    response = client.patch(f"/api/items/{item_id}", headers=auth, json={"since": None})
    assert response.json()["since"] is None
    assert client.patch(f"/api/items/{item_id}", headers=auth, json={"repo": "x"}).status_code == 422
    assert client.patch(f"/api/items/{item_id}", headers=auth, json={"description": ""}).status_code == 422
    assert client.patch(f"/api/items/{item_id}", headers=auth, json={"since": "bad"}).status_code == 422
    response = client.patch("/api/items/missing", headers=auth, json={"description": "x"})
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


@pytest.mark.unit
def test_delete(client, auth):
    item_id = add(client, auth, ITEM, {**ITEM, "branch": "develop"})[0]["item_id"]
    assert client.delete(f"/api/items/{item_id}", headers=auth).json() == {"removed": True}
    assert client.delete(f"/api/items/{item_id}", headers=auth).json() == {"removed": False}
    assert client.delete("/api/items", headers=auth).json() == {"removed": 1}


@pytest.mark.unit
def test_put_since(client, auth, monitor):
    response = client.put("/api/since", headers=auth, json={"since": "2026-01-01T02:00:00+02:00"})
    assert response.json() == {"since": "2026-01-01T00:00:00Z"}
    assert monitor.get_since().isoformat() == "2026-01-01T00:00:00+00:00"
    assert client.put("/api/since", headers=auth, json={"since": "bad"}).status_code == 422
    assert client.put("/api/since", headers=auth, json={}).status_code == 422


@pytest.mark.unit
def test_refresh_202(client, auth, monitor):
    with mock.patch.object(monitor, "refresh_now") as refresh_now:
        assert client.post("/api/refresh", headers=auth).status_code == 202
    refresh_now.assert_called_once_with()


@pytest.mark.unit
def test_get_mutation_routes_405(client):
    response = client.get("/api/since")
    assert response.status_code == 405
    assert response.json()["error"] == "method_not_allowed"
    assert client.get("/api/refresh").status_code == 405


@pytest.mark.unit
def test_unknown_path_404(client):
    response = client.get("/api/unknown")
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


@pytest.mark.unit
@pytest.mark.parametrize("path", ["/api/fragment", "/api/state"])
def test_etag_and_304(client, auth, monitor, github_client, path):
    first = client.get(path)
    assert first.status_code == 200
    etag = first.headers["ETag"]
    assert first.headers["X-Generated-At"]
    second = client.get(path, headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["X-Generated-At"]

    github_client.runs[("repo-horey", "build.yml")] = [make_run(1, status="in_progress", conclusion=None)]
    add(client, auth, ITEM)
    monitor.refresh_once()
    third = client.get(path, headers={"If-None-Match": etag})
    assert third.status_code == 200
    assert third.headers["ETag"] != etag


@pytest.mark.unit
def test_fragment_content(client, auth, monitor, github_client):
    github_client.runs[("repo-horey", "build.yml")] = [make_run(1, status="in_progress", conclusion=None)]
    add(client, auth, ITEM)
    monitor.refresh_once()
    html = client.get("/api/fragment").text
    assert 'id="overall"' in html and "Running" in html
    assert "component_horey" in html and "run #1" in html
    summary = client.get("/api/summary").json()
    assert summary["problems"][0]["status"] == "running"


@pytest.mark.unit
def test_page(client, configuration):
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    for element_id in ("content", "banner"):
        assert f'id="{element_id}"' in html
    assert "/api/fragment" in html
    assert "__PAGE_POLL_SECONDS__" not in html
    assert f'Number("{configuration.page_poll_seconds}")' in html
    assert not re.search(r'(src|href)\s*=\s*["\']?https?://', html, re.IGNORECASE)
    assert "@import" not in html
    assert configuration.control_token not in html


@pytest.mark.unit
def test_main_missing_variables_exits_2(monkeypatch):
    for name in ("GITHUB_UI_GITHUB_OWNER", "GITHUB_UI_GITHUB_PAT", "GITHUB_UI_CONTROL_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_UI_GITHUB_OWNER", "org-horey")
    with mock.patch.object(server.uvicorn, "run") as run, mock.patch.object(server.logger, "error") as error:
        with pytest.raises(SystemExit) as exit_info:
            server.main()
    assert exit_info.value.code == 2
    run.assert_not_called()
    message = error.call_args.args[0]
    assert "GITHUB_UI_GITHUB_PAT" in message and "GITHUB_UI_CONTROL_TOKEN" in message


@pytest.mark.unit
def test_main_invalid_value_exits_2(monkeypatch):
    monkeypatch.setenv("GITHUB_UI_GITHUB_OWNER", "org-horey")
    monkeypatch.setenv("GITHUB_UI_GITHUB_PAT", "pat-horey")
    monkeypatch.setenv("GITHUB_UI_CONTROL_TOKEN", "short")
    with mock.patch.object(server.uvicorn, "run") as run:
        with pytest.raises(SystemExit) as exit_info:
            server.main()
    assert exit_info.value.code == 2
    run.assert_not_called()


@pytest.mark.unit
def test_main_starts_and_stops_monitor(monkeypatch):
    monkeypatch.setenv("GITHUB_UI_GITHUB_OWNER", "org-horey")
    monkeypatch.setenv("GITHUB_UI_GITHUB_PAT", "pat-horey")
    monkeypatch.setenv("GITHUB_UI_CONTROL_TOKEN", "control-token-horey-0000")
    with mock.patch.object(server.uvicorn, "run") as run, \
            mock.patch.object(server, "GithubUIMonitor") as monitor_class:
        server.main()
    run.assert_called_once()
    assert run.call_args.kwargs["port"] == 8080
    monitor_class.return_value.start.assert_called_once()
    monitor_class.return_value.stop.assert_called_once()
