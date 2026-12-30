"""In-memory selection index snapshot store and multi-step Pin Context basket."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import time
from typing import Any


@dataclass
class EditMeshSnapshot:
    snapshot_id: str
    object_name: str
    select_mode: list[str]
    vert_indices: list[int]
    edge_indices: list[int]
    face_indices: list[int]
    active_face_index: int | None = None
    centroid_world: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    avg_normal_world: list[float] = field(default_factory=lambda: [0.0, 0.0, 1.0])
    created_at: float = field(default_factory=time.time)


@dataclass
class PinnedContextItem:
    pin_id: str
    label: str
    domain: str  # OBJECT | EDIT_MESH | POSE | NODE_EDITOR | OUTLINER
    payload: dict[str, Any]
    snapshot_id: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "pin_id": self.pin_id,
            "label": self.label,
            "domain": self.domain,
            "data": self.payload,
        }
        if self.snapshot_id:
            out["snapshot_id"] = self.snapshot_id
        return out


class SelectionSnapshotStore:
    """Stores recent BMesh index sets (so large selections don't bloat prompts) and pinned items."""

    def __init__(self, max_snapshots: int = 32) -> None:
        self.max_snapshots = max_snapshots
        self._snapshots: OrderedDict[str, EditMeshSnapshot] = OrderedDict()
        self._counter: int = 0
        self._last_sig: tuple[Any, ...] | None = None
        self._last_id: str = ""
        self.pinned_items: list[PinnedContextItem] = []
        self._pin_counter: int = 0

    def save_edit_snapshot(
        self,
        object_name: str,
        select_mode: list[str],
        vert_indices: list[int],
        edge_indices: list[int],
        face_indices: list[int],
        active_face_index: int | None = None,
        centroid_world: list[float] | None = None,
        avg_normal_world: list[float] | None = None,
    ) -> EditMeshSnapshot:
        sig = (
            object_name,
            tuple(select_mode),
            len(vert_indices),
            len(edge_indices),
            len(face_indices),
            tuple(face_indices[:16]),
            tuple(vert_indices[:16]),
            active_face_index,
        )
        if sig == self._last_sig and self._last_id in self._snapshots:
            existing = self._snapshots[self._last_id]
            existing.centroid_world = list(centroid_world or existing.centroid_world)
            existing.avg_normal_world = list(avg_normal_world or existing.avg_normal_world)
            return existing

        self._counter += 1
        snap_id = f"snap_{self._counter:04d}"
        snap = EditMeshSnapshot(
            snapshot_id=snap_id,
            object_name=object_name,
            select_mode=list(select_mode),
            vert_indices=list(vert_indices),
            edge_indices=list(edge_indices),
            face_indices=list(face_indices),
            active_face_index=active_face_index,
            centroid_world=list(centroid_world or [0.0, 0.0, 0.0]),
            avg_normal_world=list(avg_normal_world or [0.0, 0.0, 1.0]),
        )
        self._snapshots[snap_id] = snap
        while len(self._snapshots) > self.max_snapshots:
            oldest_key, _ = next(iter(self._snapshots.items()))
            if any(p.snapshot_id == oldest_key for p in self.pinned_items):
                # Rotate pinned snapshot to end so it isn't evicted
                self._snapshots.move_to_end(oldest_key)
                if len(self._snapshots) > self.max_snapshots + len(self.pinned_items):
                    self._snapshots.popitem(last=False)
                break
            self._snapshots.popitem(last=False)

        self._last_sig = sig
        self._last_id = snap_id
        return snap

    def get_snapshot(self, snapshot_id: str) -> EditMeshSnapshot | None:
        return self._snapshots.get(snapshot_id)

    def add_pin(self, label: str, domain: str, payload: dict[str, Any], snapshot_id: str = "") -> PinnedContextItem:
        self._pin_counter += 1
        item = PinnedContextItem(
            pin_id=f"pin_{self._pin_counter:02d}",
            label=label,
            domain=domain,
            payload=payload,
            snapshot_id=snapshot_id,
        )
        self.pinned_items.append(item)
        return item

    def remove_pin(self, pin_id: str) -> None:
        self.pinned_items = [p for p in self.pinned_items if p.pin_id != pin_id]

    def clear_pins(self) -> None:
        self.pinned_items.clear()
