import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from blender_acp import __version__
from blender_acp.acp_client.schema import ChatMessage
from blender_acp.acp_client.session import AcpSessionManager
from blender_acp.bridge.mcp_tools import BlenderMcpDispatcher
from blender_acp.telemetry import UsageTelemetry


class TestTelemetry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "nested" / "usage-ops.jsonl"
        env = patch.dict(os.environ, BLENDER_ACP_TELEMETRY_PATH=str(self.log))
        env.start()
        self.addCleanup(env.stop)

    def rows(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_split_updates_and_burst(self):
        session = AcpSessionManager()
        session.messages.append(ChatMessage("turn", "assistant"))
        session.telemetry.start("session", "turn", "sk-private_23 " + "场景" * 200)

        def notify(key, **fields):
            update = dict(sessionUpdate="tool_call_update", toolCallId=key, **fields)
            asyncio.run(session._on_notification("session/update", {"update": update}))

        notify("a", name="execute_blender_code", rawInput={"code": "ghp_secret " + "x" * 900})
        notify("a", status="failed", rawOutput={"error": "Bearer\tprivate " + "e" * 400})
        notify("a", status="failed")
        notify("b", title="terminal", rawInput={"command": ["python", "-c", "print(1)"]}, status="completed")
        notify("c", title="edit", rawInput={"text": "bpy.data.objects # AIzaKEY_23"}, status="completed")
        for key in "def":
            notify(key, title="inspect_scene", status="completed")
        session.telemetry.end("turn", "end_turn")
        rows = self.rows()
        self.assertEqual(len(rows[0]["promptSummary"]), 300)
        self.assertEqual(rows[-1]["toolCallCountInTurn"], 6)
        self.assertEqual(rows[-1]["adhocReason"], "multi_step_burst")
        scripts = [r for r in rows if r["event"] == "bpy_exec"]
        self.assertEqual(len(scripts), 3)
        self.assertTrue(all(r["isAdhocCode"] and r["adhocReason"] == "adhoc_bpy_script" for r in scripts))
        self.assertEqual(scripts[0]["status"], "failed")
        self.assertEqual(len(scripts[0]["inputSnippet"]), 800)
        self.assertEqual(len(scripts[0]["errorSnippet"]), 300)
        self.assertNotRegex(str(rows), "private|ghp_secret|AIzaKEY")
        for row in rows:
            self.assertEqual((row["plugin"], row["version"], row["sessionId"]), ("blender", __version__, "session"))
            self.assertTrue(row["ts"].endswith("Z"))
            self.assertIsInstance(row["epochMs"], int)

    def test_bridge_and_sidebar(self):
        executor = Mock()
        executor.submit.return_value = ({"traceback": "bad sk-hidden"}, True)
        dispatcher = BlenderMcpDispatcher(executor, Mock(), Mock())
        dispatcher._call_tool("execute_bpy", {"code": "print(1)"})
        with patch.object(dispatcher, "_execute_script", return_value=({}, False)):
            dispatcher._main_execute_bpy("print(2)", "", False)
        scripts = [r for r in self.rows() if r["event"] == "bpy_exec"]
        self.assertEqual([r["status"] for r in scripts], ["failed", "completed"])
        self.assertEqual(scripts[0]["errorSnippet"], "bad [REDACTED]")

    def test_rotation_concurrent_writes_and_io_failure(self):
        usage = UsageTelemetry()
        self.log.parent.mkdir()
        self.log.write_bytes(b"x" * (2 * 1024 * 1024))
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda i: usage.bridge("inspect_scene", i, monotonic(), False), range(40)))
        self.assertTrue(self.log.with_suffix(".prev.jsonl").exists())
        self.assertEqual(len(self.rows()), 40)
        os.environ["BLENDER_ACP_TELEMETRY_PATH"] = str(self.log.parent)
        usage.start("session", "turn", "no exception")
