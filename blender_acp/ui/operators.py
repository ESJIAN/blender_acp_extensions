"""Blender Operators for ACP session control, selection pinning, permission approval, and AST actions."""

import json
import os
from pathlib import Path
from typing import Any

from ..acp_client.presets import resolve_agent_command
from ..context.harvester import capture_viewport_png_base64
from ..context.packer import pack_prompt_with_context
from ..preferences import get_addon_preferences, parse_env_lines
from .state import get_runtime


MULTILINE_BUFFER_NAME = ".acp_prompt_buffer"


def _resolve_working_directory() -> str:
    import bpy  # type: ignore

    prefs = get_addon_preferences()
    if prefs and prefs.workspace_dir_override.strip():
        override = bpy.path.abspath(prefs.workspace_dir_override.strip())
        if os.path.isdir(override):
            return override
    if bpy.data.filepath:
        parent = str(Path(bpy.data.filepath).resolve().parent)
        if os.path.isdir(parent):
            return parent
    return os.getcwd()


def build_operator_classes() -> list[type[Any]]:
    import bpy  # type: ignore

    class ACP_OT_open_companion_window(bpy.types.Operator):
        bl_idname = "acp.open_companion_window"
        bl_label = "弹出独立宽屏会话窗"
        bl_description = "Open a freely resizable standalone desktop chat window synced live with Blender mouse selection"

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            rt.executor.bind_current_as_main_thread()
            url = rt.companion.launch_standalone_window()
            self.report({"INFO"}, f"已打开独立宽屏会话窗 ({url.split('?')[0]})")
            return {"FINISHED"}

    class ACP_OT_connect_agent(bpy.types.Operator):
        bl_idname = "acp.connect_agent"
        bl_label = "连接 CLI Agent"
        bl_description = "Launch the selected external ACP CLI agent and attach Blender's embedded MCP bridge"

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            rt.executor.bind_current_as_main_thread()
            wm_props = context.window_manager.blender_acp
            prefs = get_addon_preferences(context)

            custom_cmd = prefs.custom_acp_command if (prefs and wm_props.agent_preset == "custom") else ""
            env_raw = prefs.extra_env_vars.replace(";", "\n") if prefs else ""
            extra_env = parse_env_lines(env_raw)
            cwd = _resolve_working_directory()

            try:
                cmd = resolve_agent_command(
                    preset_id=wm_props.agent_preset,
                    custom_command=custom_cmd,
                    extra_env=extra_env,
                )
            except Exception as exc:
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}

            rt.loopback.start()
            mcp_entry = rt.loopback.build_acp_mcp_server_entry("blender-live")
            rt.session.connect(command=cmd, cwd=cwd, mcp_servers=[mcp_entry])
            return {"FINISHED"}

    class ACP_OT_disconnect_agent(bpy.types.Operator):
        bl_idname = "acp.disconnect_agent"
        bl_label = "断开连接"
        bl_description = "Disconnect and terminate the active ACP CLI subprocess"

        def execute(self, context: Any) -> set[str]:
            get_runtime().session.disconnect()
            return {"FINISHED"}

    class ACP_OT_new_session(bpy.types.Operator):
        bl_idname = "acp.new_session"
        bl_label = "新建会话"
        bl_description = "Clear chat history and open a fresh ACP session"

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            mcp_entry = rt.loopback.build_acp_mcp_server_entry("blender-live")
            rt.session.clear_conversation(mcp_servers=[mcp_entry])
            return {"FINISHED"}

    class ACP_OT_send_prompt(bpy.types.Operator):
        bl_idname = "acp.send_prompt"
        bl_label = "发送"
        bl_description = "Send prompt along with live mouse-selected Blender context to the ACP CLI agent"

        use_multiline_buffer: bpy.props.BoolProperty(default=False)

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            wm_props = context.window_manager.blender_acp

            if self.use_multiline_buffer and MULTILINE_BUFFER_NAME in bpy.data.texts:
                user_text = bpy.data.texts[MULTILINE_BUFFER_NAME].as_string().strip()
            else:
                user_text = wm_props.prompt_input.strip()

            if not user_text:
                self.report({"WARNING"}, "请输入提示词内容")
                return {"CANCELLED"}

            if rt.session.status not in ("ready", "error") or not rt.session.session_id:
                self.report({"WARNING"}, "请先点击「连接」启动外部 CLI Agent")
                return {"CANCELLED"}

            badges: list[str] = []
            payload = None
            if wm_props.include_selection:
                badges, payload = rt.harvester.harvest_badges_and_payload(detail_level="full", commit_snapshot=True)
                rt.live_badges = badges

            vp_b64 = None
            if wm_props.include_viewport:
                vp_b64 = capture_viewport_png_base64(max_size=768)
                if vp_b64:
                    badges = [*badges, "📷 已附带视口快照"]

            blocks = pack_prompt_with_context(
                user_text=user_text,
                selection_payload=payload,
                prompt_capabilities=rt.session.prompt_capabilities,
                include_selection=bool(wm_props.include_selection),
                viewport_png_b64=vp_b64,
            )

            if self.use_multiline_buffer and MULTILINE_BUFFER_NAME in bpy.data.texts:
                bpy.data.texts[MULTILINE_BUFFER_NAME].clear()
            else:
                wm_props.prompt_input = ""

            rt.session.send_prompt(user_text=user_text, content_blocks=blocks, context_badges=badges)
            return {"FINISHED"}

    class ACP_OT_multiline_prompt(bpy.types.Operator):
        bl_idname = "acp.multiline_prompt"
        bl_label = "多行提示词编辑器"
        bl_description = "Write or paste multi-line instructions via dialog or Blender Text Editor buffer"

        line_1: bpy.props.StringProperty(name="", default="")
        line_2: bpy.props.StringProperty(name="", default="")
        line_3: bpy.props.StringProperty(name="", default="")
        line_4: bpy.props.StringProperty(name="", default="")
        use_text_datablock: bpy.props.BoolProperty(
            name="直接读取 Text Editor 中的 .acp_prompt_buffer 文本块",
            default=False,
        )

        def invoke(self, context: Any, event: Any) -> set[str]:
            wm_props = context.window_manager.blender_acp
            if wm_props.prompt_input and not self.line_1:
                self.line_1 = wm_props.prompt_input
            if MULTILINE_BUFFER_NAME not in bpy.data.texts:
                txt = bpy.data.texts.new(MULTILINE_BUFFER_NAME)
                if wm_props.prompt_input:
                    txt.write(wm_props.prompt_input)
            return context.window_manager.invoke_props_dialog(self, width=480)

        def draw(self, context: Any) -> None:
            layout = self.layout
            col = layout.column(align=True)
            col.label(text="输入多行指令（或勾选读取 Text Editor 中的 .acp_prompt_buffer）：", icon="TEXT")
            col.prop(self, "line_1", placeholder="第 1 行...")
            col.prop(self, "line_2", placeholder="第 2 行...")
            col.prop(self, "line_3", placeholder="第 3 行...")
            col.prop(self, "line_4", placeholder="第 4 行...")
            layout.separator()
            layout.prop(self, "use_text_datablock")

        def execute(self, context: Any) -> set[str]:
            buf = bpy.data.texts.get(MULTILINE_BUFFER_NAME) or bpy.data.texts.new(MULTILINE_BUFFER_NAME)
            if not self.use_text_datablock:
                joined = "\n".join(ln for ln in (self.line_1, self.line_2, self.line_3, self.line_4) if ln.strip())
                buf.clear()
                buf.write(joined)
                self.line_1 = self.line_2 = self.line_3 = self.line_4 = ""
            bpy.ops.acp.send_prompt(use_multiline_buffer=True)
            return {"FINISHED"}

    class ACP_OT_cancel_turn(bpy.types.Operator):
        bl_idname = "acp.cancel_turn"
        bl_label = "停止生成"
        bl_description = "Send ACP session/cancel to interrupt the current agent turn"

        def execute(self, context: Any) -> set[str]:
            get_runtime().session.cancel_turn()
            return {"FINISHED"}

    class ACP_OT_pin_selection(bpy.types.Operator):
        bl_idname = "acp.pin_selection"
        bl_label = "锁定当前选中"
        bl_description = "Pin current mouse-selected object, mesh faces/verts, or node into the context basket"

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            badges, payload = rt.harvester.harvest_badges_and_payload(detail_level="full", commit_snapshot=True)
            focus = payload.get("focus", {})
            mode = str(focus.get("mode") or "OBJECT")
            snap_id = ""
            if "edit_mesh_selection" in focus:
                domain = "EDIT_MESH"
                snap_id = str(focus["edit_mesh_selection"].get("snapshot_id") or "")
                obj_name = (focus.get("active_object") or {}).get("name", "Mesh")
                cnts = focus["edit_mesh_selection"].get("selected_counts", {})
                label = f"{obj_name} ({cnts.get('faces', 0)}面/{cnts.get('verts', 0)}点)"
                pin_data = {
                    "active_object": focus.get("active_object"),
                    "edit_mesh_selection": focus["edit_mesh_selection"],
                }
            elif "node_editor" in focus:
                domain = "NODE_EDITOR"
                ne = focus["node_editor"]
                an = (ne.get("active_node") or {}).get("bl_idname") or ne.get("tree_name", "Nodes")
                label = f"{ne.get('tree_name')}: {an}"
                pin_data = ne
            elif focus.get("active_object"):
                domain = mode
                ao = focus["active_object"]
                label = f"{ao.get('name')} ({ao.get('type')})"
                pin_data = {
                    "active_object": ao,
                    "selected_objects": focus.get("selected_objects", []),
                }
            else:
                self.report({"WARNING"}, "当前没有可锁定的选中对象或节点")
                return {"CANCELLED"}

            rt.snapshot_store.add_pin(label=label, domain=domain, payload=pin_data, snapshot_id=snap_id)
            rt.live_badges, _ = rt.harvester.harvest_badges_and_payload(
                detail_level="compact", commit_snapshot=False, skip_outliner=True
            )
            rt.bump_ui_state()
            return {"FINISHED"}

    class ACP_OT_remove_pin(bpy.types.Operator):
        bl_idname = "acp.remove_pin"
        bl_label = "移除锁定项"

        pin_id: bpy.props.StringProperty()

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            rt.snapshot_store.remove_pin(self.pin_id)
            rt.live_badges, _ = rt.harvester.harvest_badges_and_payload(
                detail_level="compact", commit_snapshot=False, skip_outliner=True
            )
            rt.bump_ui_state()
            return {"FINISHED"}

    class ACP_OT_preview_context_json(bpy.types.Operator):
        bl_idname = "acp.preview_context_json"
        bl_label = "预览选中 JSON"
        bl_description = "Dump the exact ACP selection context JSON into Blender Text datablock 'ACP_Selection_Preview.json'"

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            _, payload = rt.harvester.harvest_badges_and_payload(detail_level="full", commit_snapshot=True)
            text_name = "ACP_Selection_Preview.json"
            txt = bpy.data.texts.get(text_name) or bpy.data.texts.new(text_name)
            txt.clear()
            txt.write(json.dumps(payload, ensure_ascii=False, indent=2))
            self.report({"INFO"}, f"已生成精确选中快照至 Text Editor -> {text_name}")
            return {"FINISHED"}

    class ACP_OT_resolve_permission(bpy.types.Operator):
        bl_idname = "acp.resolve_permission"
        bl_label = "响应权限请求"
        bl_description = "Approve or reject an ACP session/request_permission prompt"

        request_id: bpy.props.StringProperty()
        option_id: bpy.props.StringProperty()
        always_session: bpy.props.BoolProperty(default=False)

        def execute(self, context: Any) -> set[str]:
            opt = self.option_id if self.option_id else None
            get_runtime().session.resolve_permission(
                request_id=self.request_id,
                option_id=opt,
                always_session=bool(self.always_session),
            )
            return {"FINISHED"}

    class ACP_OT_toggle_fold(bpy.types.Operator):
        bl_idname = "acp.toggle_fold"
        bl_label = "展开/折叠"
        bl_description = "Expand or collapse details, thoughts, or tool call blocks"

        fold_key: bpy.props.StringProperty()
        default_open: bpy.props.BoolProperty(default=False)

        def execute(self, context: Any) -> set[str]:
            get_runtime().toggle_fold(self.fold_key, default=bool(self.default_open))
            return {"FINISHED"}

    class ACP_OT_copy_code_block(bpy.types.Operator):
        bl_idname = "acp.copy_code_block"
        bl_label = "复制代码"
        bl_description = "Copy this code block to the system clipboard"

        block_key: bpy.props.StringProperty()

        def execute(self, context: Any) -> set[str]:
            code = get_runtime().code_registry.get(self.block_key, "")
            context.window_manager.clipboard = code
            self.report({"INFO"}, "已复制代码块至剪贴板")
            return {"FINISHED"}

    class ACP_OT_run_code_block(bpy.types.Operator):
        bl_idname = "acp.run_code_block"
        bl_label = "试运行"
        bl_description = "Execute this Python/bpy snippet on Blender's main thread wrapped in an Undo checkpoint"

        block_key: bpy.props.StringProperty()

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            code = rt.code_registry.get(self.block_key, "")
            if not code.strip():
                return {"CANCELLED"}
            res, is_err = rt.loopback.dispatcher._main_execute_bpy(
                code=code,
                summary="Run Code Block",
                push_undo=True,
            )
            if is_err:
                self.report({"ERROR"}, f"执行出错: {res.get('traceback', '')[-180:]}")
                return {"CANCELLED"}
            self.report({"INFO"}, "已在主线程执行代码块（支持 Ctrl+Z 撤销）")
            return {"FINISHED"}

    class ACP_OT_undo_agent_turn(bpy.types.Operator):
        bl_idname = "acp.undo_agent_turn"
        bl_label = "撤销此轮修改"
        bl_description = "Roll back the last Blender Undo step created by the ACP agent"

        steps: bpy.props.IntProperty(default=1, min=1, max=20)

        def execute(self, context: Any) -> set[str]:
            undone = 0
            for _ in range(self.steps):
                try:
                    if bpy.ops.ed.undo.poll():
                        bpy.ops.ed.undo()
                        undone += 1
                except Exception:
                    break
            self.report({"INFO"}, f"已回退 {undone} 步 Agent 修改")
            return {"FINISHED"}

    class ACP_OT_apply_config_choice(bpy.types.Operator):
        bl_idname = "acp.apply_config_choice"
        bl_label = "切换会话选项"

        option_id: bpy.props.StringProperty()
        choice_value: bpy.props.StringProperty()

        def execute(self, context: Any) -> set[str]:
            get_runtime().session.set_config_option(self.option_id, self.choice_value)
            return {"FINISHED"}

    class ACP_OT_open_config_menu(bpy.types.Operator):
        bl_idname = "acp.open_config_menu"
        bl_label = "选择会话配置"
        bl_description = "Switch dynamic ACP session configuration (Model / Thinking Level / Mode)"

        option_id: bpy.props.StringProperty()

        def execute(self, context: Any) -> set[str]:
            rt = get_runtime()
            opt = next((o for o in rt.session.config_options if o.id == self.option_id), None)
            if opt is None:
                return {"CANCELLED"}

            def draw_popup(menu_self: Any, _ctx: Any) -> None:
                col = menu_self.layout.column(align=True)
                for ch in opt.options:
                    icon = "RADIOBUT_ON" if ch.value == opt.current_value else "RADIOBUT_OFF"
                    op = col.operator("acp.apply_config_choice", text=ch.name, icon=icon)
                    op.option_id = opt.id
                    op.choice_value = ch.value

            context.window_manager.popup_menu(draw_popup, title=opt.name, icon="PREFERENCES")
            return {"FINISHED"}

    return [
        ACP_OT_open_companion_window,
        ACP_OT_connect_agent,
        ACP_OT_disconnect_agent,
        ACP_OT_new_session,
        ACP_OT_send_prompt,
        ACP_OT_multiline_prompt,
        ACP_OT_cancel_turn,
        ACP_OT_pin_selection,
        ACP_OT_remove_pin,
        ACP_OT_preview_context_json,
        ACP_OT_resolve_permission,
        ACP_OT_toggle_fold,
        ACP_OT_copy_code_block,
        ACP_OT_run_code_block,
        ACP_OT_undo_agent_turn,
        ACP_OT_apply_config_choice,
        ACP_OT_open_config_menu,
    ]
