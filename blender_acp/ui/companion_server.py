"""Localhost Companion Web UI server & frameless desktop app-window launcher for Blender ACP."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse
import webbrowser

from ..acp_client.presets import AGENT_PRESETS, resolve_agent_command
from ..context.harvester import capture_viewport_png_base64
from ..context.packer import pack_prompt_with_context
from ..preferences import get_addon_preferences, parse_env_lines
from .companion_html import COMPANION_HTML_TEMPLATE


def _find_app_mode_browser() -> str | None:
    """Locate Chrome or Edge executable supporting `--app=<url>` standalone desktop window mode."""
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
        ]
        for c in candidates:
            if c and os.path.isfile(c):
                return c
    elif sys.platform == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
        for c in candidates:
            if os.path.isfile(c):
                return c
    else:
        import shutil

        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                return found
    return None


class CompanionWindowServer:
    """Serves the standalone resizable Companion Chat UI over `127.0.0.1` synced live with Blender."""

    def __init__(self, runtime: Any) -> None:
        self.rt = runtime
        self.token: str = secrets.token_hex(16)
        self.port: int = 0
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        if not self.port:
            self.start()
        return f"http://127.0.0.1:{self.port}/?token={self.token}"

    def start(self) -> int:
        if self._httpd is not None:
            return self.port

        outer = self
        rendered_html = COMPANION_HTML_TEMPLATE.replace("__BLENDER_ACP_UI_TOKEN__", self.token).encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                # Silence noisy HTTP access logs in Blender console
                return

            def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self, query: dict[str, list[str]]) -> bool:
                hdr_tok = self.headers.get("X-ACP-Token", "")
                if hdr_tok == outer.token:
                    return True
                q_tok = (query.get("token") or [""])[0]
                return q_tok == outer.token

            def do_GET(self) -> None:
                try:
                    parsed = urlparse(self.path)
                    query = parse_qs(parsed.query)
                    if not self._authorized(query):
                        self._send_json(403, {"error": "Forbidden"})
                        return

                    if parsed.path in ("/", "/index.html"):
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(rendered_html)))
                        self.end_headers()
                        self.wfile.write(rendered_html)
                        return

                    if parsed.path == "/api/state":
                        since_str = (query.get("since_rev") or ["-1"])[0]
                        try:
                            since_rev = int(since_str)
                        except ValueError:
                            since_rev = -1
                        self._send_json(200, outer._build_state_snapshot(since_rev))
                        return

                    if parsed.path == "/api/context_preview":
                        payload = outer.rt.executor.submit(outer.rt.harvester.harvest, "full")
                        self._send_json(200, {"ok": True, "payload": payload})
                        return

                    self._send_json(404, {"error": "Not found"})
                except (ConnectionError, OSError):
                    return

            def do_POST(self) -> None:
                try:
                    parsed = urlparse(self.path)
                    query = parse_qs(parsed.query)
                    if not self._authorized(query):
                        self._send_json(403, {"error": "Forbidden"})
                        return

                    if parsed.path != "/api/action":
                        self._send_json(404, {"error": "Not found"})
                        return

                    length = int(self.headers.get("Content-Length", "0"))
                    raw_body = self.rfile.read(length) if length > 0 else b"{}"
                    body = json.loads(raw_body.decode("utf-8", errors="replace"))
                    result = outer._dispatch_action(body if isinstance(body, dict) else {})
                    self._send_json(200, result)
                except (ConnectionError, OSError):
                    return
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name=f"BlenderACP-CompanionUI-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self.port

    def stop(self) -> None:
        srv = self._httpd
        self._httpd = None
        self.port = 0
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def launch_standalone_window(self) -> str:
        """Open a standalone, freely resizable desktop window (no browser tabs/url bar when Chrome/Edge is available)."""
        target_url = self.url
        browser_exe = _find_app_mode_browser()
        if browser_exe:
            profile_base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
            profile_dir = os.path.join(profile_base, "BlenderACP_CompanionProfile")
            os.makedirs(profile_dir, exist_ok=True)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
            subprocess.Popen(
                [
                    browser_exe,
                    f"--app={target_url}",
                    f"--user-data-dir={profile_dir}",
                    "--window-size=760,900",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            return target_url

        webbrowser.open(target_url, new=1)
        return target_url

    # --------------------- State & Action Bridge ---------------------

    def _combined_revision(self) -> int:
        return self.rt.session.revision * 1000 + self.rt.ui_state_revision

    def _build_state_snapshot(self, since_rev: int) -> dict[str, Any]:
        comb_rev = self._combined_revision()
        if since_rev >= 0 and comb_rev == since_rev:
            return {"unchanged": True, "revision": comb_rev}

        sess = self.rt.session
        with sess._lock:
            cfg_opts = [
                {
                    "id": o.id,
                    "name": o.name,
                    "category": o.category,
                    "current_value": o.current_value,
                    "options": [{"value": c.value, "name": c.name} for c in o.options],
                }
                for o in sess.config_options
            ]
            perms = [
                {
                    "request_id": str(p.request_id),
                    "title": p.title,
                    "kind": p.kind,
                    "detail": p.detail,
                    "options": [
                        {"option_id": op.option_id, "name": op.name, "kind": op.kind}
                        for op in p.options
                    ],
                }
                for p in sess.pending_permissions
            ]
            msgs = [
                {
                    "message_id": m.message_id,
                    "role": m.role,
                    "text": m.text,
                    "thought": m.thought,
                    "context_badges": m.context_badges,
                    "tool_calls": [
                        {
                            "tool_call_id": tc.tool_call_id,
                            "title": tc.title,
                            "status": tc.status,
                        }
                        for tc in m.tool_calls
                    ],
                    "undo_steps": m.undo_steps,
                    "undo_label": m.undo_label,
                    "is_streaming": m.is_streaming,
                }
                for m in sess.messages[-60:]
            ]
            status = sess.status
            status_detail = sess.status_detail
            last_error = sess.last_error
            agent_name = sess.agent_name

        return {
            "unchanged": False,
            "revision": comb_rev,
            "status": status,
            "status_detail": status_detail,
            "last_error": last_error,
            "agent_name": agent_name,
            "mcp_port": self.rt.loopback.port,
            "presets": [[pid, label] for pid, label, _ in AGENT_PRESETS],
            "selected_preset": self.rt.selected_preset,
            "include_selection": self.rt.include_selection,
            "include_viewport": self.rt.include_viewport,
            "preserve_interaction_mode": self.rt.preserve_interaction_mode,
            "live_badges": list(self.rt.live_badges),
            "pinned_items": [
                {"pin_id": p.pin_id, "label": p.label, "domain": p.domain}
                for p in self.rt.snapshot_store.pinned_items
            ],
            "config_options": cfg_opts,
            "pending_permissions": perms,
            "messages": msgs,
        }

    def _dispatch_action(self, body: dict[str, Any]) -> dict[str, Any]:
        act = str(body.get("action") or "")

        if act == "set_preset":
            pid = str(body.get("preset_id") or "antigravity")
            self.rt.executor.submit(self._main_sync_prop, "agent_preset", pid)
            return {"ok": True}

        if act == "set_toggle":
            field = str(body.get("field") or "")
            val = bool(body.get("value"))
            if field in ("include_selection", "include_viewport", "preserve_interaction_mode"):
                self.rt.executor.submit(self._main_sync_prop, field, val)
            return {"ok": True}

        if act == "connect":
            pid = str(body.get("preset_id") or self.rt.selected_preset or "antigravity")
            self.rt.executor.submit(self._main_connect, pid)
            return {"ok": True}

        if act == "disconnect":
            self.rt.session.disconnect()
            return {"ok": True}

        if act == "new_session":
            mcp_entry = self.rt.loopback.build_acp_mcp_server_entry("blender-live")
            self.rt.session.clear_conversation(mcp_servers=[mcp_entry])
            return {"ok": True}

        if act == "send_prompt":
            txt = str(body.get("text") or "").strip()
            if txt:
                self.rt.executor.submit(self._main_send_prompt, txt)
            return {"ok": True}

        if act == "cancel_turn":
            self.rt.session.cancel_turn()
            return {"ok": True}

        if act == "set_config":
            self.rt.session.set_config_option(
                str(body.get("option_id") or ""),
                str(body.get("value") or ""),
            )
            return {"ok": True}

        if act == "pin_selection":
            self.rt.executor.submit(self._main_pin_selection)
            return {"ok": True}

        if act == "remove_pin":
            pin_id = str(body.get("pin_id") or "")
            self.rt.executor.submit(self._main_remove_pin, pin_id)
            return {"ok": True}

        if act == "resolve_permission":
            req_id = str(body.get("request_id") or "")
            opt_id = str(body.get("option_id") or "") or None
            always = bool(body.get("always_session"))
            self.rt.session.resolve_permission(req_id, opt_id, always_session=always)
            return {"ok": True}

        if act == "run_code":
            code = str(body.get("code") or "")
            if code.strip():
                res, is_err = self.rt.executor.submit(
                    self.rt.loopback.dispatcher._main_execute_bpy,
                    code,
                    "Companion Run Code",
                    True,
                )
                self.rt.bump_ui_state()
                return {"ok": not is_err, "result": res}
            return {"ok": True}

        if act == "undo":
            steps = max(1, min(20, int(body.get("steps") or 1)))
            undone = self.rt.executor.submit(self._main_undo_steps, steps)
            self.rt.bump_ui_state()
            return {"ok": True, "undone": undone}

        return {"ok": False, "error": f"Unknown action: {act}"}

    # --------------------- Main-Thread Helpers ---------------------

    def _main_sync_prop(self, field: str, value: Any) -> None:
        import bpy  # type: ignore

        if field == "agent_preset":
            self.rt.selected_preset = str(value)
        elif field in ("include_selection", "include_viewport", "preserve_interaction_mode"):
            setattr(self.rt, field, bool(value))

        wm = getattr(bpy.context, "window_manager", None)
        if wm and hasattr(wm, "blender_acp"):
            try:
                setattr(wm.blender_acp, field, value)
            except Exception:
                pass
        self.rt.bump_ui_state()

    def _main_connect(self, preset_id: str) -> None:
        import bpy  # type: ignore

        self._main_sync_prop("agent_preset", preset_id)
        prefs = get_addon_preferences()
        custom_cmd = prefs.custom_acp_command if (prefs and preset_id == "custom") else ""
        env_raw = prefs.extra_env_vars.replace(";", "\n") if prefs else ""
        extra_env = parse_env_lines(env_raw)

        cwd = os.getcwd()
        if prefs and prefs.workspace_dir_override.strip():
            override = bpy.path.abspath(prefs.workspace_dir_override.strip())
            if os.path.isdir(override):
                cwd = override
        elif bpy.data.filepath:
            parent = str(Path(bpy.data.filepath).resolve().parent)
            if os.path.isdir(parent):
                cwd = parent

        cmd = resolve_agent_command(preset_id=preset_id, custom_command=custom_cmd, extra_env=extra_env)
        self.rt.loopback.start()
        mcp_entry = self.rt.loopback.build_acp_mcp_server_entry("blender-live")
        self.rt.session.connect(command=cmd, cwd=cwd, mcp_servers=[mcp_entry])

    def _main_send_prompt(self, user_text: str) -> None:
        badges: list[str] = []
        payload = None
        if self.rt.include_selection:
            badges, payload = self.rt.harvester.harvest_badges_and_payload(detail_level="full", commit_snapshot=True)
            self.rt.live_badges = badges

        vp_b64 = None
        if self.rt.include_viewport:
            vp_b64 = capture_viewport_png_base64(max_size=768)
            if vp_b64:
                badges = [*badges, "📷 已附带视口快照"]

        blocks = pack_prompt_with_context(
            user_text=user_text,
            selection_payload=payload,
            prompt_capabilities=self.rt.session.prompt_capabilities,
            include_selection=bool(self.rt.include_selection),
            viewport_png_b64=vp_b64,
        )
        self.rt.session.send_prompt(user_text=user_text, content_blocks=blocks, context_badges=badges)
        self.rt.bump_ui_state()

    def _main_pin_selection(self) -> None:
        _, payload = self.rt.harvester.harvest_badges_and_payload(detail_level="full", commit_snapshot=True)
        focus = payload.get("focus", {})
        mode = str(focus.get("mode") or "OBJECT")
        snap_id = ""
        if "edit_mesh_selection" in focus:
            domain = "EDIT_MESH"
            snap_id = str(focus["edit_mesh_selection"].get("snapshot_id") or "")
            obj_name = (focus.get("active_object") or {}).get("name", "Mesh")
            cnts = focus["edit_mesh_selection"].get("selected_counts", {})
            label = f"{obj_name} ({cnts.get('faces', 0)}面/{cnts.get('verts', 0)}点)"
            pin_data = {"active_object": focus.get("active_object"), "edit_mesh_selection": focus["edit_mesh_selection"]}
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
            pin_data = {"active_object": ao, "selected_objects": focus.get("selected_objects", [])}
        else:
            return

        self.rt.snapshot_store.add_pin(label=label, domain=domain, payload=pin_data, snapshot_id=snap_id)
        self.rt.live_badges, _ = self.rt.harvester.harvest_badges_and_payload(
            detail_level="compact", commit_snapshot=False, skip_outliner=True
        )
        self.rt.bump_ui_state()

    def _main_remove_pin(self, pin_id: str) -> None:
        self.rt.snapshot_store.remove_pin(pin_id)
        self.rt.live_badges, _ = self.rt.harvester.harvest_badges_and_payload(
            detail_level="compact", commit_snapshot=False, skip_outliner=True
        )
        self.rt.bump_ui_state()

    @staticmethod
    def _main_undo_steps(steps: int) -> int:
        import bpy  # type: ignore

        undone = 0
        wm = getattr(bpy.context, "window_manager", None)
        target_win = None
        target_area = None
        target_region = None
        if wm and not bpy.app.background:
            for win in wm.windows:
                if win.screen:
                    for area in win.screen.areas:
                        if area.type == "VIEW_3D":
                            reg = next((r for r in area.regions if r.type == "WINDOW"), None)
                            if reg:
                                target_win, target_area, target_region = win, area, reg
                                break
                if target_area:
                    break

        for _ in range(steps):
            try:
                if target_win and target_area and target_region:
                    with bpy.context.temp_override(window=target_win, area=target_area, region=target_region):
                        if bpy.ops.ed.undo.poll():
                            bpy.ops.ed.undo()
                            undone += 1
                elif bpy.ops.ed.undo.poll():
                    bpy.ops.ed.undo()
                    undone += 1
            except Exception:
                break
        return undone
