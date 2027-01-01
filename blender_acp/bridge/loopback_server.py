"""Localhost TCP Loopback RPC server binding each running Blender window to its own MCP proxy."""

from __future__ import annotations

import json
from pathlib import Path
import secrets
import socketserver
import sys
import threading
from typing import Any, Callable

from ..telemetry import UsageTelemetry
from .main_thread_queue import MainThreadExecutor
from .mcp_tools import BlenderMcpDispatcher


class _ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class LoopbackBridgeServer:
    """Hosts an authenticated localhost TCP server forwarding MCP JSON-RPC requests into Blender."""

    def __init__(
        self,
        executor: MainThreadExecutor,
        harvest_fn: Callable[[str], dict[str, Any]],
        capture_viewport_fn: Callable[[int], str | None],
        snapshot_store: Any = None,
        preserve_mode_getter: Callable[[], bool] | None = None,
        telemetry: UsageTelemetry | None = None,
    ) -> None:
        self.dispatcher = BlenderMcpDispatcher(
            telemetry=telemetry,
            executor=executor,
            harvest_fn=harvest_fn,
            capture_viewport_fn=capture_viewport_fn,
            snapshot_store=snapshot_store,
            preserve_mode_getter=preserve_mode_getter,
        )
        self.token: str = secrets.token_hex(16)
        self.port: int = 0
        self._server: _ThreadedTCPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        if self._server is not None:
            return self.port

        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                try:
                    while True:
                        raw_line = self.rfile.readline()
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        try:
                            envelope = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(envelope, dict) or envelope.get("token") != outer.token:
                            resp_env = {"ok": False, "error": "Unauthorized loopback token"}
                            self.wfile.write((json.dumps(resp_env) + "\n").encode("utf-8"))
                            self.wfile.flush()
                            break

                        rpc = envelope.get("rpc")
                        if not isinstance(rpc, dict):
                            resp_env = {"ok": True, "rpc": None}
                        else:
                            rpc_resp = outer.dispatcher.handle_jsonrpc(rpc)
                            resp_env = {"ok": True, "rpc": rpc_resp}

                        self.wfile.write((json.dumps(resp_env, ensure_ascii=False) + "\n").encode("utf-8"))
                        self.wfile.flush()
                except (ConnectionError, OSError):
                    # Expected on Windows when an ACP agent subprocess tree terminates cleanly
                    return

        self._server = _ThreadedTCPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"BlenderACP-Loopback-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self.port

    def stop(self) -> None:
        srv = self._server
        self._server = None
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

    def build_acp_mcp_server_entry(self, server_name: str = "blender-live") -> dict[str, Any]:
        """Build the exact ACP `session/new` `mcpServers` stdio entry pointing back to this Blender instance."""
        if self._server is None:
            self.start()
        proxy_script = str(Path(__file__).resolve().with_name("mcp_stdio_proxy.py"))
        return {
            "name": server_name,
            "command": sys.executable,
            "args": ["-u", proxy_script],
            "env": [
                {"name": "BLENDER_ACP_PORT", "value": str(self.port)},
                {"name": "BLENDER_ACP_TOKEN", "value": self.token},
            ],
        }
