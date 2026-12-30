"""
Testing confluence api functionality.

"""

from unittest.mock import MagicMock

import pytest

from horey.confluence_api.confluence_api import ConfluenceAPI
from horey.confluence_api.confluence_api_configuration_policy import ConfluenceAPIConfigurationPolicy

# pylint: disable=missing-function-docstring

CLOUD_ID = "cloud-id-horey"
SITE_URL = "https://org-horey.atlassian.net"


def _response(json_data=None, content=b""):
    response = MagicMock()
    response.json.return_value = json_data
    response.iter_content.return_value = [content]
    response.__enter__.return_value = response
    return response


@pytest.fixture(name="confluence_api")
def fixture_confluence_api():
    configuration = ConfluenceAPIConfigurationPolicy()
    configuration.url = SITE_URL + "/"
    configuration.user = "user-horey@horey.com"
    configuration.token = "token-horey"
    _confluence_api = ConfluenceAPI(configuration=configuration)
    _confluence_api.session = MagicMock()
    yield _confluence_api


@pytest.mark.unit
def test_cloud_id_fetched_once(confluence_api):
    confluence_api.session.get.return_value = _response({"cloudId": CLOUD_ID})
    assert confluence_api.cloud_id == CLOUD_ID
    assert confluence_api.server_address == f"https://api.atlassian.com/ex/confluence/{CLOUD_ID}"
    confluence_api.session.get.assert_called_once_with(f"{SITE_URL}/_edge/tenant_info", timeout=60)


@pytest.mark.unit
def test_get_page_attachments_paginates(confluence_api):
    confluence_api._cloud_id = CLOUD_ID
    confluence_api.session.get.side_effect = [
        _response({"results": [{"id": "att1"}], "_links": {"next": "/wiki/api/v2/pages/1/attachments?cursor=c"}}),
        _response({"results": [{"id": "att2"}], "_links": {}}),
    ]
    assert [a["id"] for a in confluence_api.get_page_attachments("1")] == ["att1", "att2"]
    second_call_url = confluence_api.session.get.call_args_list[1].args[0]
    assert second_call_url == f"https://api.atlassian.com/ex/confluence/{CLOUD_ID}/wiki/api/v2/pages/1/attachments?cursor=c"


@pytest.mark.unit
def test_download_attachment(confluence_api, tmp_path):
    confluence_api._cloud_id = CLOUD_ID
    confluence_api.session.get.side_effect = [
        _response({"results": [{"id": "att7", "title": "file-horey.pdf"}], "_links": {}}),
        _response(content=b"data-horey"),
    ]
    file_path = confluence_api.download_attachment("1", "file-horey.pdf", tmp_path)
    assert file_path == tmp_path / "file-horey.pdf"
    assert file_path.read_bytes() == b"data-horey"
    download_url = confluence_api.session.get.call_args_list[1].args[0]
    assert download_url.endswith("/wiki/rest/api/content/1/child/attachment/att7/download")


@pytest.mark.unit
def test_download_attachment_missing(confluence_api, tmp_path):
    confluence_api._cloud_id = CLOUD_ID
    confluence_api.session.get.return_value = _response({"results": [], "_links": {}})
    with pytest.raises(ValueError):
        confluence_api.download_attachment("1", "file-horey.pdf", tmp_path)
