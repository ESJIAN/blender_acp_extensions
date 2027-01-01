"""Blender ACP Extension entry point (Blender 4.2+ / 5.x Standard Extension).

Brings external ACP CLI agents (Antigravity CLI `agy acp`, Codex CLI `codex-acp`,
Claude Code `claude-code-acp`, and custom ACP tools) directly into Blender's 3D Viewport
with real-time mouse selection context injection and an embedded main-thread MCP bridge.
"""

from __future__ import annotations

import atexit
import time
from typing import Any

__version__ = "0.2.1"

from .preferences import build_preferences_class
from .ui.operators import build_operator_classes
from .ui.panels import build_panel_classes
from .ui.state import get_runtime, register_ui_properties, shutdown_runtime, unregister_ui_properties


_REGISTERED_CLASSES: list[type[Any]] = []
_WM_PROPS_CLASS: type[Any] | None = None
_ATEXIT_REGISTERED = False


def _tag_redraw_all_3d_views() -> None:
    """Redraw ONLY the N-Panel (`UI` region), leaving the 3D Viewport canvas & mouse cursor untouched."""
    try:
        import bpy  # type: ignore

        if bpy.app.background:
            return
        wm = getattr(bpy.context, "window_manager", None)
        if not wm:
            return
        for win in wm.windows:
            if not win.screen:
                continue
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    for region in area.regions:
                        if region.type == "UI":
                            region.tag_redraw()
    except Exception:
        pass


def _acp_main_thread_pump() -> float | None:
    """`bpy.app.timers` callback: drains queued MCP `bpy` calls and refreshes live selection badges."""
    rt = get_runtime()

    # 1. Execute any pending MCP tool calls on Blender's main thread
    processed = rt.executor.drain(max_items=24)

    # 2. Refresh live selection context capsules periodically (every 0.35s) without temp_override cursor side-effects
    now = time.monotonic()
    badges_changed = False
    if now - rt.last_badge_poll_time >= 0.35:
        rt.last_badge_poll_time = now
        try:
            new_badges, _ = rt.harvester.harvest_badges_and_payload(
                detail_level="compact",
                commit_snapshot=False,
                skip_outliner=True,
            )
            if new_badges != rt.live_badges:
                rt.live_badges = new_badges
                rt.bump_ui_state()
                badges_changed = True
        except Exception:
            pass

    # 3. Trigger UI redraw only when ACP stream revision, badges, or MCP executions changed
    curr_rev = rt.session.revision
    if processed > 0 or badges_changed or curr_rev != rt.last_rendered_revision:
        rt.last_rendered_revision = curr_rev
        _tag_redraw_all_3d_views()

    # Fast poll (35ms) while agent is streaming or executing tools, gentle poll (180ms) while idle
    if rt.session.status in ("busy", "connecting") or processed > 0:
        return 0.035
    return 0.18


def register() -> None:
    global _REGISTERED_CLASSES, _WM_PROPS_CLASS, _ATEXIT_REGISTERED
    import bpy  # type: ignore

    rt = get_runtime()
    rt.executor.bind_current_as_main_thread()

    prefs_cls = build_preferences_class()
    op_classes = build_operator_classes()
    panel_classes = build_panel_classes()

    _REGISTERED_CLASSES = [prefs_cls, *op_classes, *panel_classes]
    for cls in _REGISTERED_CLASSES:
        bpy.utils.register_class(cls)

    _WM_PROPS_CLASS = register_ui_properties()

    if not bpy.app.timers.is_registered(_acp_main_thread_pump):
        bpy.app.timers.register(_acp_main_thread_pump, first_interval=0.05, persistent=True)

    if not _ATEXIT_REGISTERED:
        atexit.register(shutdown_runtime)
        _ATEXIT_REGISTERED = True


def unregister() -> None:
    global _REGISTERED_CLASSES, _WM_PROPS_CLASS
    import bpy  # type: ignore

    if bpy.app.timers.is_registered(_acp_main_thread_pump):
        bpy.app.timers.unregister(_acp_main_thread_pump)

    shutdown_runtime()

    unregister_ui_properties(_WM_PROPS_CLASS)
    _WM_PROPS_CLASS = None

    for cls in reversed(_REGISTERED_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    _REGISTERED_CLASSES.clear()
