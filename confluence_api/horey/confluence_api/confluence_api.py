"""
Confluence API

"""

import os
import re
import tempfile
from pathlib import Path

import requests
from horey.h_logger import get_logger
from horey.confluence_api.confluence_api_configuration_policy import (
    ConfluenceAPIConfigurationPolicy,
)

logger = get_logger()


class ConfluenceAPI:
    """
    Main Class.

    """

    GATEWAY_ADDRESS = "https://api.atlassian.com/ex/confluence"

    def __init__(self, configuration: ConfluenceAPIConfigurationPolicy = None):
        self.configuration = configuration
        self._cloud_id = None
        self.session = requests.Session()
        self.session.auth = (self.configuration.user, self.configuration.token)
        self.session.headers.update({"Accept": "application/json"})

    @property
    def cloud_id(self):
        """
        Fetch the site's cloudId from the {url}/_edge/tenant_info endpoint (cached).

        @return:
        """

        if self._cloud_id is None:
            response = self.session.get(f"{self.configuration.url}/_edge/tenant_info", timeout=60)
            response.raise_for_status()
            self._cloud_id = response.json()["cloudId"]
        return self._cloud_id

    @property
    def server_address(self):
        """
        Base address of all API requests: https://api.atlassian.com/ex/confluence/{cloudId}

        @return:
        """

        return f"{self.GATEWAY_ADDRESS}/{self.cloud_id}"

    def create_request(self, request: str):
        """
        Construct request.

        #request = "/wiki/api/v2/pages/{page_id}"
        @param request:
        @return:
        """

        if request.startswith("http"):
            return request

        if request.startswith("/"):
            request = request[1:]

        return f"{self.server_address}/{request}"

    def get(self, request_path, params=None):
        """
        Compose and send GET request.

        @param request_path:
        @param params:
        @return:
        """

        request = self.create_request(request_path)
        response = self.session.get(request, params=params, timeout=60)
        response.raise_for_status()
        try:
            return response.json()
        except ValueError:
            return response.text

    def get_paginated(self, request_path, params=None):
        """
        GET all pages of a v2 API collection, following _links.next.

        @param request_path: e.g. /wiki/api/v2/pages/{page_id}/attachments
        @param params:
        @return: list of results
        """

        ret = []
        while request_path:
            response = self.get(request_path, params=params)
            ret += response.get("results", [])
            # next link already contains the query string, e.g. /wiki/api/v2/...?cursor=...
            request_path = response.get("_links", {}).get("next")
            params = None
        return ret

    @staticmethod
    def parse_page_id(page):
        """
        Page id from an id or a page url, e.g. https://org-horey.atlassian.net/wiki/spaces/SPACEHOREY/pages/123/Title

        @param page:
        @return:
        """

        page = str(page).strip()
        if page.isdigit():
            return page
        match = re.search(r"/pages/(\d+)", page) or re.search(r"[?&]pageId=(\d+)", page)
        if match is None:
            raise ValueError(f"Can not find page id in '{page}'")
        return match.group(1)

    def get_page(self, page_id, body_format=None):
        """
        Get page by id.

        @param page_id:
        @param body_format: None - no body, "storage" (XHTML) or "atlas_doc_format" (JSON).
        @return:
        """

        params = {"body-format": body_format} if body_format else None
        return self.get(f"/wiki/api/v2/pages/{page_id}", params=params)

    def get_page_attachments(self, page_id):
        """
        Get all attachments of a page.

        @param page_id:
        @return:
        """

        return self.get_paginated(f"/wiki/api/v2/pages/{page_id}/attachments", params={"limit": 250})

    def get_page_attachment_by_title(self, page_id, title):
        """
        Find page attachment by its title (file name).

        @param page_id:
        @param title:
        @return:
        """

        for attachment in self.get_page_attachments(page_id):
            if attachment.get("title") == title:
                return attachment
        raise ValueError(f"Attachment '{title}' was not found in page {page_id}")

    def download_attachment(self, page_id, attachment_title, dst_dir_path, dst_file_name=None, overwrite=False):
        """
        Download a page's attachment to a local directory, to a file readable by its owner only (0600).
        The file appears only when the download is completed: a failed one leaves nothing behind.

        @param page_id: Confluence page (document) id.
        @param attachment_title: attachment file name as shown in the page.
        @param dst_dir_path: directory to save the file into, missing directories are created.
        @param dst_file_name: local file name, defaults to attachment_title.
        @param overwrite: replace an existing file.
        @return: Path of the downloaded file.
        """

        attachment = self.get_page_attachment_by_title(page_id, attachment_title)
        dst_dir_path = Path(dst_dir_path)
        dst_file_path = dst_dir_path / Path(dst_file_name or attachment["title"]).name
        if dst_file_path.is_dir():
            raise IsADirectoryError(f"{dst_file_path} is a directory")
        if dst_file_path.exists() and not overwrite:
            raise FileExistsError(f"{dst_file_path} exists, pass overwrite=True to replace it")

        request = self.create_request(
            f"/wiki/rest/api/content/{page_id}/child/attachment/{attachment['id']}/download"
        )
        logger.info(f"Downloading attachment '{attachment['title']}' of page {page_id} to {dst_file_path}")
        with self.session.get(request, stream=True, timeout=300) as response:
            response.raise_for_status()
            dst_dir_path.mkdir(parents=True, exist_ok=True)
            file_descriptor, tmp_file_path = tempfile.mkstemp(dir=dst_dir_path, prefix=f".{dst_file_path.name}.")
            try:
                with os.fdopen(file_descriptor, "wb") as file_handler:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        file_handler.write(chunk)
                os.replace(tmp_file_path, dst_file_path)
            except BaseException:
                os.unlink(tmp_file_path)
                raise

        return dst_file_path
