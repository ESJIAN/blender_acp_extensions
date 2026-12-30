"""Main-thread command queue, atomic Undo checkpoints, and Scene Diff computation for Blender."""

from __future__ import annotations

from dataclasses import dataclass
import queue
import threading
from typing import Any, Callable


@dataclass
class _QueuedTask:
    fn: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    done: threading.Event
    result: Any = None
    error: BaseException | None = None


class MainThreadExecutor:
    """Dispatches `bpy` operations safely onto Blender's main thread via `bpy.app.timers`."""

    def __init__(self, on_undo_pushed: Callable[[str], None] | None = None) -> None:
        self._queue: queue.Queue[_QueuedTask] = queue.Queue()
        self._main_thread_id: int = threading.main_thread().ident or 0
        self.on_undo_pushed = on_undo_pushed

    def bind_current_as_main_thread(self) -> None:
        self._main_thread_id = threading.get_ident()

    @property
    def is_main_thread(self) -> bool:
        return threading.get_ident() == self._main_thread_id

    def submit(self, fn: Callable[..., Any], *args: Any, timeout: float = 60.0, **kwargs: Any) -> Any:
        """Execute `fn(*args, **kwargs)` on Blender's main thread and return its result."""
        if self.is_main_thread:
            return fn(*args, **kwargs)

        task = _QueuedTask(fn=fn, args=args, kwargs=kwargs, done=threading.Event())
        self._queue.put(task)
        if not task.done.wait(timeout=timeout):
            raise TimeoutError(f"Timed out waiting {timeout}s for Blender main thread execution")
        if task.error is not None:
            raise task.error
        return task.result

    def drain(self, max_items: int = 24) -> int:
        """Process queued tasks on the main thread. Returns number of processed tasks."""
        processed = 0
        while processed < max_items:
            try:
                task = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                task.result = task.fn(*task.args, **task.kwargs)
            except BaseException as exc:
                task.error = exc
            finally:
                task.done.set()
            processed += 1
        return processed

    def push_undo_step(self, label: str) -> bool:
        """Push an atomic Blender Undo step safely (must be called on main thread)."""
        try:
            import bpy  # type: ignore

            # Ensure global undo is enabled so headless / factory-startup sessions also track steps when supported
            try:
                bpy.context.preferences.edit.use_global_undo = True
            except Exception:
                pass
            bpy.ops.ed.undo_push(message=label[:60])
            if self.on_undo_pushed:
                self.on_undo_pushed(label)
            return True
        except Exception:
            return False


def capture_scene_signature() -> dict[str, Any]:
    """Capture a lightweight structural signature of the active Blender scene for diffing."""
    try:
        import bpy  # type: ignore
    except ImportError:
        return {}

    scene = getattr(bpy.context, "scene", None)
    if scene is None:
        return {}

    active = getattr(bpy.context.view_layer.objects, "active", None)
    objs: dict[str, dict[str, Any]] = {}
    for obj in scene.objects:
        entry: dict[str, Any] = {
            "type": obj.type,
            "loc": [round(v, 4) for v in obj.location],
            "rot": [round(v, 4) for v in obj.rotation_euler],
            "scale": [round(v, 4) for v in obj.scale],
            "mods": len(obj.modifiers),
            "mats": len(obj.material_slots),
        }
        if obj.type == "MESH" and obj.data is not None:
            if obj.mode == "EDIT":
                try:
                    import bmesh  # type: ignore

                    bm = bmesh.from_edit_mesh(obj.data)
                    entry["mesh"] = (len(bm.verts), len(bm.edges), len(bm.faces))
                except Exception:
                    entry["mesh"] = (len(obj.data.vertices), len(obj.data.edges), len(obj.data.polygons))
            else:
                entry["mesh"] = (len(obj.data.vertices), len(obj.data.edges), len(obj.data.polygons))
        objs[obj.name] = entry

    return {
        "active": active.name if active else None,
        "mode": active.mode if active else "OBJECT",
        "objects": objs,
        "materials_count": len(bpy.data.materials),
        "node_groups_count": len(bpy.data.node_groups),
    }


def compute_scene_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compute a concise human- and LLM-readable diff between two scene signatures."""
    if not before or not after:
        return {}

    b_objs: dict[str, dict[str, Any]] = before.get("objects", {})
    a_objs: dict[str, dict[str, Any]] = after.get("objects", {})

    added = sorted(set(a_objs.keys()) - set(b_objs.keys()))
    removed = sorted(set(b_objs.keys()) - set(a_objs.keys()))
    modified: list[dict[str, Any]] = []

    for name in sorted(set(a_objs.keys()) & set(b_objs.keys())):
        b_item = b_objs[name]
        a_item = a_objs[name]
        changes: dict[str, Any] = {}
        if b_item.get("loc") != a_item.get("loc"):
            changes["location"] = a_item.get("loc")
        if b_item.get("rot") != a_item.get("rot"):
            changes["rotation"] = a_item.get("rot")
        if b_item.get("scale") != a_item.get("scale"):
            changes["scale"] = a_item.get("scale")
        if b_item.get("mods") != a_item.get("mods"):
            changes["modifiers_count"] = f"{b_item.get('mods')} -> {a_item.get('mods')}"
        if b_item.get("mats") != a_item.get("mats"):
            changes["materials_count"] = f"{b_item.get('mats')} -> {a_item.get('mats')}"
        if b_item.get("mesh") != a_item.get("mesh"):
            bv, be, bf = b_item.get("mesh", (0, 0, 0))
            av, ae, af = a_item.get("mesh", (0, 0, 0))
            changes["topology"] = {
                "verts": f"{bv} ({av - bv:+d})",
                "edges": f"{be} ({ae - be:+d})",
                "faces": f"{bf} ({af - bf:+d})",
            }
        if changes:
            modified.append({"object": name, "changes": changes})

    diff: dict[str, Any] = {}
    if added:
        diff["added_objects"] = added[:30]
    if removed:
        diff["removed_objects"] = removed[:30]
    if modified:
        diff["modified_objects"] = modified[:30]
    if before.get("active") != after.get("active"):
        diff["active_object"] = f"{before.get('active')} -> {after.get('active')}"
    if before.get("mode") != after.get("mode"):
        diff["mode"] = f"{before.get('mode')} -> {after.get('mode')}"
    mat_delta = int(after.get("materials_count", 0)) - int(before.get("materials_count", 0))
    if mat_delta != 0:
        diff["materials_delta"] = f"{mat_delta:+d}"
    ng_delta = int(after.get("node_groups_count", 0)) - int(before.get("node_groups_count", 0))
    if ng_delta != 0:
        diff["node_groups_delta"] = f"{ng_delta:+d}"

    return diff
