"""Pure-stdlib Agent Client Protocol (ACP v1) client engine for Blender."""

from .presets import AGENT_PRESETS, ResolvedAgentCommand, resolve_agent_command
from .schema import (
    ChatMessage,
    ConfigChoice,
    ConfigOption,
    PendingPermission,
    PermissionOption,
    ToolCallItem,
    make_embedded_resource_block,
    make_image_block,
    make_resource_link_block,
    make_text_block,
)
from .session import AcpSessionManager

__all__ = [
    "AGENT_PRESETS",
    "AcpSessionManager",
    "ChatMessage",
    "ConfigChoice",
    "ConfigOption",
    "PendingPermission",
    "PermissionOption",
    "ResolvedAgentCommand",
    "ToolCallItem",
    "make_embedded_resource_block",
    "make_image_block",
    "make_resource_link_block",
    "make_text_block",
    "resolve_agent_command",
]
