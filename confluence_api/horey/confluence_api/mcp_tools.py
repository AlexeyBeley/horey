"""
MCP tools of horey.confluence_api. Loaded by horey.mcp, see mcp/README.md.
A page is passed as its id or its url.
"""

from pathlib import Path
from typing import TYPE_CHECKING, Any

from horey.confluence_api.confluence_api import ConfluenceAPI
from horey.confluence_api.confluence_api_configuration_policy import ConfluenceAPIConfigurationPolicy

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry


def _absolute_path(dir_path: str) -> Path:
    """
    Destination of a download.
    """

    destination = Path(dir_path).expanduser()
    if not destination.is_absolute():
        raise ValueError(f"Absolute directory path expected: {dir_path}")
    return destination


def _attachment(attachment: dict[str, Any]) -> dict[str, Any]:
    """
    Attachment summary.
    """

    return {"id": attachment.get("id"), "title": attachment.get("title"),
            "media_type": attachment.get("mediaType"), "file_size": attachment.get("fileSize"),
            "version": (attachment.get("version") or {}).get("number"),
            "created_at": attachment.get("createdAt"), "comment": attachment.get("comment")}


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def confluence_api(configuration_name: str | None) -> ConfluenceAPI:
        return ConfluenceAPI(registry.get_configuration(ConfluenceAPIConfigurationPolicy, configuration_name))

    @registry.tool(read_only=True)
    def read_page(page: str, body_format: str = "storage", max_body_chars: int = 100000,
                  configuration_name: str | None = None) -> dict[str, Any]:
        """
        Read a Confluence page: id, title, status, space id, version, url and body.
        body_format: "storage" (XHTML, default) or "atlas_doc_format" (JSON).
        The body is cut at max_body_chars, body_truncated tells whether it was.
        """
        api = confluence_api(configuration_name)
        page_src = api.get_page(ConfluenceAPI.parse_page_id(page), body_format=body_format)
        body = ((page_src.get("body") or {}).get(body_format) or {}).get("value") or ""
        links = page_src.get("_links") or {}
        return {"id": page_src.get("id"), "title": page_src.get("title"), "status": page_src.get("status"),
                "space_id": page_src.get("spaceId"), "parent_id": page_src.get("parentId"),
                "version": (page_src.get("version") or {}).get("number"),
                "url": f"{api.configuration.url}/wiki{links['webui']}" if links.get("webui") else None,
                "body_format": body_format, "body_length": len(body),
                "body_truncated": len(body) > max_body_chars, "body": body[:max_body_chars]}

    @registry.tool(read_only=True)
    def list_page_attachments(page: str, configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the attachments of a Confluence page: id, title (file name), media type, size, version, created at."""
        api = confluence_api(configuration_name)
        return [_attachment(attachment) for attachment in api.get_page_attachments(ConfluenceAPI.parse_page_id(page))]

    @registry.tool(destructive=True)
    def download_attachment(page: str, attachment_title: str, dir_path: str, file_name: str | None = None,
                            overwrite: bool = False, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Download a Confluence page attachment to a file readable by its owner only. The content is not returned.
        attachment_title: the file name, as listed by list_page_attachments.
        dir_path: absolute, on the host running the MCP server (inside the container when the server runs in docker).
        Missing directories are created. file_name: default - attachment_title.
        An existing file is replaced only with overwrite.
        """
        destination = confluence_api(configuration_name).download_attachment(
            ConfluenceAPI.parse_page_id(page), attachment_title, _absolute_path(dir_path),
            dst_file_name=file_name, overwrite=overwrite)
        return {"file_path": str(destination), "size_bytes": destination.stat().st_size}
