"""Blender 3D Viewport N-Panel rendering ACP conversation stream via lightweight AST rich blocks."""

from __future__ import annotations

from typing import Any

from ..preferences import get_addon_preferences
from .rich_blocks import (
    AlertBlock,
    AstBlock,
    CodeBlock,
    DetailsBlock,
    HeadingBlock,
    HorizontalRuleBlock,
    ListBlock,
    ParagraphBlock,
    TableBlock,
)
from .state import BlenderAcpRuntime, get_runtime
from .text_wrap import wrap_text_for_width


_ALERT_ICONS = {
    "NOTE": "INFO",
    "TIP": "LIGHT",
    "IMPORTANT": "BOOKMARKS",
    "WARNING": "ERROR",
    "CAUTION": "CANCEL",
    "QUOTE": "TEXT",
}

_TOOL_STATUS_ICONS = {
    "pending": "TIME",
    "in_progress": "SORTTIME",
    "completed": "CHECKMARK",
    "failed": "ERROR",
}


def _draw_wrapped_lines(layout: Any, text: str, region_width: int, reserve_px: int = 48) -> None:
    col = layout.column(align=True)
    col.scale_y = 0.88
    for ln in wrap_text_for_width(text, region_width_px=region_width, reserve_px=reserve_px):
        col.label(text=ln if ln else " ")


def _draw_extracted_links(layout: Any, links: list[tuple[str, str]]) -> None:
    if not links:
        return
    row = layout.row(align=True)
    for label, url in links[:4]:
        if url.startswith(("http://", "https://")):
            op = row.operator("wm.url_open", text=f"{label[:22]}", icon="URL")
            op.url = url


def _draw_ast_blocks(
    layout: Any,
    blocks: list[AstBlock],
    rt: BlenderAcpRuntime,
    region_width: int,
    depth: int = 0,
) -> None:
    reserve_base = 52 + depth * 18

    for blk in blocks:
        if isinstance(blk, HeadingBlock):
            hdr_row = layout.row(align=True)
            icon = "TRIA_RIGHT" if blk.level >= 3 else "BOOKMARKS"
            hdr_row.label(text=blk.text, icon=icon)

        elif isinstance(blk, ParagraphBlock):
            if blk.text:
                _draw_wrapped_lines(layout, blk.text, region_width, reserve_px=reserve_base)
            _draw_extracted_links(layout, blk.links)

        elif isinstance(blk, CodeBlock):
            rt.code_registry[blk.block_key] = blk.code
            cbox = layout.box()
            cbar = cbox.row(align=True)
            lang_tag = blk.language.upper()
            if not blk.is_closed:
                lang_tag += " (生成中...)"
            cbar.label(text=lang_tag, icon="SCRIPT")

            copy_op = cbar.operator("acp.copy_code_block", text="复制", icon="COPYDOWN")
            copy_op.block_key = blk.block_key

            if blk.language in ("python", "py", "bpy") and blk.is_closed:
                run_op = cbar.operator("acp.run_code_block", text="试运行", icon="PLAY")
                run_op.block_key = blk.block_key

            ccol = cbox.column(align=True)
            ccol.scale_y = 0.84
            code_lines = blk.code.splitlines() or [""]
            max_code_lines = 28
            for cl in code_lines[:max_code_lines]:
                for wrapped_cl in wrap_text_for_width(cl.expandtabs(4), region_width_px=region_width, reserve_px=reserve_base + 18):
                    ccol.label(text=wrapped_cl if wrapped_cl else " ")
            if len(code_lines) > max_code_lines:
                ccol.label(text=f"... (共 {len(code_lines)} 行，点击上方「复制」获取完整代码)")

        elif isinstance(blk, DetailsBlock):
            dbox = layout.box()
            is_open = rt.is_folded_open(blk.block_key, default=blk.default_open)
            dhead = dbox.row(align=True)
            tri = "TRIA_DOWN" if is_open else "TRIA_RIGHT"
            op = dhead.operator("acp.toggle_fold", text=blk.summary, icon=tri, emboss=False)
            op.fold_key = blk.block_key
            op.default_open = blk.default_open
            if is_open and blk.children and depth < 3:
                _draw_ast_blocks(dbox, blk.children, rt, region_width, depth=depth + 1)

        elif isinstance(blk, ListBlock):
            lcol = layout.column(align=True)
            for item in blk.items:
                indent_px = item.indent * 14
                wrapped = wrap_text_for_width(
                    item.text,
                    region_width_px=region_width,
                    reserve_px=reserve_base + 26 + indent_px,
                )
                for idx, wline in enumerate(wrapped):
                    row = lcol.row(align=True)
                    row.scale_y = 0.88
                    prefix = ("  " * item.indent) + (f"{item.bullet} " if idx == 0 else "   ")
                    row.label(text=f"{prefix}{wline}")
                _draw_extracted_links(lcol, item.links)

        elif isinstance(blk, TableBlock):
            tbox = layout.box()
            ncols = max(1, len(blk.headers))
            grid = tbox.grid_flow(row_major=True, columns=ncols, even_columns=True, even_rows=False, align=True)
            col_width = max(90, (region_width - reserve_base) // ncols)
            for h in blk.headers:
                cell = grid.column(align=True)
                cell.label(text=f"[{h}]" if h else "-")
            for r in blk.rows[:24]:
                for val in r:
                    cell = grid.column(align=True)
                    cell.scale_y = 0.86
                    for wl in wrap_text_for_width(val, region_width_px=col_width, reserve_px=12)[:3]:
                        cell.label(text=wl if wl else " ")

        elif isinstance(blk, AlertBlock):
            abox = layout.box()
            arow = abox.row(align=True)
            icon = _ALERT_ICONS.get(blk.kind, "INFO")
            arow.label(text=blk.kind if blk.kind != "QUOTE" else "引用", icon=icon)
            _draw_wrapped_lines(abox, blk.text, region_width, reserve_px=reserve_base + 14)
            _draw_extracted_links(abox, blk.links)

        elif isinstance(blk, HorizontalRuleBlock):
            layout.separator(factor=0.6)


def build_panel_classes() -> list[type[Any]]:
    import bpy  # type: ignore

    class VIEW3D_PT_blender_acp_main(bpy.types.Panel):
        bl_space_type = "VIEW_3D"
        bl_region_type = "UI"
        bl_category = "ACP"
        bl_label = "ACP Agent Assistant"

        def draw(self, context: Any) -> None:
            layout = self.layout
            rt = get_runtime()
            wm_props = context.window_manager.blender_acp
            region_width = max(240, int(getattr(context.region, "width", 320)))

            # 0. One-Click Standalone Wide Companion Window Launcher
            win_row = layout.row(align=True)
            win_row.scale_y = 1.22
            win_row.operator("acp.open_companion_window", text="弹出独立宽屏会话窗 (可自由缩放/副屏)", icon="WINDOW")

            # 1. Agent Preset & Connection Header
            top_box = layout.box()
            row = top_box.row(align=True)
            row.prop(wm_props, "agent_preset", text="")
            if rt.session.status in ("ready", "busy"):
                row.operator("acp.new_session", text="", icon="ADD")
                row.operator("acp.disconnect_agent", text="断开", icon="UNLINKED")
            elif rt.session.status == "connecting":
                row.operator("acp.disconnect_agent", text="取消", icon="PANEL_CLOSE")
            else:
                row.operator("acp.connect_agent", text="连接", icon="LINKED")

            status_row = top_box.row(align=True)
            s_icon = {
                "ready": "CHECKMARK",
                "busy": "SORTTIME",
                "connecting": "TIME",
                "error": "ERROR",
                "disconnected": "RADIOBUT_OFF",
            }.get(rt.session.status, "INFO")
            port_hint = f" · MCP:{rt.loopback.port}" if rt.loopback.port else ""
            status_row.label(text=f"{rt.session.status_detail}{port_hint}", icon=s_icon)

            if rt.session.last_error:
                err_box = top_box.box()
                _draw_wrapped_lines(err_box, f"错误: {rt.session.last_error}", region_width, reserve_px=54)

            # 2. Dynamic ACP Session Config Selectors (Model / Thinking Level / Mode)
            with rt.session._lock:
                config_opts = list(rt.session.config_options)
                pending_perms = list(rt.session.pending_permissions)
                messages = list(rt.session.messages)

            if config_opts:
                cfg_row = top_box.row(align=True)
                for opt in config_opts[:3]:
                    curr_label = next((c.name for c in opt.options if c.value == opt.current_value), opt.current_value)
                    btn = cfg_row.operator("acp.open_config_menu", text=f"{curr_label}", icon="DOWNARROW_HLT")
                    btn.option_id = opt.id

            # 3. Live Mouse Selection Context Bar + Pointer Mode Lock + Pin Basket
            ctx_box = layout.box()
            ctx_head = ctx_box.row(align=True)
            ctx_head.prop(wm_props, "include_selection", text="附带选中上下文")
            ctx_head.operator("acp.pin_selection", text="锁定", icon="PINNED")
            ctx_head.operator("acp.preview_context_json", text="", icon="TEXT")

            guard_row = ctx_box.row(align=True)
            guard_row.prop(
                wm_props,
                "preserve_interaction_mode",
                text="保护当前编辑与鼠标指针模式",
                icon="LOCKED" if wm_props.preserve_interaction_mode else "UNLOCKED",
            )

            if wm_props.include_selection:
                badge_col = ctx_box.column(align=True)
                badge_col.scale_y = 0.85
                joined_badges = "  |  ".join(rt.live_badges)
                for bline in wrap_text_for_width(joined_badges, region_width_px=region_width, reserve_px=48):
                    badge_col.label(text=bline)

                if rt.snapshot_store.pinned_items:
                    pin_col = ctx_box.column(align=True)
                    for pin in rt.snapshot_store.pinned_items:
                        prow = pin_col.row(align=True)
                        prow.label(text=f"📌 {pin.label}", icon="BOOKMARKS")
                        rm = prow.operator("acp.remove_pin", text="", icon="X", emboss=False)
                        rm.pin_id = pin.pin_id

            # 4. Inline ACP Permission Approval Cards (session/request_permission)
            for perm in pending_perms:
                pbox = layout.box()
                pbox.alert = True
                pbox.label(text=f"权限请求: {perm.title}", icon="LOCKED")
                if perm.detail:
                    _draw_wrapped_lines(pbox, perm.detail, region_width, reserve_px=56)
                prow = pbox.row(align=True)
                for opt in perm.options:
                    is_allow = "allow" in opt.kind.lower() or "allow" in opt.option_id.lower()
                    op = prow.operator(
                        "acp.resolve_permission",
                        text=opt.name,
                        icon="CHECKMARK" if is_allow else "CANCEL",
                    )
                    op.request_id = str(perm.request_id)
                    op.option_id = opt.option_id
                    op.always_session = "always" in opt.kind.lower()

            # 5. Conversation Stream (AST Block Layout)
            prefs = get_addon_preferences(context)
            max_msgs = prefs.max_visible_messages if prefs else 24
            visible_msgs = messages[-max_msgs:]

            if not visible_msgs:
                hint_box = layout.box()
                _draw_wrapped_lines(
                    hint_box,
                    "在 3D 视口或节点编辑器中鼠标选中任意物体/网格面/材质节点，直接输入需求即可作为精确上下文发送给外部 CLI。",
                    region_width,
                )
            else:
                for msg in visible_msgs:
                    mbox = layout.box()
                    if msg.role == "user":
                        uhead = mbox.row(align=True)
                        uhead.label(text="你", icon="USER")
                        if msg.context_badges:
                            sub = mbox.row(align=True)
                            sub.scale_y = 0.8
                            sub.label(text=" · ".join(msg.context_badges[:3]), icon="EYEDROPPER")
                        _draw_wrapped_lines(mbox, msg.text, region_width)
                    else:
                        ahead = mbox.row(align=True)
                        a_icon = "SORTTIME" if msg.is_streaming else "OUTLINER_OB_LIGHTPROBE"
                        ahead.label(text=rt.session.agent_name or "Agent", icon=a_icon)

                        # Collapsible Thought stream
                        if msg.thought.strip():
                            t_key = f"{msg.message_id}_thought"
                            t_open = rt.is_folded_open(t_key, default=False)
                            t_row = mbox.row(align=True)
                            t_op = t_row.operator(
                                "acp.toggle_fold",
                                text="思考过程 (点击展开)" if not t_open else "思考过程",
                                icon="TRIA_DOWN" if t_open else "TRIA_RIGHT",
                                emboss=False,
                            )
                            t_op.fold_key = t_key
                            t_op.default_open = False
                            if t_open:
                                t_inner = mbox.box()
                                _draw_wrapped_lines(t_inner, msg.thought[-1200:], region_width, reserve_px=64)

                        # Tool calls summary strip
                        for tc in msg.tool_calls:
                            tc_row = mbox.row(align=True)
                            tc_row.scale_y = 0.86
                            tc_icon = _TOOL_STATUS_ICONS.get(tc.status, "TOOL_SETTINGS")
                            tc_row.label(text=f"{tc.title} [{tc.status}]", icon=tc_icon)

                        # AST Rich Blocks rendering
                        ast_blocks = rt.block_cache.get_blocks(msg.message_id, msg.text)
                        if ast_blocks:
                            _draw_ast_blocks(mbox, ast_blocks, rt, region_width)
                        elif msg.is_streaming and not msg.tool_calls:
                            mbox.label(text="正在生成回复...", icon="TIME")

                        # Atomic Undo Action Row
                        if msg.undo_steps > 0:
                            urow = mbox.row(align=True)
                            uop = urow.operator(
                                "acp.undo_agent_turn",
                                text=f"撤销此轮修改 ({msg.undo_steps} 步)",
                                icon="LOOP_BACK",
                            )
                            uop.steps = msg.undo_steps

            # 6. Bottom Prompt Input & Send Controls
            in_box = layout.box()
            opt_row = in_box.row(align=True)
            opt_row.prop(wm_props, "include_viewport", text="附带视口截图", icon="RESTRICT_RENDER_OFF")
            opt_row.operator("acp.multiline_prompt", text="多行编辑", icon="TEXT")

            send_row = in_box.row(align=True)
            send_row.prop(wm_props, "prompt_input", text="", placeholder="针对当前选中对象提问...")
            if rt.session.status == "busy":
                send_row.operator("acp.cancel_turn", text="", icon="SNAP_FACE")
            else:
                op = send_row.operator("acp.send_prompt", text="", icon="PLAY")
                op.use_multiline_buffer = False

    return [VIEW3D_PT_blender_acp_main]
