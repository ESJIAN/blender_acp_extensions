"""Blender Extension Preferences for configuring external ACP CLI commands and environment."""

from typing import Any

from .acp_client.presets import AGENT_PRESETS


def parse_env_lines(raw: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        if k:
            env[k] = v.strip()
    return env


def get_addon_preferences(context: Any = None) -> Any | None:
    try:
        import bpy  # type: ignore

        ctx = context or bpy.context
        prefs = ctx.preferences.addons.get(__package__ or "blender_acp")
        return prefs.preferences if prefs else None
    except Exception:
        return None


def build_preferences_class() -> type[Any]:
    import bpy  # type: ignore

    class BlenderAcpPreferences(bpy.types.AddonPreferences):
        bl_idname = __package__ or "blender_acp"

        default_preset: bpy.props.EnumProperty(
            name="默认 CLI Agent",
            items=[(pid, label, desc) for pid, label, desc in AGENT_PRESETS],
            default="antigravity",
        )
        custom_acp_command: bpy.props.StringProperty(
            name="自定义 ACP 命令",
            description="Custom command line for launching an ACP stdio server (used when preset is 'Custom' or as override)",
            default="",
        )
        extra_env_vars: bpy.props.StringProperty(
            name="附加环境变量 (KEY=VALUE)",
            description="Optional KEY=VALUE pairs separated by semicolons or newlines passed to the CLI subprocess",
            default="",
        )
        workspace_dir_override: bpy.props.StringProperty(
            name="默认工作目录覆盖",
            description="Working directory (`cwd`) for unsaved .blend files; defaults to user home or project directory",
            subtype="DIR_PATH",
            default="",
        )
        max_visible_messages: bpy.props.IntProperty(
            name="面板最多渲染消息条数",
            default=24,
            min=4,
            max=100,
        )

        def draw(self, context: Any) -> None:
            layout = self.layout
            col = layout.column(align=False)
            col.prop(self, "default_preset")
            col.prop(self, "custom_acp_command", placeholder="例如: agy acp 或 npx -y @zed-industries/codex-acp")
            col.prop(self, "workspace_dir_override")
            col.prop(self, "extra_env_vars", placeholder="例如: ANTHROPIC_API_KEY=sk-... ")
            col.prop(self, "max_visible_messages")

    return BlenderAcpPreferences
