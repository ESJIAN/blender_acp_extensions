"""Standalone pure-stdlib MCP stdio <-> Blender Loopback TCP proxy.

Spawned automatically by the external ACP CLI agent via `session/new` `mcpServers`.
Supports both newline-delimited JSON-RPC (standard MCP stdio) and Content-Length framing.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from typing import BinaryIO


def _read_mcp_message(stdin_buf: BinaryIO) -> tuple[dict | None, str]:
    """Read one JSON-RPC message from stdin. Returns `(parsed_dict, framing_mode)`."""
    while True:
        first_line = stdin_buf.readline()
        if not first_line:
            return None, "eof"

        stripped = first_line.strip()
        if not stripped:
            continue

        # Support Content-Length header framing if any legacy host uses it
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin_buf.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin_buf.read(length)
            if not body:
                return None, "eof"
            return json.loads(body.decode("utf-8", errors="replace")), "content-length"

        # Standard MCP stdio: newline-delimited UTF-8 JSON-RPC
        return json.loads(stripped.decode("utf-8", errors="replace")), "ndjson"


def _write_mcp_message(stdout_buf: BinaryIO, payload: dict, framing: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stdout_buf.write(header + raw)
    else:
        stdout_buf.write(raw + b"\n")
    stdout_buf.flush()


def main() -> int:
    port_str = os.environ.get("BLENDER_ACP_PORT", "").strip()
    token = os.environ.get("BLENDER_ACP_TOKEN", "").strip()
    if not port_str or not token:
        sys.stderr.write("BLENDER_ACP_PORT or BLENDER_ACP_TOKEN is missing.\n")
        return 1

    port = int(port_str)
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    with socket.create_connection(("127.0.0.1", port), timeout=10.0) as sock:
        sock.settimeout(None)
        rfile = sock.makefile("rb")
        wfile = sock.makefile("wb")

        while True:
            try:
                rpc_msg, framing = _read_mcp_message(stdin_buf)
            except Exception as exc:
                sys.stderr.write(f"Failed to parse MCP stdin: {exc}\n")
                continue

            if rpc_msg is None or framing == "eof":
                break

            envelope = {"token": token, "rpc": rpc_msg}
            wfile.write((json.dumps(envelope, ensure_ascii=False) + "\n").encode("utf-8"))
            wfile.flush()

            resp_line = rfile.readline()
            if not resp_line:
                break

            resp_env = json.loads(resp_line.decode("utf-8", errors="replace"))
            if not resp_env.get("ok"):
                req_id = rpc_msg.get("id")
                if req_id is not None:
                    _write_mcp_message(
                        stdout_buf,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32000, "message": str(resp_env.get("error") or "Bridge error")},
                        },
                        framing,
                    )
                continue

            rpc_resp = resp_env.get("rpc")
            if isinstance(rpc_resp, dict):
                _write_mcp_message(stdout_buf, rpc_resp, framing)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
