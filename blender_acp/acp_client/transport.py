"""Asyncio newline-delimited JSON-RPC 2.0 over stdio transport for ACP v1."""

from __future__ import annotations

import asyncio
from collections import deque
import json
import os
import subprocess
import sys
from typing import Any, Awaitable, Callable


# 32 MiB max line size so base64 viewport images & large JSON snapshots never hit StreamReader 64KB limit
STREAM_LINE_LIMIT = 32 * 1024 * 1024

NotificationHandler = Callable[[str, dict[str, Any]], Awaitable[None]]
RequestHandler = Callable[[str, dict[str, Any], str | int], Awaitable[dict[str, Any]]]


class JsonRpcError(RuntimeError):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"JSON-RPC Error {code}: {message}")
        self.code = code
        self.rpc_message = message
        self.data = data


class JsonRpcStdioTransport:
    """Bidirectional JSON-RPC 2.0 stdio transport managing an external ACP agent subprocess."""

    def __init__(
        self,
        executable: str,
        args: list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        on_notification: NotificationHandler | None = None,
        on_request: RequestHandler | None = None,
        on_exit: Callable[[int | None], None] | None = None,
    ) -> None:
        self.executable = executable
        self.args = list(args)
        self.cwd = cwd
        self.extra_env = dict(env or {})
        self.on_notification = on_notification
        self.on_request = on_request
        self.on_exit = on_exit

        self._proc: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._pending: dict[int | str, asyncio.Future[Any]] = {}
        self._write_lock = asyncio.Lock()
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self.stderr_tail: deque[str] = deque(maxlen=80)
        self._closing = False

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        merged_env = os.environ.copy()
        merged_env.update(self.extra_env)

        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        # On Windows, .cmd/.bat wrappers (e.g., npx.cmd) require cmd.exe /c under create_subprocess_exec
        exe = self.executable
        args = self.args
        if sys.platform == "win32" and exe.lower().endswith((".cmd", ".bat")):
            comspec = os.environ.get("COMSPEC", "cmd.exe")
            args = ["/d", "/s", "/c", subprocess.list2cmdline([exe, *args])]
            exe = comspec

        self._proc = await asyncio.create_subprocess_exec(
            exe,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd or None,
            env=merged_env,
            limit=STREAM_LINE_LIMIT,
            creationflags=creationflags,
        )
        self._stdout_task = asyncio.create_task(self._read_stdout_loop())
        self._stderr_task = asyncio.create_task(self._read_stderr_loop())

    async def send_request(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        if not self.is_running:
            raise RuntimeError("ACP agent subprocess is not running")
        req_id = self._next_id
        self._next_id += 1

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        try:
            await self._write_message(payload)
            if timeout is not None:
                return await asyncio.wait_for(fut, timeout=timeout)
            return await fut
        finally:
            self._pending.pop(req_id, None)

    async def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        if not self.is_running:
            return
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        await self._write_message(payload)

    async def _write_message(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("ACP stdin is closed")
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(raw)
            await self._proc.stdin.drain()

    async def _read_stdout_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                line_bytes = await self._proc.stdout.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                await self._dispatch_incoming(msg)
        except asyncio.CancelledError:
            pass
        finally:
            rc = self._proc.returncode
            if rc is None and self._proc is not None:
                try:
                    rc = await asyncio.wait_for(self._proc.wait(), timeout=0.5)
                except Exception:
                    rc = None
            err_tail = "\n".join(list(self.stderr_tail)[-8:])
            exc = RuntimeError(f"ACP agent process exited (code={rc}). {err_tail}".strip())
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(exc)
            self._pending.clear()
            if not self._closing and self.on_exit:
                self.on_exit(rc)

    async def _read_stderr_loop(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            while True:
                line_bytes = await self._proc.stderr.readline()
                if not line_bytes:
                    break
                text = line_bytes.decode("utf-8", errors="replace").rstrip()
                if text:
                    self.stderr_tail.append(text)
        except asyncio.CancelledError:
            pass

    async def _dispatch_incoming(self, msg: dict[str, Any]) -> None:
        has_method = "method" in msg
        has_id = "id" in msg and msg["id"] is not None

        # 1. Response to an outgoing request from Blender -> Agent
        if not has_method and has_id:
            req_id = msg["id"]
            fut = self._pending.get(req_id)
            if fut and not fut.done():
                if "error" in msg and msg["error"] is not None:
                    err = msg["error"]
                    fut.set_exception(
                        JsonRpcError(
                            code=int(err.get("code", -32000)),
                            message=str(err.get("message", "Unknown RPC error")),
                            data=err.get("data"),
                        )
                    )
                else:
                    fut.set_result(msg.get("result"))
            return

        # 2. Server -> Client Request (e.g. session/request_permission, fs/read_text_file)
        if has_method and has_id:
            method = str(msg["method"])
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            req_id = msg["id"]
            asyncio.create_task(self._handle_server_request(method, params, req_id))
            return

        # 3. Server -> Client Notification (e.g. session/update)
        if has_method and not has_id:
            method = str(msg["method"])
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if self.on_notification:
                await self.on_notification(method, params)

    async def _handle_server_request(self, method: str, params: dict[str, Any], req_id: str | int) -> None:
        if not self.on_request:
            await self._write_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not supported: {method}"},
                }
            )
            return
        try:
            result = await self.on_request(method, params, req_id)
            await self._write_message({"jsonrpc": "2.0", "id": req_id, "result": result})
        except JsonRpcError as rpc_err:
            await self._write_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": rpc_err.code, "message": rpc_err.rpc_message, "data": rpc_err.data},
                }
            )
        except Exception as exc:
            await self._write_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32603, "message": str(exc)},
                }
            )

    async def close(self) -> None:
        self._closing = True
        if self._proc is None:
            return
        pid = self._proc.pid
        try:
            if self._proc.stdin and not self._proc.stdin.is_closing():
                self._proc.stdin.close()
        except Exception:
            pass

        if self._proc.returncode is None:
            try:
                if sys.platform == "win32" and pid:
                    # Kill full process tree (npx + node + child mcp_stdio_proxy) cleanly without flashing console
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=creationflags,
                        timeout=3,
                    )
                else:
                    self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass

        for task in (self._stdout_task, self._stderr_task):
            if task and not task.done():
                task.cancel()
        self._proc = None
