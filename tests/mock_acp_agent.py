"""Mock ACP v1 Agent stdio server for automated end-to-end testing of ACP + embedded MCP loopback."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any


def _send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _call_mcp_proxy(mcp_cfg: dict[str, Any], rpc_req: dict[str, Any]) -> dict[str, Any]:
    env = os.environ.copy()
    for item in mcp_cfg.get("env") or []:
        env[str(item["name"])] = str(item["value"])
    proc = subprocess.Popen(
        [mcp_cfg["command"], *(mcp_cfg.get("args") or [])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(rpc_req) + "\n")
    proc.stdin.flush()
    resp_line = proc.stdout.readline()
    proc.stdin.close()
    proc.wait(timeout=5)
    return json.loads(resp_line)


def main() -> int:
    mcp_servers: list[dict[str, Any]] = []
    next_srv_id = 100

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": 1,
                        "agentCapabilities": {
                            "promptCapabilities": {"embeddedContext": True, "image": True},
                            "mcpCapabilities": {"http": True},
                        },
                        "agentInfo": {"name": "Mock Blender ACP Agent", "version": "1.0.0"},
                    },
                }
            )

        elif method == "session/new":
            mcp_servers = list(params.get("mcpServers") or [])
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "sessionId": "sess_mock_001",
                        "configOptions": [
                            {
                                "id": "model",
                                "name": "Model",
                                "category": "model",
                                "currentValue": "gemini-4-neon",
                                "options": [
                                    {"value": "gemini-4-neon", "name": "Gemini Neon"},
                                    {"value": "gemini-4-carbon", "name": "Gemini Carbon"},
                                ],
                            }
                        ],
                    },
                }
            )

        elif method == "session/set_config_option":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {}})

        elif method == "session/prompt":
            sess_id = params["sessionId"]
            blocks = params.get("prompt") or []
            res_block = next((b for b in blocks if b.get("type") == "resource"), None)
            sel_json = json.loads(res_block["resource"]["text"]) if res_block else {}
            active_name = ((sel_json.get("focus") or {}).get("active_object") or {}).get("name", "None")

            # 1. Stream thought
            _send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sess_id,
                        "update": {
                            "sessionUpdate": "agent_thought_chunk",
                            "content": {"type": "text", "text": f"识别到选中物体: {active_name}"},
                        },
                    },
                }
            )

            # 2. Request client permission
            perm_id = next_srv_id
            next_srv_id += 1
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": perm_id,
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": sess_id,
                        "toolCall": {"toolCallId": "tc_1", "title": "执行网格修改", "kind": "edit"},
                        "options": [
                            {"optionId": "allow_once", "name": "允许一次", "kind": "allow_once"},
                            {"optionId": "reject_once", "name": "拒绝", "kind": "reject_once"},
                        ],
                    },
                }
            )
            perm_resp = json.loads(sys.stdin.readline())
            outcome = ((perm_resp.get("result") or {}).get("outcome") or {}).get("optionId", "cancelled")

            # 3. Call Blender's embedded MCP bridge via mcp_stdio_proxy.py!
            mcp_summary = "no_mcp"
            if mcp_servers:
                mcp_res = _call_mcp_proxy(
                    mcp_servers[0],
                    {
                        "jsonrpc": "2.0",
                        "id": 77,
                        "method": "tools/call",
                        "params": {
                            "name": "get_selection_context",
                            "arguments": {"detail_level": "compact"},
                        },
                    },
                )
                txt = mcp_res["result"]["content"][0]["text"]
                parsed_ctx = json.loads(txt)
                mcp_summary = parsed_ctx.get("scene", {}).get("name", "ok")

            # 4. Stream tool call + final markdown/HTML response
            _send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sess_id,
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "tc_1",
                            "title": "blender-live / get_selection_context",
                            "status": "completed",
                        },
                    },
                }
            )
            _send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sess_id,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {
                                "type": "text",
                                "text": f"### 处理完成\n选中: <b>{active_name}</b> | 审批: `{outcome}` | MCP场景: `{mcp_summary}`",
                            },
                        },
                    },
                }
            )
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"stopReason": "end_turn"},
                }
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
