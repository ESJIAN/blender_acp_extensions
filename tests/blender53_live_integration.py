"""Live integration test executed inside Blender 5.3 (`blender.exe --background --python ...`).

Verifies:
1. Extension registration (`register()` / `unregister()`) in Blender 5.3 Python 3.13.
2. Precision `ContextHarvester` sampling in Edit Mesh Mode (`bmesh` top face selection),
   Shader Node selection (`ShaderNodeBsdfPrincipled`), and Pin Context locking.
3. Real subprocess `mcp_stdio_proxy.py` <-> `LoopbackBridgeServer` <-> `execute_bpy` (`acp_ctx.edit_bmesh`)
   extruding the selected face on Blender's main thread and returning an exact `scene_diff`.
4. Real ACP handshake (`initialize` + `session/new` with `blender-live` MCP server) against local `agy.exe acp`!
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import bmesh  # type: ignore
import bpy  # type: ignore

import blender_acp
from blender_acp.acp_client.presets import resolve_agent_command
from blender_acp.ui.state import get_runtime


def assert_true(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def run_blender_integration() -> None:
    print("=== [1/4] Registering blender_acp in Blender", bpy.app.version_string, "===")
    blender_acp.register()
    rt = get_runtime()

    try:
        # Prepare default Cube in Edit Mode and select strictly the top face (+Z normal)
        cube = bpy.data.objects["Cube"]
        bpy.context.view_layer.objects.active = cube
        cube.select_set(True)

        # Ensure material node tree is ready and select Principled BSDF node
        mat = cube.active_material
        if mat is None:
            mat = bpy.data.materials.new("TestMat")
            cube.data.materials.append(mat)
        if mat.node_tree is None and hasattr(mat, "use_nodes"):
            mat.use_nodes = True
        bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        for n in mat.node_tree.nodes:
            n.select = False
        bsdf.select = True
        mat.node_tree.nodes.active = bsdf

        bpy.ops.object.mode_set(mode="EDIT")
        bpy.context.tool_settings.mesh_select_mode = (False, False, True)
        bm = bmesh.from_edit_mesh(cube.data)
        bm.select_mode = {"FACE"}
        bm.faces.ensure_lookup_table()
        for v in bm.verts:
            v.select_set(False)
        for e in bm.edges:
            e.select_set(False)
        for f in bm.faces:
            f.select_set(False)

        top_face_idx = -1
        for f in bm.faces:
            if f.normal.z > 0.9:
                f.select_set(True)
                top_face_idx = f.index
                bm.select_history.clear()
                bm.select_history.add(f)
        bm.select_flush_mode()
        bmesh.update_edit_mesh(cube.data)

        print("=== [2/4] Verifying ContextHarvester BMesh + ShaderNode + Pin sampling ===")
        badges, payload = rt.harvester.harvest_badges_and_payload(detail_level="full", commit_snapshot=True)
        print("Badges:", badges)
        focus = payload["focus"]
        assert_true(focus["mode"] == "EDIT", f"Expected EDIT mode, got {focus['mode']}")
        edit_sel = focus["edit_mesh_selection"]
        assert_true(edit_sel["selected_counts"]["faces"] == 1, f"Expected 1 face selected, got {edit_sel}")
        assert_true(edit_sel["selected_face_indices"] == [top_face_idx], "Top face index mismatch")
        snap_id = edit_sel["snapshot_id"]
        assert_true(snap_id.startswith("snap_"), f"Invalid snapshot_id: {snap_id}")
        assert_true(
            edit_sel["selection_geometry_world"]["average_normal"][2] > 0.95,
            f"Expected +Z normal, got {edit_sel['selection_geometry_world']}",
        )
        assert_true(
            focus["node_editor"]["active_node"]["bl_idname"] == "ShaderNodeBsdfPrincipled",
            "Expected ShaderNodeBsdfPrincipled in node_editor context",
        )

        # Pin selection via operator
        bpy.ops.acp.pin_selection()
        assert_true(len(rt.snapshot_store.pinned_items) == 1, "Expected 1 pinned item")

        print("=== [3/4] Verifying MCP stdio proxy <-> Loopback <-> execute_bpy (acp_ctx.edit_bmesh) ===")
        rt.loopback.start()
        mcp_cfg = rt.loopback.build_acp_mcp_server_entry("blender-live")
        proxy_env = os.environ.copy()
        for kv in mcp_cfg["env"]:
            proxy_env[kv["name"]] = kv["value"]

        proxy_proc = subprocess.Popen(
            [mcp_cfg["command"], *mcp_cfg["args"]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=proxy_env,
        )
        assert proxy_proc.stdin is not None and proxy_proc.stdout is not None
        extrude_code = (
            f"with acp_ctx.edit_bmesh(snapshot_id='{snap_id}') as (bm, sel):\n"
            "    res = bmesh.ops.extrude_discrete_faces(bm, faces=sel.faces)\n"
            "    verts = acp_ctx.unique_verts(res['faces'])\n"
            "    bmesh.ops.translate(bm, vec=sel.avg_normal * 0.5, verts=verts)\n"
        )
        rpc_call = {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "execute_bpy",
                "arguments": {
                    "code": extrude_code,
                    "summary": "Extrude top face 0.5m",
                },
            },
        }
        proxy_proc.stdin.write(json.dumps(rpc_call) + "\n")
        proxy_proc.stdin.flush()

        # Since proxy runs in a separate process and hits Loopback TCP thread, pump main-thread queue until reply arrives
        resp_line = ""
        # Read stdout in helper thread while main thread drains queue
        import threading

        def _reader() -> None:
            nonlocal resp_line
            resp_line = proxy_proc.stdout.readline()  # type: ignore

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        deadline = time.monotonic() + 8.0
        while t.is_alive() and time.monotonic() < deadline:
            rt.executor.drain()
            time.sleep(0.02)
        t.join(timeout=1.0)
        proxy_proc.stdin.close()
        proxy_proc.wait(timeout=3)

        assert_true(bool(resp_line), "No response received from mcp_stdio_proxy")
        mcp_resp = json.loads(resp_line)
        exec_result = json.loads(mcp_resp["result"]["content"][0]["text"])
        print("MCP execute_bpy diff:", exec_result["scene_diff"])
        assert_true(exec_result["ok"] is True, f"execute_bpy failed: {exec_result}")
        bm_after = bmesh.from_edit_mesh(cube.data)
        assert_true(len(bm_after.faces) == 10 and len(bm_after.verts) == 12, f"Expected 10 faces/12 verts, got {len(bm_after.faces)}/{len(bm_after.verts)}")

        print("=== [3.5/5] Verifying InteractionStateGuard (prevents Agent from hijacking Edit/Pointer Mode) ===")
        bpy.context.scene.cursor.location = (1.5, -2.0, 0.75)
        disruptive_code = (
            "bpy.ops.object.mode_set(mode='OBJECT')\n"
            "bpy.ops.mesh.primitive_cylinder_add(location=(3, 0, 0))\n"
            "bpy.context.tool_settings.mesh_select_mode = (True, False, False)\n"
            "bpy.context.scene.cursor.location = (99.0, 99.0, 99.0)\n"
        )
        res_guard, err_guard = rt.loopback.dispatcher._main_execute_bpy(
            code=disruptive_code,
            summary="Spawn helper cylinder without stealing Edit mode",
            push_undo=True,
        )
        assert_true(not err_guard and res_guard["ok"], f"Guard test script failed: {res_guard}")
        assert_true("Cylinder" in bpy.data.objects, "Cylinder should have been created")
        assert_true(bpy.context.view_layer.objects.active.name == "Cube", "Active object should be restored to Cube")
        assert_true(cube.mode == "EDIT", f"User Edit Mode should be preserved, got {cube.mode}")
        assert_true(
            tuple(bool(x) for x in bpy.context.tool_settings.mesh_select_mode) == (False, False, True),
            f"FACE select mode should be preserved, got {tuple(bpy.context.tool_settings.mesh_select_mode)}",
        )
        cur_loc = tuple(round(float(v), 2) for v in bpy.context.scene.cursor.location)
        assert_true(cur_loc == (1.5, -2.0, 0.75), f"3D Cursor should be preserved, got {cur_loc}")
        print("Restored note:", res_guard.get("preserved_user_interaction_mode"))

        print("=== [3.8/5] Verifying Standalone Companion Large Window HTTP API & Icon Audit ===")
        import re
        import urllib.request

        # Audit every icon="..." literal across panels.py and operators.py against Blender 5.3 enum
        valid_icons = {
            i.identifier for i in bpy.types.UILayout.bl_rna.functions["label"].parameters["icon"].enum_items
        }
        for rel_file in ("blender_acp/ui/panels.py", "blender_acp/ui/operators.py"):
            src = open(os.path.join(REPO_ROOT, rel_file), encoding="utf-8").read()
            for m_ic in re.finditer(r'icon\s*=\s*"([A-Z0-9_]+)"', src):
                ic_name = m_ic.group(1)
                assert_true(ic_name in valid_icons, f"Invalid Blender 5.3 icon '{ic_name}' in {rel_file}")

        ui_port = rt.companion.start()
        assert_true(ui_port > 0, "Companion HTTP server failed to start")
        html_bytes = urllib.request.urlopen(rt.companion.url, timeout=5).read()
        assert_true(len(html_bytes) > 8000 and b"Blender ACP" in html_bytes, "Companion HTML failed to render")
        req_st = urllib.request.Request(
            f"http://127.0.0.1:{ui_port}/api/state?since_rev=-1",
            headers={"X-ACP-Token": rt.companion.token},
        )
        state_json = json.loads(urllib.request.urlopen(req_st, timeout=5).read().decode("utf-8"))
        assert_true(state_json["preserve_interaction_mode"] is True, "Companion state missing preserve_interaction_mode")

        print("=== [4/5] Verifying live ACP handshake with local Antigravity CLI (`agy acp`) ===")
        agy_cmd = resolve_agent_command("antigravity")
        rt.session.connect(command=agy_cmd, cwd=REPO_ROOT, mcp_servers=[mcp_cfg])
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and rt.session.status == "connecting":
            rt.executor.drain()
            time.sleep(0.05)

        assert_true(
            rt.session.status == "ready",
            f"Expected agy acp status 'ready', got '{rt.session.status}' ({rt.session.last_error})",
        )
        print("Connected to:", rt.session.agent_name, rt.session.agent_version, "| Session:", rt.session.session_id)
        print("Dynamic configOptions:", [(o.id, o.current_value, len(o.options)) for o in rt.session.config_options])
        assert_true(bool(rt.session.session_id), "agy acp session_id should be non-empty")
        assert_true(
            bool(rt.session.prompt_capabilities.get("embeddedContext")),
            "agy acp should advertise embeddedContext=True",
        )

        print("ALL BLENDER 5.3 + AGY ACP LIVE INTEGRATION CHECKS PASSED!")
    finally:
        blender_acp.unregister()


if __name__ == "__main__":
    run_blender_integration()
