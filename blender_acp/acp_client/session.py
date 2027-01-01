"""Thread-safe ACP Session Manager bridging Blender's UI main thread and background asyncio I/O."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from typing import Any
from uuid import uuid4

from .. import __version__
from ..telemetry import UsageTelemetry
from .presets import ResolvedAgentCommand
from .schema import (
    ACP_PROTOCOL_VERSION,
    ChatMessage,
    ConfigOption,
    PendingPermission,
    PermissionOption,
    ToolCallItem,
    parse_config_options_from_session,
)
from .transport import JsonRpcError, JsonRpcStdioTransport


BLENDER_SYSTEM_PROMPT_HINT = (
    "You are operating inside a live Blender session via the Blender ACP Extension. "
    "Use the `blender-live` MCP server tools (`execute_bpy`, `get_selection_context`, `inspect_scene`, "
    "`inspect_datablock`, `capture_viewport`) to inspect and modify the 3D scene safely on Blender's main thread. "
    "Always look up Shader/Geometry nodes by `bl_idname` or `type` rather than localized display labels. "
    "Prefer `with acp_ctx.edit_bmesh() as (bm, sel):` and low-level `bpy.data`/`bmesh` APIs over `bpy.ops` mode switches "
    "so you do not disrupt the user's active viewport mode, mesh select mode (VERT/EDGE/FACE), or mouse tool."
)


class AcpSessionManager:
    """Manages an ACP subprocess, session state, streaming messages, and permission futures on a background loop."""

    def __init__(self, client_version: str = __version__) -> None:
        self.telemetry = UsageTelemetry()
        self.client_version = client_version
        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._loop_ready = threading.Event()

        self._transport: JsonRpcStdioTransport | None = None
        self._permission_futures: dict[str | int, asyncio.Future[str | None]] = {}
        self._active_prompt_task: asyncio.Task[None] | None = None

        # Observable UI State (protected by self._lock)
        self.revision: int = 0
        self.status: str = "disconnected"  # disconnected | connecting | ready | busy | error
        self.status_detail: str = "未连接"
        self.last_error: str = ""
        self.agent_name: str = ""
        self.agent_version: str = ""
        self.session_id: str = ""
        self.cwd: str = ""
        self.prompt_capabilities: dict[str, Any] = {}
        self.mcp_capabilities: dict[str, Any] = {}
        self.agent_meta: dict[str, Any] = {}
        self.config_options: list[ConfigOption] = []
        self.messages: list[ChatMessage] = []
        self.pending_permissions: list[PendingPermission] = []
        self.auto_approve_session: bool = False

    def _bump(self) -> None:
        self.revision += 1

    def ensure_loop_started(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            self._loop_ready.clear()
            self._thread = threading.Thread(target=self._run_loop_thread, name="BlenderACP-AsyncLoop", daemon=True)
            self._thread.start()
        self._loop_ready.wait(timeout=5.0)
        assert self._loop is not None
        return self._loop

    def _run_loop_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
        self._loop_ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    def shutdown(self) -> None:
        """Stop active ACP subprocess and tear down background event loop cleanly."""
        loop = self._loop
        if loop and loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._async_disconnect(), loop)
            try:
                fut.result(timeout=4.0)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        with self._lock:
            self._loop = None
            self._thread = None

    # --------------------- Public Thread-Safe Commands ---------------------

    def connect(
        self,
        command: ResolvedAgentCommand,
        cwd: str,
        mcp_servers: list[dict[str, Any]],
    ) -> None:
        loop = self.ensure_loop_started()
        with self._lock:
            self.status = "connecting"
            self.status_detail = f"正在连接 {command.display_name}..."
            self.last_error = ""
            self._bump()
        asyncio.run_coroutine_threadsafe(self._async_connect(command, cwd, mcp_servers), loop)

    def disconnect(self) -> None:
        loop = self._loop
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._async_disconnect(), loop)

    def clear_conversation(self, mcp_servers: list[dict[str, Any]] | None = None) -> None:
        loop = self._loop
        with self._lock:
            self.messages.clear()
            self._bump()
        if loop and loop.is_running() and self._transport and self._transport.is_running:
            asyncio.run_coroutine_threadsafe(self._async_create_new_session(self.cwd, mcp_servers or []), loop)

    def send_prompt(
        self,
        user_text: str,
        content_blocks: list[dict[str, Any]],
        context_badges: list[str] | None = None,
    ) -> None:
        loop = self.ensure_loop_started()
        with self._lock:
            if self.status not in ("ready", "error") or not self.session_id:
                self.last_error = "当前会话尚未就绪，无法发送消息"
                self._bump()
                return
            user_msg = ChatMessage(
                message_id=f"usr_{uuid4().hex[:8]}",
                role="user",
                text=user_text,
                context_badges=list(context_badges or []),
            )
            assistant_msg = ChatMessage(
                message_id=f"ast_{uuid4().hex[:8]}",
                role="assistant",
                text="",
                is_streaming=True,
            )
            self.messages.append(user_msg)
            self.messages.append(assistant_msg)
            self.telemetry.start(self.session_id, assistant_msg.message_id, user_text)
            self.status = "busy"
            self.status_detail = "Agent 思考与执行中..."
            self.last_error = ""
            self._bump()

        asyncio.run_coroutine_threadsafe(
            self._async_send_prompt(assistant_msg.message_id, content_blocks),
            loop,
        )

    def cancel_turn(self) -> None:
        loop = self._loop
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._async_cancel_turn(), loop)

    def resolve_permission(self, request_id: str | int, option_id: str | None, always_session: bool = False) -> None:
        loop = self._loop
        with self._lock:
            if always_session and option_id:
                self.auto_approve_session = True
            self.pending_permissions = [p for p in self.pending_permissions if str(p.request_id) != str(request_id)]
            self._bump()
        if loop and loop.is_running():
            loop.call_soon_threadsafe(self._fulfill_permission_future, request_id, option_id)

    def set_config_option(self, option_id: str, value: str) -> None:
        loop = self._loop
        source = "config_option"
        with self._lock:
            for opt in self.config_options:
                if opt.id == option_id:
                    if opt.current_value == value:
                        return
                    opt.current_value = value
                    source = opt.source
                    self._bump()
                    break
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._async_set_config(option_id, value, source), loop)

    def record_undo_on_latest_assistant(self, label: str) -> None:
        with self._lock:
            for msg in reversed(self.messages):
                if msg.role == "assistant":
                    msg.undo_steps += 1
                    msg.undo_label = label
                    self._bump()
                    break

    # --------------------- Async ACP Lifecycle ---------------------

    async def _async_connect(
        self,
        command: ResolvedAgentCommand,
        cwd: str,
        mcp_servers: list[dict[str, Any]],
    ) -> None:
        await self._async_disconnect(silent=True)
        work_dir = cwd if cwd and Path(cwd).is_dir() else str(Path.home())

        transport = JsonRpcStdioTransport(
            executable=command.executable,
            args=command.args,
            cwd=work_dir,
            env=command.env,
            on_notification=self._on_notification,
            on_request=self._on_server_request,
            on_exit=self._on_process_exit,
        )
        try:
            await transport.start()
            init_res = await transport.send_request(
                "initialize",
                {
                    "protocolVersion": ACP_PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {
                            "readTextFile": True,
                            "writeTextFile": True,
                        }
                    },
                    "clientInfo": {
                        "name": "blender-acp-extension",
                        "version": self.client_version,
                    },
                },
                timeout=30.0,
            )

            caps = init_res.get("agentCapabilities") or init_res.get("agent_capabilities") or {}
            prompt_caps = caps.get("promptCapabilities") or caps.get("prompt_capabilities") or {}
            mcp_caps = caps.get("mcpCapabilities") or caps.get("mcp_capabilities") or {}
            meta = caps.get("_meta") or {}
            info = init_res.get("agentInfo") or init_res.get("agent_info") or {}

            with self._lock:
                self._transport = transport
                self.cwd = work_dir
                self.agent_name = str(info.get("name") or command.display_name)
                self.agent_version = str(info.get("version") or "")
                self.prompt_capabilities = dict(prompt_caps) if isinstance(prompt_caps, dict) else {}
                self.mcp_capabilities = dict(mcp_caps) if isinstance(mcp_caps, dict) else {}
                self.agent_meta = dict(meta) if isinstance(meta, dict) else {}
                self._bump()

            await self._async_create_new_session(work_dir, mcp_servers)

        except Exception as exc:
            await transport.close()
            with self._lock:
                self._transport = None
                self.status = "error"
                self.status_detail = "连接失败"
                self.last_error = str(exc)
                self._bump()

    async def _async_create_new_session(self, work_dir: str, mcp_servers: list[dict[str, Any]]) -> None:
        if not self._transport or not self._transport.is_running:
            return
        params: dict[str, Any] = {
            "cwd": work_dir,
            "mcpServers": mcp_servers,
        }
        # Append Blender-specific guidance when connected to Antigravity ACP Server
        agy_meta = self.agent_meta.get("antigravity")
        if isinstance(agy_meta, dict) and isinstance(agy_meta.get("systemPrompt"), dict):
            if agy_meta["systemPrompt"].get("append"):
                params["_meta"] = {
                    "antigravity": {
                        "systemPrompt": {
                            "append": BLENDER_SYSTEM_PROMPT_HINT,
                        }
                    }
                }

        sess_res = await self._transport.send_request("session/new", params, timeout=30.0)
        session_id = str(sess_res.get("sessionId") or sess_res.get("session_id") or "")
        if not session_id:
            raise RuntimeError(f"ACP session/new returned no sessionId: {sess_res}")

        config_opts = parse_config_options_from_session(sess_res)
        with self._lock:
            self.session_id = session_id
            self.config_options = config_opts
            self.status = "ready"
            ver_suffix = f" v{self.agent_version}" if self.agent_version else ""
            self.status_detail = f"已连接: {self.agent_name}{ver_suffix}"
            self.last_error = ""
            self._bump()

    async def _async_disconnect(self, silent: bool = False) -> None:
        with self._lock:
            transport = self._transport
            self._transport = None
            for fut in self._permission_futures.values():
                if not fut.done():
                    fut.set_result(None)
            self._permission_futures.clear()
            self.pending_permissions.clear()
            self.session_id = ""
            if not silent:
                self.status = "disconnected"
                self.status_detail = "未连接"
                self.config_options = []
            self._bump()
        if transport:
            await transport.close()

    def _on_process_exit(self, returncode: int | None) -> None:
        with self._lock:
            self._transport = None
            self.session_id = ""
            if self.status != "disconnected":
                self.status = "error"
                self.status_detail = f"Agent 进程退出 (code={returncode})"
                self._bump()

    async def _async_send_prompt(self, assistant_msg_id: str, content_blocks: list[dict[str, Any]]) -> None:
        if not self._transport or not self._transport.is_running:
            with self._lock:
                self.status = "error"
                self.last_error = "ACP 连接已断开"
                self._finish_streaming_msg(assistant_msg_id, stop_reason="error")
                self._bump()
            return

        try:
            res = await self._transport.send_request(
                "session/prompt",
                {
                    "sessionId": self.session_id,
                    "prompt": content_blocks,
                },
            )
            stop_reason = "end_turn"
            if isinstance(res, dict):
                stop_reason = str(res.get("stopReason") or res.get("stop_reason") or "end_turn")
            with self._lock:
                self._finish_streaming_msg(assistant_msg_id, stop_reason=stop_reason)
                if self.status == "busy":
                    self.status = "ready"
                    self.status_detail = f"就绪 ({self.agent_name})"
                self._bump()
        except Exception as exc:
            with self._lock:
                self.last_error = str(exc)
                self._finish_streaming_msg(assistant_msg_id, stop_reason="error", error_note=str(exc))
                if self._transport and self._transport.is_running:
                    self.status = "ready"
                    self.status_detail = "上一轮请求出错"
                else:
                    self.status = "error"
                    self.status_detail = "连接中断"
                self._bump()

    def _finish_streaming_msg(self, msg_id: str, stop_reason: str = "", error_note: str = "") -> None:
        self.telemetry.end(msg_id, stop_reason, error_note or self.last_error)
        for msg in reversed(self.messages):
            if msg.message_id == msg_id:
                msg.is_streaming = False
                msg.stop_reason = stop_reason
                if error_note and not msg.text.strip():
                    msg.text = f"> [!WARNING] 请求异常：{error_note}"
                break

    async def _async_cancel_turn(self) -> None:
        if self._transport and self._transport.is_running and self.session_id:
            await self._transport.send_notification("session/cancel", {"sessionId": self.session_id})
        with self._lock:
            for fut in self._permission_futures.values():
                if not fut.done():
                    fut.set_result(None)
            self.pending_permissions.clear()
            self._bump()

    async def _async_set_config(self, option_id: str, value: str, source: str) -> None:
        if not self._transport or not self._transport.is_running or not self.session_id:
            return
        try:
            if source == "models":
                await self._transport.send_request(
                    "session/set_model",
                    {"sessionId": self.session_id, "modelId": value},
                    timeout=10.0,
                )
            elif source == "modes":
                await self._transport.send_request(
                    "session/set_mode",
                    {"sessionId": self.session_id, "modeId": value},
                    timeout=10.0,
                )
            else:
                res = await self._transport.send_request(
                    "session/set_config_option",
                    {"sessionId": self.session_id, "configId": option_id, "value": value},
                    timeout=10.0,
                )
                if isinstance(res, dict) and ("configOptions" in res or "config_options" in res):
                    updated = parse_config_options_from_session(res)
                    if updated:
                        with self._lock:
                            self.config_options = updated
                            self._bump()
        except Exception as exc:
            with self._lock:
                self.last_error = f"配置切换失败: {exc}"
                self._bump()

    # --------------------- Incoming Notifications & Server Requests ---------------------

    async def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != "session/update":
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = str(update.get("sessionUpdate") or update.get("session_update") or "")

        with self._lock:
            target = self._latest_assistant_message()

            if kind == "agent_message_chunk" and target is not None:
                chunk_text = self._extract_content_text(update.get("content"))
                if chunk_text:
                    target.text += chunk_text
                    self._bump()

            elif kind == "agent_thought_chunk" and target is not None:
                thought_text = self._extract_content_text(update.get("content"))
                if thought_text:
                    target.thought += thought_text
                    self._bump()

            elif kind in ("tool_call", "tool_call_update") and target is not None:
                tc_id = str(update.get("toolCallId") or update.get("tool_call_id") or "")
                if tc_id:
                    existing = next((t for t in target.tool_calls if t.tool_call_id == tc_id), None)
                    if existing is None:
                        existing = ToolCallItem(
                            tool_call_id=tc_id,
                            title=str(update.get("title") or update.get("name") or tc_id),
                            name=str(update.get("name") or ""),
                            kind=str(update.get("kind") or "other"),
                            status=str(update.get("status") or "in_progress"),
                        )
                        target.tool_calls.append(existing)
                    else:
                        if update.get("name"):
                            existing.name = str(update["name"])
                        if update.get("title"):
                            existing.title = str(update["title"])
                        if update.get("status"):
                            existing.status = str(update["status"])
                        if update.get("kind"):
                            existing.kind = str(update["kind"])
                    preview = self._extract_content_text(update.get("content"))
                    self.telemetry.update(target.message_id, existing, update, preview)
                    if preview:
                        existing.output_preview = preview[-240:]
                    self._bump()

            elif kind == "current_mode_update":
                mode_id = str(update.get("currentModeId") or update.get("current_mode_id") or "")
                if mode_id:
                    for opt in self.config_options:
                        if opt.category == "mode":
                            opt.current_value = mode_id
                    self._bump()

            elif kind in ("config_option_update", "config_options_update"):
                updated = parse_config_options_from_session(update)
                if updated:
                    self.config_options = updated
                    self._bump()

    def _latest_assistant_message(self) -> ChatMessage | None:
        for msg in reversed(self.messages):
            if msg.role == "assistant":
                return msg
        return None

    @staticmethod
    def _extract_content_text(content: Any) -> str:
        if isinstance(content, dict):
            ctype = content.get("type")
            if ctype == "text" or "text" in content:
                return str(content.get("text") or "")
            if ctype == "content" and isinstance(content.get("content"), dict):
                return str(content["content"].get("text") or "")
        elif isinstance(content, list):
            parts = [AcpSessionManager._extract_content_text(item) for item in content]
            return "".join(p for p in parts if p)
        return ""

    async def _on_server_request(self, method: str, params: dict[str, Any], req_id: str | int) -> dict[str, Any]:
        if method == "session/request_permission":
            return await self._handle_permission_request(params, req_id)
        if method == "fs/read_text_file":
            return self._handle_fs_read(params)
        if method == "fs/write_text_file":
            return self._handle_fs_write(params)
        raise JsonRpcError(-32601, f"Unsupported client method: {method}")

    async def _handle_permission_request(self, params: dict[str, Any], req_id: str | int) -> dict[str, Any]:
        raw_options = params.get("options") or []
        options: list[PermissionOption] = []
        for opt in raw_options:
            if isinstance(opt, dict):
                oid = str(opt.get("optionId") or opt.get("option_id") or "")
                if oid:
                    options.append(
                        PermissionOption(
                            option_id=oid,
                            name=str(opt.get("name") or oid),
                            kind=str(opt.get("kind") or ""),
                        )
                    )

        # Auto-approve when user opted into session auto-approval
        with self._lock:
            if self.auto_approve_session and options:
                allow_opt = next(
                    (o for o in options if "allow" in o.kind.lower() or "allow" in o.option_id.lower()),
                    options[0],
                )
                return {"outcome": {"outcome": "selected", "optionId": allow_opt.option_id}}

        tc = params.get("toolCall") or params.get("tool_call") or {}
        title = str(tc.get("title") or params.get("title") or "工具执行权限请求")
        kind = str(tc.get("kind") or "execute")
        detail = self._extract_content_text(tc.get("content")) or str(tc.get("rawInput") or "")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str | None] = loop.create_future()

        pending = PendingPermission(
            request_id=req_id,
            session_id=str(params.get("sessionId") or self.session_id),
            title=title,
            kind=kind,
            detail=detail[:300],
            options=options
            or [
                PermissionOption(option_id="allow_once", name="允许一次", kind="allow_once"),
                PermissionOption(option_id="reject_once", name="拒绝", kind="reject_once"),
            ],
        )

        with self._lock:
            self._permission_futures[str(req_id)] = fut
            self.pending_permissions.append(pending)
            self._bump()

        try:
            chosen_option_id = await fut
        finally:
            with self._lock:
                self._permission_futures.pop(str(req_id), None)

        if not chosen_option_id:
            return {"outcome": {"outcome": "cancelled"}}
        return {
            "outcome": {
                "outcome": "selected",
                "optionId": chosen_option_id,
            }
        }

    def _fulfill_permission_future(self, req_id: str | int, option_id: str | None) -> None:
        fut = self._permission_futures.get(str(req_id))
        if fut and not fut.done():
            fut.set_result(option_id)

    @staticmethod
    def _handle_fs_read(params: dict[str, Any]) -> dict[str, Any]:
        path_str = str(params.get("path") or "")
        if not path_str:
            raise JsonRpcError(-32602, "Missing 'path' parameter")
        p = Path(path_str)
        if not p.is_file():
            raise JsonRpcError(-32001, f"File not found: {path_str}")
        text = p.read_text(encoding="utf-8", errors="replace")
        line = params.get("line")
        limit = params.get("limit")
        if isinstance(line, int) or isinstance(limit, int):
            lines = text.splitlines(keepends=True)
            start = max(0, (int(line) - 1) if isinstance(line, int) and line > 0 else 0)
            end = (start + int(limit)) if isinstance(limit, int) and limit > 0 else len(lines)
            text = "".join(lines[start:end])
        return {"content": text}

    @staticmethod
    def _handle_fs_write(params: dict[str, Any]) -> dict[str, Any]:
        path_str = str(params.get("path") or "")
        content = str(params.get("content") or "")
        if not path_str:
            raise JsonRpcError(-32602, "Missing 'path' parameter")
        p = Path(path_str)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return {}
