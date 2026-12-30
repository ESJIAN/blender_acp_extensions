"""Multi-editor precision selection context harvester for Blender 4.2+ / 5.x."""

from __future__ import annotations

import base64
import os
from pathlib import Path
import tempfile
from typing import Any

from .snapshot_store import SelectionSnapshotStore


INLINE_ELEMENT_LIMIT = 64
INLINE_OBJECT_LIMIT = 20
INLINE_BONE_LIMIT = 32


def _round_vec(seq: Any, ndigits: int = 4) -> list[float]:
    return [round(float(v), ndigits) for v in seq]


def _compute_world_aabb(obj: Any) -> dict[str, Any]:
    from mathutils import Vector  # type: ignore

    mw = obj.matrix_world
    corners = [mw @ Vector(corner) for corner in obj.bound_box]
    xs = [c.x for c in corners]
    ys = [c.y for c in corners]
    zs = [c.z for c in corners]
    mn = [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)]
    mx = [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)]
    sz = [round(mx[i] - mn[i], 4) for i in range(3)]
    ctr = [round((mn[i] + mx[i]) * 0.5, 4) for i in range(3)]
    return {"min": mn, "max": mx, "size": sz, "center": ctr}


def _summarize_object(obj: Any, full: bool = True) -> dict[str, Any]:
    mw = obj.matrix_world
    loc, rot_q, scale = mw.decompose()
    rot_e = rot_q.to_euler()
    info: dict[str, Any] = {
        "name": obj.name,
        "type": obj.type,
        "world_location": _round_vec(loc),
    }
    if not full:
        return info

    info.update(
        {
            "mode": obj.mode,
            "parent": obj.parent.name if obj.parent else None,
            "collections": [c.name for c in obj.users_collection],
            "world_rotation_euler": _round_vec(rot_e),
            "world_scale": _round_vec(scale),
            "world_aabb": _compute_world_aabb(obj),
            "modifiers": [
                {
                    "name": m.name,
                    "type": m.type,
                    **(
                        {"node_group": m.node_group.name}
                        if m.type == "NODES" and getattr(m, "node_group", None)
                        else {}
                    ),
                }
                for m in obj.modifiers
            ],
            "materials": [ms.material.name if ms.material else None for ms in obj.material_slots],
        }
    )
    if obj.type == "MESH" and obj.data is not None and obj.mode != "EDIT":
        info["mesh_counts"] = {
            "verts": len(obj.data.vertices),
            "edges": len(obj.data.edges),
            "faces": len(obj.data.polygons),
        }
    return info


class ContextHarvester:
    """Harvests exact mouse-selected targets across 3D Viewport, Edit Mesh, Armature, Node Editor, and Outliner."""

    def __init__(self, snapshot_store: SelectionSnapshotStore) -> None:
        self.snapshot_store = snapshot_store
        self._cached_node_ctx: dict[str, Any] | None = None

    def harvest(self, detail_level: str = "full") -> dict[str, Any]:
        _, payload = self.harvest_badges_and_payload(
            detail_level=detail_level,
            commit_snapshot=True,
        )
        return payload

    def harvest_badges_and_payload(
        self,
        detail_level: str = "full",
        commit_snapshot: bool = True,
        skip_outliner: bool = False,
    ) -> tuple[list[str], dict[str, Any]]:
        import bpy  # type: ignore

        badges: list[str] = []
        scene = bpy.context.scene
        view_layer = bpy.context.view_layer

        active_obj = view_layer.objects.active
        selected_objs = [o for o in view_layer.objects if o.select_get()]
        mode = active_obj.mode if active_obj else "OBJECT"

        focus: dict[str, Any] = {
            "mode": mode,
            "active_object": _summarize_object(active_obj, full=True) if active_obj else None,
        }

        if active_obj:
            badges.append(f"🎯 {active_obj.name} ({active_obj.type})")
        if len(selected_objs) > 1:
            badges.append(f"+{len(selected_objs) - 1} 选中物体")
        elif len(selected_objs) == 1 and (not active_obj or selected_objs[0].name != active_obj.name):
            badges.append(f"📦 {selected_objs[0].name}")

        # 1. Selected Objects list (token-bounded)
        if len(selected_objs) <= INLINE_OBJECT_LIMIT:
            focus["selected_objects"] = [
                _summarize_object(o, full=(detail_level == "full")) for o in selected_objs
            ]
        else:
            by_type: dict[str, int] = {}
            for o in selected_objs:
                by_type[o.type] = by_type.get(o.type, 0) + 1
            focus["selected_objects_summary"] = {
                "total_count": len(selected_objs),
                "by_type": by_type,
                "first_names": [o.name for o in selected_objs[:INLINE_OBJECT_LIMIT]],
                "note": "Access all via `acp_ctx.selected_objs` inside `execute_bpy`.",
            }

        # 2. Edit Mesh Mode (live BMesh direct read)
        if active_obj and active_obj.type == "MESH" and active_obj.mode == "EDIT":
            edit_info, edit_badge = self._harvest_edit_mesh(active_obj, commit_snapshot=commit_snapshot)
            if edit_info:
                focus["edit_mesh_selection"] = edit_info
            if edit_badge:
                badges.append(edit_badge)

        # 3. Armature Pose / Edit Mode
        if active_obj and active_obj.type == "ARMATURE" and active_obj.mode in ("POSE", "EDIT"):
            arm_info, arm_badge = self._harvest_armature(active_obj)
            if arm_info:
                focus["armature_selection"] = arm_info
            if arm_badge:
                badges.append(arm_badge)

        # 4. Node Editor (Shader / Geometry Nodes / Compositor)
        node_info, node_badge = self._harvest_node_editor(active_obj)
        if node_info:
            focus["node_editor"] = node_info
        if node_badge:
            badges.append(node_badge)

        # 5. Outliner selected datablocks (skipped during background UI badge polling to avoid temp_override cursor side-effects)
        if not skip_outliner:
            outliner_ids = self._harvest_outliner_ids()
            if outliner_ids:
                focus["outliner_selected_ids"] = outliner_ids

        # 6. Pinned Context Basket
        if self.snapshot_store.pinned_items:
            focus["pinned_items"] = [p.to_dict() for p in self.snapshot_store.pinned_items]
            badges.insert(0, f"📌 已锁定 {len(self.snapshot_store.pinned_items)} 项")

        if not badges:
            badges.append("未选中对象 (全局场景上下文)")

        payload: dict[str, Any] = {
            "schema_version": "1.0",
            "blender_version": bpy.app.version_string,
            "blend_file": bpy.data.filepath or "<unsaved>",
            "scene": {
                "name": scene.name,
                "render_engine": scene.render.engine,
                "frame_current": scene.frame_current,
                "unit_system": scene.unit_settings.system,
                "unit_scale": round(float(scene.unit_settings.scale_length), 4),
            },
            "focus": focus,
        }
        return badges, payload

    def _harvest_edit_mesh(self, obj: Any, commit_snapshot: bool = True) -> tuple[dict[str, Any] | None, str]:
        import bmesh  # type: ignore
        from mathutils import Vector  # type: ignore

        me = obj.data
        if me is None:
            return None, ""
        try:
            bm = bmesh.from_edit_mesh(me)
        except Exception:
            return None, ""

        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        select_mode = [m for m in ("VERT", "EDGE", "FACE") if m in bm.select_mode]
        sel_verts = [v for v in bm.verts if v.select]
        sel_edges = [e for e in bm.edges if e.select]
        sel_faces = [f for f in bm.faces if f.select]

        v_idx = [v.index for v in sel_verts]
        e_idx = [e.index for e in sel_edges]
        f_idx = [f.index for f in sel_faces]

        active_elem = bm.select_history.active
        active_face_idx = active_elem.index if (active_elem is not None and isinstance(active_elem, bmesh.types.BMFace)) else None

        mw = obj.matrix_world
        rot_mat = mw.to_3x3()

        centroid_w = [0.0, 0.0, 0.0]
        aabb_min = [0.0, 0.0, 0.0]
        aabb_max = [0.0, 0.0, 0.0]
        avg_normal_w = [0.0, 0.0, 1.0]
        total_area = 0.0

        if sel_verts:
            w_pts = [mw @ v.co for v in sel_verts]
            xs = [p.x for p in w_pts]
            ys = [p.y for p in w_pts]
            zs = [p.z for p in w_pts]
            aabb_min = [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)]
            aabb_max = [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)]
            c = sum(w_pts, Vector((0.0, 0.0, 0.0))) / len(w_pts)
            centroid_w = _round_vec(c)

        if sel_faces:
            n_acc = Vector((0.0, 0.0, 0.0))
            for f in sel_faces:
                area = f.calc_area()
                total_area += area
                w_n = (rot_mat @ f.normal).normalized() if f.normal.length > 1e-8 else Vector((0.0, 0.0, 1.0))
                n_acc += w_n * max(area, 1e-6)
            if n_acc.length > 1e-8:
                avg_normal_w = _round_vec(n_acc.normalized())
        elif sel_verts:
            n_acc = sum(((rot_mat @ v.normal) for v in sel_verts), Vector((0.0, 0.0, 0.0)))
            if n_acc.length > 1e-8:
                avg_normal_w = _round_vec(n_acc.normalized())

        snap_id = ""
        if commit_snapshot and (v_idx or e_idx or f_idx):
            snap = self.snapshot_store.save_edit_snapshot(
                object_name=obj.name,
                select_mode=select_mode,
                vert_indices=v_idx,
                edge_indices=e_idx,
                face_indices=f_idx,
                active_face_index=active_face_idx,
                centroid_world=centroid_w,
                avg_normal_world=avg_normal_w,
            )
            snap_id = snap.snapshot_id

        info: dict[str, Any] = {
            "snapshot_id": snap_id,
            "select_mode": select_mode,
            "totals": {"verts": len(bm.verts), "edges": len(bm.edges), "faces": len(bm.faces)},
            "selected_counts": {"verts": len(v_idx), "edges": len(e_idx), "faces": len(f_idx)},
            "active_face_index": active_face_idx,
            "selection_geometry_world": {
                "centroid": centroid_w,
                "aabb_min": aabb_min,
                "aabb_max": aabb_max,
                "average_normal": avg_normal_w,
                "total_face_area": round(total_area, 5),
            },
        }
        if len(f_idx) <= INLINE_ELEMENT_LIMIT:
            info["selected_face_indices"] = f_idx
        if len(e_idx) <= INLINE_ELEMENT_LIMIT and ("EDGE" in select_mode or not f_idx):
            info["selected_edge_indices"] = e_idx
        if len(v_idx) <= INLINE_ELEMENT_LIMIT and ("VERT" in select_mode or (not f_idx and not e_idx)):
            info["selected_vert_indices"] = v_idx
        if len(f_idx) > INLINE_ELEMENT_LIMIT or len(v_idx) > INLINE_ELEMENT_LIMIT:
            info["large_selection_hint"] = (
                f"Use `with acp_ctx.edit_bmesh(snapshot_id='{snap_id}') as (bm, sel):` inside `execute_bpy` "
                "to operate directly on the exact selected elements."
            )

        badge_parts = []
        if f_idx:
            badge_parts.append(f"{len(f_idx)} 面")
        if e_idx and ("EDGE" in select_mode or not f_idx):
            badge_parts.append(f"{len(e_idx)} 边")
        if v_idx and ("VERT" in select_mode or (not f_idx and not e_idx)):
            badge_parts.append(f"{len(v_idx)} 点")
        summary_txt = "/".join(badge_parts) if badge_parts else "无选中元素"
        return info, f"✏️ Edit: {summary_txt}"

    @staticmethod
    def _harvest_armature(obj: Any) -> tuple[dict[str, Any] | None, str]:
        mw = obj.matrix_world
        if obj.mode == "POSE" and obj.pose:
            sel_bones = [pb for pb in obj.pose.bones if pb.bone.select]
            active_b = obj.data.bones.active
            bones_data = []
            for pb in sel_bones[:INLINE_BONE_LIMIT]:
                bones_data.append(
                    {
                        "name": pb.name,
                        "parent": pb.parent.name if pb.parent else None,
                        "head_world": _round_vec(mw @ pb.head),
                        "tail_world": _round_vec(mw @ pb.tail),
                        "rotation_mode": pb.rotation_mode,
                        "location": _round_vec(pb.location),
                        "constraints": [{"name": c.name, "type": c.type} for c in pb.constraints],
                    }
                )
            info = {
                "armature_mode": "POSE",
                "active_bone": active_b.name if active_b else None,
                "selected_count": len(sel_bones),
                "selected_pose_bones": bones_data,
            }
            badge = f"🦴 Pose: {len(sel_bones)} 骨骼" + (f" ({active_b.name})" if active_b else "")
            return info, badge

        if obj.mode == "EDIT" and obj.data.edit_bones:
            ebones = [eb for eb in obj.data.edit_bones if eb.select]
            active_eb = obj.data.edit_bones.active
            info = {
                "armature_mode": "EDIT",
                "active_bone": active_eb.name if active_eb else None,
                "selected_count": len(ebones),
                "selected_edit_bones": [
                    {
                        "name": eb.name,
                        "parent": eb.parent.name if eb.parent else None,
                        "head_world": _round_vec(mw @ eb.head),
                        "tail_world": _round_vec(mw @ eb.tail),
                        "roll": round(float(eb.roll), 4),
                    }
                    for eb in ebones[:INLINE_BONE_LIMIT]
                ],
            }
            badge = f"🦴 EditBone: {len(ebones)} 骨骼"
            return info, badge

        return None, ""

    def _harvest_node_editor(self, active_obj: Any) -> tuple[dict[str, Any] | None, str]:
        import bpy  # type: ignore

        tree = None
        owner_desc = ""

        # 1. Scan open NODE_EDITOR areas across windows first
        wm = getattr(bpy.context, "window_manager", None)
        if wm and not bpy.app.background:
            for win in wm.windows:
                screen = win.screen
                if not screen:
                    continue
                for area in screen.areas:
                    if area.type == "NODE_EDITOR":
                        space = area.spaces.active
                        edit_tree = getattr(space, "edit_tree", None) or getattr(space, "node_tree", None)
                        if edit_tree is not None:
                            tree = edit_tree
                            id_from = getattr(space, "id", None)
                            owner_desc = f"{type(id_from).__name__}('{getattr(id_from, 'name', '')}')" if id_from else edit_tree.name
                            break
                if tree is not None:
                    break

        # 2. Fallback: active object's Geometry Nodes modifier or active material node tree (if any nodes are selected)
        if tree is None and active_obj is not None:
            for mod in active_obj.modifiers:
                if mod.type == "NODES" and getattr(mod, "node_group", None):
                    ng = mod.node_group
                    if any(n.select for n in ng.nodes):
                        tree = ng
                        owner_desc = f"bpy.data.node_groups['{ng.name}'] (Modifier '{mod.name}')"
                        break
            if tree is None and active_obj.active_material and active_obj.active_material.node_tree:
                mt = active_obj.active_material.node_tree
                if any(n.select for n in mt.nodes):
                    tree = mt
                    owner_desc = f"bpy.data.materials['{active_obj.active_material.name}'].node_tree"

        if tree is None:
            return None, ""

        sel_nodes = [n for n in tree.nodes if n.select]
        active_node = tree.nodes.active
        if not sel_nodes and active_node is None:
            return None, ""

        def dump_node(n: Any) -> dict[str, Any]:
            inputs = {}
            for s in n.inputs:
                if not s.is_linked and hasattr(s, "default_value"):
                    val = s.default_value
                    try:
                        if hasattr(val, "__iter__") and not isinstance(val, (str, bytes)):
                            inputs[s.identifier] = [round(float(x), 4) if isinstance(x, (int, float)) else str(x) for x in val]
                        else:
                            inputs[s.identifier] = round(float(val), 4) if isinstance(val, float) else val
                    except Exception:
                        inputs[s.identifier] = str(val)
            return {
                "name": n.name,
                "bl_idname": n.bl_idname,
                "type": n.type,
                "label": n.label,
                "inputs": inputs,
            }

        sel_names = {n.name for n in sel_nodes}
        if active_node:
            sel_names.add(active_node.name)

        adjacent_links = [
            {
                "from": f"{lk.from_node.name}.{lk.from_socket.identifier}",
                "to": f"{lk.to_node.name}.{lk.to_socket.identifier}",
            }
            for lk in tree.links
            if lk.from_node.name in sel_names or lk.to_node.name in sel_names
        ]

        info = {
            "tree_name": tree.name,
            "tree_bl_idname": tree.bl_idname,
            "owner": owner_desc,
            "active_node": dump_node(active_node) if active_node else None,
            "selected_nodes": [dump_node(n) for n in sel_nodes[:24]],
            "connected_links": adjacent_links[:40],
        }
        focus_label = active_node.bl_idname if active_node else (sel_nodes[0].bl_idname if sel_nodes else tree.name)
        badge = f"🕸️ Node: {focus_label}" + (f" (+{len(sel_nodes) - 1})" if len(sel_nodes) > 1 else "")
        self._cached_node_ctx = info
        return info, badge

    @staticmethod
    def _harvest_outliner_ids() -> list[dict[str, str]]:
        import bpy  # type: ignore

        if bpy.app.background:
            return []
        wm = getattr(bpy.context, "window_manager", None)
        if not wm:
            return []

        results: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for win in wm.windows:
            if not win.screen:
                continue
            for area in win.screen.areas:
                if area.type != "OUTLINER":
                    continue
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                if region is None:
                    continue
                try:
                    with bpy.context.temp_override(window=win, area=area, region=region):
                        sel_ids = getattr(bpy.context, "selected_ids", None) or []
                        for item in sel_ids[:20]:
                            tname = type(item).__name__
                            iname = getattr(item, "name", "")
                            if iname and (tname, iname) not in seen:
                                seen.add((tname, iname))
                                results.append({"type": tname, "name": iname})
                except Exception:
                    continue
        return results


def capture_viewport_png_base64(max_size: int = 768) -> str | None:
    """Capture a fast OpenGL viewport screenshot in GUI mode and return base64 PNG string."""
    import bpy  # type: ignore

    if bpy.app.background:
        return None

    wm = getattr(bpy.context, "window_manager", None)
    if not wm:
        return None

    target_win = None
    target_area = None
    target_region = None
    for win in wm.windows:
        if not win.screen:
            continue
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                reg = next((r for r in area.regions if r.type == "WINDOW"), None)
                if reg:
                    target_win, target_area, target_region = win, area, reg
                    break
        if target_area:
            break

    if not target_area or not target_region:
        return None

    scene = bpy.context.scene
    render = scene.render

    old_filepath = render.filepath
    old_format = render.image_settings.file_format
    old_res_x = render.resolution_x
    old_res_y = render.resolution_y
    old_pct = render.resolution_percentage

    w = max(64, int(target_region.width))
    h = max(64, int(target_region.height))
    scale = min(1.0, float(max_size) / float(max(w, h)))
    out_w = max(64, int(w * scale))
    out_h = max(64, int(h * scale))

    try:
        with tempfile.TemporaryDirectory(prefix="blender_acp_vp_") as tmp_dir:
            out_path = os.path.join(tmp_dir, "viewport.png")
            render.filepath = out_path
            render.image_settings.file_format = "PNG"
            render.resolution_x = out_w
            render.resolution_y = out_h
            render.resolution_percentage = 100

            with bpy.context.temp_override(window=target_win, area=target_area, region=target_region):
                bpy.ops.render.opengl(write_still=True, view_context=True)

            p = Path(out_path)
            if p.is_file():
                return base64.b64encode(p.read_bytes()).decode("ascii")
    except Exception:
        return None
    finally:
        render.filepath = old_filepath
        try:
            render.image_settings.file_format = old_format
        except Exception:
            pass
        render.resolution_x = old_res_x
        render.resolution_y = old_res_y
        render.resolution_percentage = old_pct

    return None
