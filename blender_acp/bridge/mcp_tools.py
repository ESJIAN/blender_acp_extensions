"""Built-in Blender MCP toolset and `acp_ctx` runtime helper for external ACP CLI agents."""

from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
import io
import json
from time import monotonic
import traceback
from typing import Any, Callable, Iterator

from .. import __version__
from ..telemetry import UsageTelemetry
from .main_thread_queue import MainThreadExecutor, capture_scene_signature, compute_scene_diff


SELECTION_RESOURCE_URI = "blender://current/selection_context.json"


TOOLS_MANIFEST: list[dict[str, Any]] = [
    {
        "name": "get_selection_context",
        "description": (
            "Harvest the user's live mouse-selected objects, Edit Mode BMesh vertices/edges/faces, "
            "Pose bones, active Shader/Geometry nodes, and pinned items in Blender."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "detail_level": {
                    "type": "string",
                    "enum": ["compact", "full"],
                    "description": "Level of detail to include (default 'full').",
                }
            },
        },
    },
    {
        "name": "inspect_scene",
        "description": "Inspect the active Blender scene hierarchy, collections, objects, render engine, and timeline.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collection_name": {
                    "type": "string",
                    "description": "Optional collection name to scope inspection; empty inspects root scene collection.",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Maximum collection hierarchy depth (default 3).",
                },
                "object_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional filter of Blender object types (e.g. ['MESH', 'ARMATURE', 'LIGHT']).",
                },
            },
        },
    },
    {
        "name": "inspect_datablock",
        "description": (
            "Deeply inspect a specific Blender datablock (OBJECT, MESH, MATERIAL, NODE_GROUP, ARMATURE, WORLD), "
            "including modifiers and node-tree topology using non-localized `bl_idname` and socket identifiers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["OBJECT", "MESH", "MATERIAL", "NODE_GROUP", "ARMATURE", "WORLD"],
                    "description": "Datablock category.",
                },
                "name": {
                    "type": "string",
                    "description": "Exact name of the datablock in `bpy.data`.",
                },
                "include_node_tree": {
                    "type": "boolean",
                    "description": "Include full node list and link topology when applicable (default true).",
                },
            },
            "required": ["category", "name"],
        },
    },
    {
        "name": "execute_bpy",
        "description": (
            "Execute Python (`bpy`, `bmesh`, `mathutils`) safely on Blender's main thread wrapped in an atomic Undo "
            "checkpoint, returning stdout/stderr and a structured Scene Diff. Pre-injects `acp_ctx` so you can "
            "access `acp_ctx.active_obj`, `acp_ctx.selected_objs`, `acp_ctx.pinned`, and "
            "`with acp_ctx.edit_bmesh(snapshot_id=...) as (bm, sel):` directly."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Python code to execute on Blender's main thread.",
                },
                "summary": {
                    "type": "string",
                    "description": "Short 3-8 word summary used as the Blender Undo step label.",
                },
                "push_undo": {
                    "type": "boolean",
                    "description": "Whether to push an atomic Undo step before executing (default true).",
                },
            },
            "required": ["code"],
        },
    },
    {
        "name": "capture_viewport",
        "description": "Capture an OpenGL viewport screenshot of the active 3D View as an image for visual verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_size": {
                    "type": "integer",
                    "description": "Maximum pixel width/height of the returned PNG image (default 768).",
                }
            },
        },
    },
]


@dataclass
class BMeshSelectionView:
    verts: list[Any]
    edges: list[Any]
    faces: list[Any]
    avg_normal: Any
    centroid_world: Any
    local_matrix: Any


@dataclass
class InteractionStateSnapshot:
    active_name: str | None
    mode: str
    mesh_select_mode: tuple[bool, bool, bool]
    cursor_rotation_mode: str
    cursor_location: tuple[float, float, float]
    cursor_rotation_euler: tuple[float, float, float]
    cursor_rotation_quaternion: tuple[float, float, float, float]
    transform_pivot_point: str
    view3d_tool_id: str


def capture_interaction_state() -> InteractionStateSnapshot:
    """Record the user's current Blender mode, vertex/edge/face select mode, active tool, and 3D cursor."""
    import bpy  # type: ignore

    vl = bpy.context.view_layer
    scene = bpy.context.scene
    ts = bpy.context.tool_settings
    active = vl.objects.active
    mode = active.mode if active is not None else "OBJECT"
    msm = tuple(bool(x) for x in ts.mesh_select_mode)

    tool_id = ""
    ws = getattr(bpy.context, "workspace", None)
    if ws is not None:
        try:
            space_mode = "EDIT_MESH" if (mode == "EDIT" and active and active.type == "MESH") else mode
            t = ws.tools.from_space_view3d_mode(space_mode, create=False)
            if t is not None:
                tool_id = str(t.idname or "")
        except Exception:
            tool_id = ""

    cur = scene.cursor
    return InteractionStateSnapshot(
        active_name=active.name if active is not None else None,
        mode=mode,
        mesh_select_mode=(msm[0], msm[1], msm[2]),
        cursor_rotation_mode=str(cur.rotation_mode),
        cursor_location=(float(cur.location[0]), float(cur.location[1]), float(cur.location[2])),
        cursor_rotation_euler=(
            float(cur.rotation_euler[0]),
            float(cur.rotation_euler[1]),
            float(cur.rotation_euler[2]),
        ),
        cursor_rotation_quaternion=(
            float(cur.rotation_quaternion[0]),
            float(cur.rotation_quaternion[1]),
            float(cur.rotation_quaternion[2]),
            float(cur.rotation_quaternion[3]),
        ),
        transform_pivot_point=str(ts.transform_pivot_point),
        view3d_tool_id=tool_id,
    )


def restore_interaction_state(snap: InteractionStateSnapshot) -> str:
    """Restore user's original interaction/pointer mode if an Agent script altered it. Returns restoration note."""
    import bmesh  # type: ignore
    import bpy  # type: ignore

    notes: list[str] = []
    vl = bpy.context.view_layer
    scene = bpy.context.scene
    ts = bpy.context.tool_settings

    # 1. Restore 3D Cursor & Transform Pivot
    try:
        cur = scene.cursor
        cur.rotation_mode = snap.cursor_rotation_mode
        cur.location = snap.cursor_location
        cur.rotation_euler = snap.cursor_rotation_euler
        cur.rotation_quaternion = snap.cursor_rotation_quaternion
        ts.transform_pivot_point = snap.transform_pivot_point
    except Exception:
        pass

    # 2. Restore Object / Edit / Pose / Sculpt Mode
    curr_active = vl.objects.active
    curr_mode = curr_active.mode if curr_active is not None else "OBJECT"

    if snap.mode != "OBJECT" and snap.active_name and snap.active_name in vl.objects:
        orig_obj = vl.objects[snap.active_name]
        if curr_active is not None and curr_active.name != orig_obj.name and curr_active.mode != "OBJECT":
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass
        if vl.objects.active != orig_obj:
            try:
                orig_obj.select_set(True)
            except Exception:
                pass
            vl.objects.active = orig_obj
            notes.append(f"active:{orig_obj.name}")

        if orig_obj.mode != snap.mode:
            try:
                bpy.ops.object.mode_set(mode=snap.mode)
                notes.append(f"mode:{curr_mode}->{snap.mode}")
            except Exception:
                pass

        if snap.mode == "EDIT" and orig_obj.type == "MESH" and orig_obj.data is not None:
            try:
                if tuple(bool(x) for x in ts.mesh_select_mode) != snap.mesh_select_mode:
                    ts.mesh_select_mode = snap.mesh_select_mode
                    notes.append("mesh_select_mode_restored")
                bm = bmesh.from_edit_mesh(orig_obj.data)
                desired_modes: set[str] = set()
                if snap.mesh_select_mode[0]:
                    desired_modes.add("VERT")
                if snap.mesh_select_mode[1]:
                    desired_modes.add("EDGE")
                if snap.mesh_select_mode[2]:
                    desired_modes.add("FACE")
                if desired_modes and set(bm.select_mode) != desired_modes:
                    bm.select_mode = desired_modes
                    bmesh.update_edit_mesh(orig_obj.data, loop_triangles=False, destructive=False)
            except Exception:
                pass

    elif snap.mode == "OBJECT":
        if curr_active is not None and curr_active.mode != "OBJECT":
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
                notes.append(f"mode:{curr_active.mode}->OBJECT")
            except Exception:
                pass
        try:
            ts.mesh_select_mode = snap.mesh_select_mode
        except Exception:
            pass

    # 3. Restore Active Viewport Mouse Tool (e.g. Box Select / Tweak / Knife / Move)
    if snap.view3d_tool_id and not bpy.app.background:
        ws = getattr(bpy.context, "workspace", None)
        wm = getattr(bpy.context, "window_manager", None)
        if ws is not None and wm is not None:
            try:
                active_now = vl.objects.active
                now_mode = active_now.mode if active_now else "OBJECT"
                space_mode = "EDIT_MESH" if (now_mode == "EDIT" and active_now and active_now.type == "MESH") else now_mode
                cur_tool = ws.tools.from_space_view3d_mode(space_mode, create=False)
                if cur_tool is not None and cur_tool.idname != snap.view3d_tool_id:
                    for win in wm.windows:
                        if not win.screen:
                            continue
                        area = next((a for a in win.screen.areas if a.type == "VIEW_3D"), None)
                        if area:
                            region = next((r for r in area.regions if r.type == "WINDOW"), None)
                            if region:
                                with bpy.context.temp_override(window=win, area=area, region=region):
                                    bpy.ops.wm.tool_set_by_id(name=snap.view3d_tool_id)
                                notes.append(f"tool:{snap.view3d_tool_id}")
                                break
            except Exception:
                pass

    return ", ".join(notes)


class AcpRuntimeContext:
    """Helper injected as `acp_ctx` inside `execute_bpy` scripts."""

    def __init__(self, snapshot_store: Any) -> None:
        self._store = snapshot_store

    @property
    def active_obj(self) -> Any:
        import bpy  # type: ignore

        return bpy.context.view_layer.objects.active

    @property
    def selected_objs(self) -> list[Any]:
        import bpy  # type: ignore

        return list(bpy.context.selected_objects)

    @property
    def pinned(self) -> list[dict[str, Any]]:
        if self._store is None:
            return []
        return [p.to_dict() for p in self._store.pinned_items]

    @staticmethod
    def unique_verts(elements: list[Any]) -> list[Any]:
        seen: set[int] = set()
        out: list[Any] = []
        for elem in elements:
            verts = getattr(elem, "verts", [elem])
            for v in verts:
                idx = id(v)
                if idx not in seen:
                    seen.add(idx)
                    out.append(v)
        return out

    @contextmanager
    def edit_bmesh(self, obj_or_name: Any = None, snapshot_id: str = "") -> Iterator[tuple[Any, BMeshSelectionView]]:
        """Context manager yielding `(bm, sel)` safely in either Edit Mode or Object Mode."""
        import bmesh  # type: ignore
        import bpy  # type: ignore
        from mathutils import Matrix, Vector  # type: ignore

        snap = self._store.get_snapshot(snapshot_id) if (self._store and snapshot_id) else None
        if obj_or_name is None:
            if snap and snap.object_name in bpy.data.objects:
                obj = bpy.data.objects[snap.object_name]
            else:
                obj = self.active_obj
        elif isinstance(obj_or_name, str):
            obj = bpy.data.objects[obj_or_name]
        else:
            obj = obj_or_name

        if obj is None or obj.type != "MESH":
            raise ValueError(f"Target object is not a valid MESH: {obj}")

        me = obj.data
        in_edit = obj.mode == "EDIT"
        if in_edit:
            bm = bmesh.from_edit_mesh(me)
        else:
            bm = bmesh.new()
            bm.from_mesh(me)

        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        if snap and snap.object_name == obj.name:
            sel_verts = [bm.verts[i] for i in snap.vert_indices if 0 <= i < len(bm.verts)]
            sel_edges = [bm.edges[i] for i in snap.edge_indices if 0 <= i < len(bm.edges)]
            sel_faces = [bm.faces[i] for i in snap.face_indices if 0 <= i < len(bm.faces)]
        else:
            sel_verts = [v for v in bm.verts if v.select]
            sel_edges = [e for e in bm.edges if e.select]
            sel_faces = [f for f in bm.faces if f.select]

        mw = obj.matrix_world.copy()
        if sel_faces:
            normal_acc = Vector((0.0, 0.0, 0.0))
            center_acc = Vector((0.0, 0.0, 0.0))
            for f in sel_faces:
                normal_acc += f.normal
                center_acc += f.calc_center_median()
            avg_n = normal_acc.normalized() if normal_acc.length > 1e-8 else Vector((0.0, 0.0, 1.0))
            local_center = center_acc / len(sel_faces)
        elif sel_verts:
            avg_n = Vector((0.0, 0.0, 1.0))
            local_center = sum((v.co for v in sel_verts), Vector((0.0, 0.0, 0.0))) / len(sel_verts)
        else:
            avg_n = Vector((0.0, 0.0, 1.0))
            local_center = Vector((0.0, 0.0, 0.0))

        view = BMeshSelectionView(
            verts=sel_verts,
            edges=sel_edges,
            faces=sel_faces,
            avg_normal=avg_n,
            centroid_world=mw @ local_center,
            local_matrix=Matrix.Translation(-local_center),
        )
        try:
            yield bm, view
        finally:
            bm.normal_update()
            if in_edit:
                bmesh.update_edit_mesh(me, loop_triangles=True, destructive=True)
            else:
                bm.to_mesh(me)
                bm.free()
                me.update()


class BlenderMcpDispatcher:
    """Executes MCP tool calls and resource reads via `MainThreadExecutor`."""

    def __init__(
        self,
        executor: MainThreadExecutor,
        harvest_fn: Callable[[str], dict[str, Any]],
        capture_viewport_fn: Callable[[int], str | None],
        snapshot_store: Any = None,
        preserve_mode_getter: Callable[[], bool] | None = None,
        telemetry: UsageTelemetry | None = None,
    ) -> None:
        self.telemetry = telemetry or UsageTelemetry()
        self.executor = executor
        self.harvest_fn = harvest_fn
        self.capture_viewport_fn = capture_viewport_fn
        self.snapshot_store = snapshot_store
        self.preserve_mode_getter = preserve_mode_getter

    def handle_jsonrpc(self, rpc: dict[str, Any]) -> dict[str, Any] | None:
        method = str(rpc.get("method") or "")
        req_id = rpc.get("id")
        params = rpc.get("params") if isinstance(rpc.get("params"), dict) else {}

        # Notifications have no `id` and expect no response
        if req_id is None:
            return None

        try:
            if method == "initialize":
                proto = str(params.get("protocolVersion") or "2024-11-05")
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": proto,
                        "capabilities": {
                            "tools": {},
                            "resources": {},
                        },
                        "serverInfo": {
                            "name": "blender-live",
                            "version": __version__,
                        },
                    },
                }

            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_MANIFEST}}

            if method == "resources/list":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "resources": [
                            {
                                "uri": SELECTION_RESOURCE_URI,
                                "name": "Current Blender Selection Context",
                                "description": "Real-time mouse selection across Object, Edit Mesh, Pose, and Node editors",
                                "mimeType": "application/json",
                            }
                        ]
                    },
                }

            if method == "resources/read":
                uri = str(params.get("uri") or SELECTION_RESOURCE_URI)
                ctx = self.executor.submit(self.harvest_fn, "full")
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": json.dumps(ctx, ensure_ascii=False, indent=2),
                            }
                        ]
                    },
                }

            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                result_obj = self._call_tool(tool_name, tool_args)
                return {"jsonrpc": "2.0", "id": req_id, "result": result_obj}

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "execute_bpy":
            code = str(args.get("code") or "")
            summary = str(args.get("summary") or "ACP Execute bpy")
            push_undo = bool(args.get("push_undo", True))
            res, is_err = self._run_logged_script(code, summary, push_undo, queued=True)
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}], "isError": is_err}

        started = monotonic()
        try:
            result = self._dispatch_tool(name, args)
        except Exception as exc:
            self.telemetry.bridge(name, args, started, True, str(exc))
            raise
        failed = result.get("isError", False)
        self.telemetry.bridge(name, args, started, failed, result["content"] if failed else "")
        return result

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "get_selection_context":
            detail = str(args.get("detail_level") or "full")
            data = self.executor.submit(self.harvest_fn, detail)
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False}

        if name == "inspect_scene":
            data = self.executor.submit(
                self._main_inspect_scene,
                str(args.get("collection_name") or ""),
                int(args.get("max_depth") or 3),
                args.get("object_types"),
            )
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False}

        if name == "inspect_datablock":
            data = self.executor.submit(
                self._main_inspect_datablock,
                str(args.get("category") or "OBJECT"),
                str(args.get("name") or ""),
                bool(args.get("include_node_tree", True)),
            )
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False}

        if name == "capture_viewport":
            max_size = int(args.get("max_size") or 768)
            b64 = self.executor.submit(self.capture_viewport_fn, max_size)
            if not b64:
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": "Viewport capture unavailable (Blender is running in headless/background mode or no 3D View is open).",
                        }
                    ],
                    "isError": False,
                }
            return {
                "content": [
                    {"type": "image", "data": b64, "mimeType": "image/png"},
                ],
                "isError": False,
            }

        return {
            "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
            "isError": True,
        }

    # --------------------- Main-Thread Tool Implementations ---------------------

    @staticmethod
    def _main_inspect_scene(
        collection_name: str,
        max_depth: int,
        object_types: list[str] | None,
    ) -> dict[str, Any]:
        import bpy  # type: ignore

        scene = bpy.context.scene
        type_filter = {t.upper() for t in object_types} if isinstance(object_types, list) and object_types else None

        def dump_collection(col: Any, depth: int) -> dict[str, Any]:
            objs = []
            for o in col.objects:
                if type_filter and o.type not in type_filter:
                    continue
                objs.append(
                    {
                        "name": o.name,
                        "type": o.type,
                        "visible": o.visible_get(),
                        "location": [round(v, 4) for v in o.location],
                        "dimensions": [round(v, 4) for v in o.dimensions],
                    }
                )
            node: dict[str, Any] = {"name": col.name, "objects": objs}
            if depth < max_depth:
                node["children"] = [dump_collection(c, depth + 1) for c in col.children]
            elif len(col.children) > 0:
                node["truncated_children"] = [c.name for c in col.children]
            return node

        root_col = bpy.data.collections.get(collection_name) if collection_name else scene.collection
        if root_col is None:
            raise ValueError(f"Collection not found: {collection_name}")

        return {
            "scene_name": scene.name,
            "blender_version": bpy.app.version_string,
            "render_engine": scene.render.engine,
            "frame_current": scene.frame_current,
            "frame_range": [scene.frame_start, scene.frame_end],
            "total_objects": len(scene.objects),
            "hierarchy": dump_collection(root_col, 0),
        }

    @staticmethod
    def _dump_node_tree(tree: Any) -> dict[str, Any]:
        nodes = []
        for n in tree.nodes:
            inputs = {}
            for sock in n.inputs:
                if not sock.is_linked and hasattr(sock, "default_value"):
                    val = sock.default_value
                    try:
                        if hasattr(val, "__iter__") and not isinstance(val, (str, bytes)):
                            inputs[sock.identifier] = [round(float(x), 4) if isinstance(x, (int, float)) else str(x) for x in val]
                        else:
                            inputs[sock.identifier] = round(float(val), 4) if isinstance(val, float) else val
                    except Exception:
                        inputs[sock.identifier] = str(val)
            nodes.append(
                {
                    "name": n.name,
                    "bl_idname": n.bl_idname,
                    "type": n.type,
                    "label": n.label,
                    "select": bool(n.select),
                    "unlinked_inputs": inputs,
                }
            )
        links = [
            {
                "from_node": lk.from_node.name,
                "from_socket": lk.from_socket.identifier,
                "to_node": lk.to_node.name,
                "to_socket": lk.to_socket.identifier,
            }
            for lk in tree.links
        ]
        return {
            "bl_idname": tree.bl_idname,
            "nodes": nodes,
            "links": links,
        }

    @classmethod
    def _main_inspect_datablock(cls, category: str, name: str, include_node_tree: bool) -> dict[str, Any]:
        import bpy  # type: ignore

        cat = category.upper()
        if cat == "OBJECT":
            obj = bpy.data.objects.get(name)
            if obj is None:
                raise ValueError(f"Object not found: {name}")
            info: dict[str, Any] = {
                "name": obj.name,
                "type": obj.type,
                "mode": obj.mode,
                "parent": obj.parent.name if obj.parent else None,
                "location": [round(v, 4) for v in obj.location],
                "rotation_euler": [round(v, 4) for v in obj.rotation_euler],
                "scale": [round(v, 4) for v in obj.scale],
                "dimensions": [round(v, 4) for v in obj.dimensions],
                "modifiers": [{"name": m.name, "type": m.type} for m in obj.modifiers],
                "materials": [ms.material.name if ms.material else None for ms in obj.material_slots],
            }
            if obj.type == "MESH" and obj.data:
                info["mesh_stats"] = {
                    "mesh_name": obj.data.name,
                    "vertices": len(obj.data.vertices),
                    "edges": len(obj.data.edges),
                    "polygons": len(obj.data.polygons),
                    "uv_layers": [u.name for u in obj.data.uv_layers],
                    "vertex_groups": [vg.name for vg in obj.vertex_groups],
                }
            return info

        if cat == "MESH":
            me = bpy.data.meshes.get(name)
            if me is None:
                raise ValueError(f"Mesh not found: {name}")
            return {
                "name": me.name,
                "vertices": len(me.vertices),
                "edges": len(me.edges),
                "polygons": len(me.polygons),
                "materials": [m.name if m else None for m in me.materials],
                "attributes": [{"name": a.name, "domain": a.domain, "data_type": a.data_type} for a in me.attributes],
            }

        if cat == "MATERIAL":
            mat = bpy.data.materials.get(name)
            if mat is None:
                raise ValueError(f"Material not found: {name}")
            res: dict[str, Any] = {"name": mat.name, "has_node_tree": mat.node_tree is not None}
            if include_node_tree and mat.node_tree:
                res["node_tree"] = cls._dump_node_tree(mat.node_tree)
            return res

        if cat == "NODE_GROUP":
            ng = bpy.data.node_groups.get(name)
            if ng is None:
                raise ValueError(f"Node group not found: {name}")
            res = {"name": ng.name, "bl_idname": ng.bl_idname}
            if include_node_tree:
                res["node_tree"] = cls._dump_node_tree(ng)
            return res

        if cat == "ARMATURE":
            arm = bpy.data.armatures.get(name)
            if arm is None:
                raise ValueError(f"Armature not found: {name}")
            return {
                "name": arm.name,
                "bones": [
                    {
                        "name": b.name,
                        "parent": b.parent.name if b.parent else None,
                        "head_local": [round(v, 4) for v in b.head_local],
                        "tail_local": [round(v, 4) for v in b.tail_local],
                    }
                    for b in arm.bones
                ],
            }

        if cat == "WORLD":
            w = bpy.data.worlds.get(name)
            if w is None:
                raise ValueError(f"World not found: {name}")
            res = {"name": w.name, "use_nodes": bool(w.use_nodes)}
            if include_node_tree and w.node_tree:
                res["node_tree"] = cls._dump_node_tree(w.node_tree)
            return res

        raise ValueError(f"Unsupported datablock category: {category}")

    def _main_execute_bpy(self, code: str, summary: str, push_undo: bool) -> tuple[dict[str, Any], bool]:
        """Direct code-block runs from the sidebar and companion bypass MCP."""
        return self._run_logged_script(code, summary, push_undo, queued=False)

    def _run_logged_script(self, code: str, summary: str, push_undo: bool, *, queued: bool) -> tuple[dict[str, Any], bool]:
        started = monotonic()
        try:
            if queued:
                result, failed = self.executor.submit(self._execute_script, code, summary, push_undo)
            else:
                result, failed = self._execute_script(code, summary, push_undo)
        except Exception as exc:
            self.telemetry.bridge("execute_bpy", code, started, True, str(exc))
            raise
        self.telemetry.bridge("execute_bpy", code, started, failed, result.get("traceback", ""))
        return result, failed

    def _execute_script(self, code: str, summary: str, push_undo: bool) -> tuple[dict[str, Any], bool]:
        import bmesh  # type: ignore
        import bpy  # type: ignore
        import mathutils  # type: ignore

        undo_label = f"ACP: {summary.strip() or 'Script'}"
        if push_undo:
            self.executor.push_undo_step(undo_label)

        before_sig = capture_scene_signature()
        saved_interaction = capture_interaction_state()
        preserve_mode = self.preserve_mode_getter() if self.preserve_mode_getter else True
        out_buf = io.StringIO()
        err_buf = io.StringIO()

        exec_globals: dict[str, Any] = {
            "__name__": "__blender_acp_exec__",
            "bpy": bpy,
            "bmesh": bmesh,
            "mathutils": mathutils,
            "Vector": mathutils.Vector,
            "Matrix": mathutils.Matrix,
            "Euler": mathutils.Euler,
            "Quaternion": mathutils.Quaternion,
            "acp_ctx": AcpRuntimeContext(self.snapshot_store),
        }

        is_error = False
        error_trace = ""
        return_val: Any = None
        restored_note = ""
        try:
            with redirect_stdout(out_buf), redirect_stderr(err_buf):
                exec(compile(code, "<blender_acp_execute_bpy>", "exec"), exec_globals)
                if "result" in exec_globals:
                    return_val = exec_globals["result"]
        except Exception:
            is_error = True
            error_trace = traceback.format_exc()
        finally:
            if preserve_mode:
                restored_note = restore_interaction_state(saved_interaction)

        # Ensure view layer updates so transforms/bounding boxes reflect changes immediately
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass

        after_sig = capture_scene_signature()
        diff = compute_scene_diff(before_sig, after_sig)

        payload: dict[str, Any] = {
            "ok": not is_error,
            "undo_checkpoint": undo_label if push_undo else None,
            "stdout": out_buf.getvalue(),
            "stderr": err_buf.getvalue(),
            "scene_diff": diff,
        }
        if restored_note:
            payload["preserved_user_interaction_mode"] = restored_note
        if return_val is not None:
            try:
                json.dumps(return_val)
                payload["result"] = return_val
            except TypeError:
                payload["result"] = repr(return_val)
        if is_error:
            payload["traceback"] = error_trace

        return payload, is_error
