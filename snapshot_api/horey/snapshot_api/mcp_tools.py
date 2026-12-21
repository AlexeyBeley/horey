"""
MCP tools of horey.snapshot_api. Loaded by horey.mcp, see mcp/README.md. The tools are added in the next steps of the
snapshot refactor.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    del registry
