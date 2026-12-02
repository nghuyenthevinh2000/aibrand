"""MCP server package for AIBrand brand, channel, and reel analysis."""

from backend.mcp.oauth import (
    OAUTH_STORE,
    OAuthStore,
    authorization_server_metadata,
    protected_resource_metadata,
)
from backend.mcp.server import MCPServer, ToolDef
from backend.mcp.tools import build_server, register_analysis_tools

__all__ = [
    "MCPServer",
    "OAUTH_STORE",
    "OAuthStore",
    "ToolDef",
    "authorization_server_metadata",
    "build_server",
    "protected_resource_metadata",
    "register_analysis_tools",
]
