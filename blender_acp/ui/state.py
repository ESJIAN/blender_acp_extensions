"""Central runtime container and Blender PropertyGroup state for Blender ACP Extension."""

from typing import Any

from ..acp_client.presets import AGENT_PRESETS
from ..acp_client.session import AcpSessionManager
from ..bridge.loopback_server import LoopbackBridgeServer
from ..bridge.main_thread_queue import MainThreadExecutor
from ..context.harvester import ContextHarvester, capture_viewport_png_base64
from ..context.snapshot_store import SelectionSnapshotStore
from .companion_server import CompanionWindowServer
from .rich_blocks import RichBlockCache


class BlenderAcpRuntime:
    """Process-wide runtime coordinating ACP session, loopback MCP server, companion window, and UI caches."""

    def __init__(self) -> None:
        self.snapshot_store = SelectionSnapshotStore()
        self.harvester = ContextHarvester(self.snapshot_store)
        self.session = AcpSessionManager()
        self.executor = MainThreadExecutor(on_undo_pushed=self.session.record_undo_on_latest_assistant)

        # Shared UI toggles synced between N-Panel and Companion Large Window
        self.selected_preset: str = "antigravity"
        self.include_selection: bool = True
        self.include_viewport: bool = False
        self.preserve_interaction_mode: bool = True
        self.ui_state_revision: int = 1

        self.loopback = LoopbackBridgeServer(
            telemetry=self.session.telemetry,
            executor=self.executor,
            harvest_fn=self.harvester.harvest,
            capture_viewport_fn=capture_viewport_png_base64,
            snapshot_store=self.snapshot_store,
            preserve_mode_getter=lambda: self.preserve_interaction_mode,
        )
        self.companion = CompanionWindowServer(self)
        self.block_cache = RichBlockCache()

        # Ephemeral UI registries (avoiding Blender StringProperty truncation limits)
        self.live_badges: list[str] = ["未选中对象"]
        self.fold_states: dict[str, bool] = {}
        self.code_registry: dict[str, str] = {}
        self.last_rendered_revision: int = -1
        self.last_badge_poll_time: float = 0.0

    def bump_ui_state(self) -> None:
        self.ui_state_revision += 1

    def is_folded_open(self, key: str, default: bool = False) -> bool:
        return self.fold_states.get(key, default)

    def toggle_fold(self, key: str, default: bool = False) -> bool:
        curr = self.fold_states.get(key, default)
        self.fold_states[key] = not curr
        return self.fold_states[key]

    def shutdown(self) -> None:
        self.companion.stop()
        self.session.shutdown()
        self.loopback.stop()


_RUNTIME: BlenderAcpRuntime | None = None


def get_runtime() -> BlenderAcpRuntime:
    global _RUNTIME
    if _RUNTIME is None:
        _RUNTIME = BlenderAcpRuntime()
    return _RUNTIME


def shutdown_runtime() -> None:
    global _RUNTIME
    if _RUNTIME is not None:
        _RUNTIME.shutdown()
        _RUNTIME = None


def _sync_from_wm_props(self: Any, _context: Any) -> None:
    rt = get_runtime()
    rt.selected_preset = str(self.agent_preset)
    rt.include_selection = bool(self.include_selection)
    rt.include_viewport = bool(self.include_viewport)
    rt.preserve_interaction_mode = bool(self.preserve_interaction_mode)
    rt.bump_ui_state()


def register_ui_properties() -> type[Any]:
    import bpy  # type: ignore

    class ACP_WindowProperties(bpy.types.PropertyGroup):
        agent_preset: bpy.props.EnumProperty(
            name="CLI Agent",
            description="Select external ACP CLI agent to bring into Blender",
            items=[(pid, label, desc) for pid, label, desc in AGENT_PRESETS],
            default="antigravity",
            update=_sync_from_wm_props,
        )
        prompt_input: bpy.props.StringProperty(
            name="Prompt",
            description="Message to send to the connected ACP CLI agent (live selection context is attached automatically)",
            default="",
        )
        include_selection: bpy.props.BoolProperty(
            name="实时注入选中上下文",
            description="Automatically attach exact mouse-selected objects, Edit Mode mesh elements, and Shader/Geometry nodes",
            default=True,
            update=_sync_from_wm_props,
        )
        preserve_interaction_mode: bpy.props.BoolProperty(
            name="锁定编辑与鼠标指针模式",
            description="Prevent Agent scripts from switching you out of your current Edit/Pose/Sculpt mode, vertex/edge/face selection mode, or active tool",
            default=True,
            update=_sync_from_wm_props,
        )
        include_viewport: bpy.props.BoolProperty(
            name="附带视口图",
            description="Capture and attach a fast OpenGL 3D Viewport screenshot when the agent supports image inputs",
            default=False,
            update=_sync_from_wm_props,
        )

    bpy.utils.register_class(ACP_WindowProperties)
    bpy.types.WindowManager.blender_acp = bpy.props.PointerProperty(type=ACP_WindowProperties)
    return ACP_WindowProperties


def unregister_ui_properties(cls: type[Any] | None) -> None:
    import bpy  # type: ignore

    if hasattr(bpy.types.WindowManager, "blender_acp"):
        del bpy.types.WindowManager.blender_acp
    if cls is not None:
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
