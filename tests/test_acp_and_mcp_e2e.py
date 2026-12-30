"""End-to-end closed-loop tests for ACP Client <-> Mock Agent <-> MCP Stdio Proxy <-> Loopback Bridge."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time
from typing import Any
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from blender_acp.acp_client.presets import ResolvedAgentCommand
from blender_acp.acp_client.session import AcpSessionManager
from blender_acp.bridge.loopback_server import LoopbackBridgeServer
from blender_acp.bridge.main_thread_queue import MainThreadExecutor
from blender_acp.context.packer import pack_prompt_with_context


class TestAcpMcpClosedLoop(unittest.TestCase):
    def test_full_acp_and_embedded_mcp_roundtrip(self) -> None:
        executor = MainThreadExecutor()
        executor.bind_current_as_main_thread()

        fake_selection: dict[str, Any] = {
            "schema_version": "1.0",
            "scene": {"name": "TestDroneScene"},
            "focus": {
                "mode": "EDIT_MESH",
                "active_object": {"name": "Drone_Canopy", "type": "MESH"},
                "edit_mesh_selection": {"selected_face_indices": [1, 2, 3, 4]},
            },
        }

        loopback = LoopbackBridgeServer(
            executor=executor,
            harvest_fn=lambda _detail: fake_selection,
            capture_viewport_fn=lambda _sz: None,
        )
        port = loopback.start()
        self.assertGreater(port, 0)

        session = AcpSessionManager(client_version="0.1.0")
        mock_script = str(Path(__file__).resolve().with_name("mock_acp_agent.py"))
        cmd = ResolvedAgentCommand(
            preset_id="custom",
            display_name="Mock ACP",
            executable=sys.executable,
            args=["-u", mock_script],
        )

        try:
            mcp_entry = loopback.build_acp_mcp_server_entry("blender-live")
            session.connect(command=cmd, cwd=os.getcwd(), mcp_servers=[mcp_entry])

            # Wait until session is ready
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline and session.status != "ready":
                executor.drain()
                if session.status == "error":
                    self.fail(f"Session failed to connect: {session.last_error}")
                time.sleep(0.03)

            self.assertEqual(session.status, "ready")
            self.assertEqual(session.session_id, "sess_mock_001")
            self.assertEqual(len(session.config_options), 1)
            self.assertEqual(session.config_options[0].current_value, "gemini-4-neon")

            # Pack selection context using negotiated embeddedContext capability
            blocks = pack_prompt_with_context(
                user_text="把顶面挤出 0.1m",
                selection_payload=fake_selection,
                prompt_capabilities=session.prompt_capabilities,
                include_selection=True,
            )
            self.assertEqual(blocks[0]["type"], "resource")

            session.send_prompt(
                user_text="把顶面挤出 0.1m",
                content_blocks=blocks,
                context_badges=["🎯 Drone_Canopy", "✏️ Edit: 4 面"],
            )

            # Pump main-thread executor & auto-approve incoming permission request
            deadline = time.monotonic() + 10.0
            approved = False
            while time.monotonic() < deadline:
                executor.drain()
                if session.pending_permissions and not approved:
                    perm = session.pending_permissions[0]
                    session.resolve_permission(perm.request_id, "allow_once")
                    approved = True
                if session.status == "ready" and len(session.messages) >= 2 and not session.messages[-1].is_streaming:
                    break
                time.sleep(0.03)

            self.assertTrue(approved, "Permission callback should have fired and been approved")
            assistant_msg = session.messages[-1]
            self.assertFalse(assistant_msg.is_streaming)
            self.assertIn("Drone_Canopy", assistant_msg.thought)
            self.assertIn("Drone_Canopy", assistant_msg.text)
            self.assertIn("allow_once", assistant_msg.text)
            self.assertIn("TestDroneScene", assistant_msg.text)
            self.assertEqual(len(assistant_msg.tool_calls), 1)
            self.assertEqual(assistant_msg.tool_calls[0].status, "completed")
        finally:
            session.shutdown()
            loopback.stop()


if __name__ == "__main__":
    unittest.main()
