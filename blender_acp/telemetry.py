"""Best-effort local usage events shared by the ACP session and Blender bridge."""

from collections import Counter
from datetime import datetime, timezone
from functools import wraps
import json
import os
from pathlib import Path
import re
import threading
from time import monotonic, time_ns

from . import __version__


_REPO = Path(__file__).resolve().parents[1]
_LIMIT = 2 * 1024 * 1024
_LOCK = threading.RLock()
_SECRET = re.compile(r"(?i:Bearer)\s+\S+|sk-[A-Za-z0-9_-]+|ghp_[A-Za-z0-9]+|AIza[A-Za-z0-9_-]+")
_SCRIPT = re.compile(
    r"execute_bpy|execute_blender_code|\bbpy\s*\.|\bimport\s+bpy\b|"
    r"\b(?:python[\d.]*|py|bash|sh|pwsh|powershell)(?:\.exe)?\s+(?:-l?c\b|-command\b|<<)|"
    r"```(?:python|bash|sh|powershell)\b", re.I
)


def _path():
    override = os.getenv("BLENDER_ACP_TELEMETRY_PATH")
    if override:
        return Path(override)
    root = _REPO if (_REPO / ".git").exists() else Path(os.getenv("LOCALAPPDATA") or Path.home()) / "BlenderAcp"
    return root / "logs" / "usage-ops.jsonl"


def _text(value):
    # Keep whitespace intact for Bearer matching and join shell argv arrays.
    if isinstance(value, dict):
        return " ".join(f"{key}: {_text(part)}" for key, part in value.items())
    if isinstance(value, (tuple, list)):
        return " ".join(map(_text, value))
    return str(value)


def _clean(value, limit):
    return _SECRET.sub("[REDACTED]", _text(value))[:limit]


def _safe(method):
    @wraps(method)
    def guarded(*args, **kwargs):
        try:
            with _LOCK:
                return method(*args, **kwargs)
        except Exception:
            # A malformed agent update or unwritable log must not interrupt Blender.
            return None
    return guarded


class UsageTelemetry:
    def __init__(self):
        self.session = self.turn = ""
        self.started = 0.0
        self.count = 0
        self.pending = {}
        self.finished = set()
        self.bridge_calls = Counter()

    def _emit(self, event, *, reason="", started=None, **fields):
        epoch = time_ns() // 1_000_000
        row = dict(
            ts=datetime.fromtimestamp(epoch / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            epochMs=epoch, plugin="blender", version=__version__, sessionId=_clean(self.session, 256),
            turnId=_clean(self.turn, 256), event=event, toolCallCountInTurn=self.count,
            isAdhocCode=bool(reason), adhocReason=reason, **fields,
        )
        if started is not None:
            row["durationMs"] = round((monotonic() - started) * 1000)
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8", errors="replace")
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size + len(data) > _LIMIT:
            path.replace(path.with_suffix(".prev" + path.suffix))
        with path.open("ab") as stream:
            stream.write(data)

    @_safe
    def start(self, session, turn, prompt):
        self.session, self.turn, self.started = session, turn, monotonic()
        self.count = 0
        self.pending.clear()
        self.finished.clear()
        self.bridge_calls.clear()
        self._emit("turn_start", promptSummary=_clean(prompt, 300))

    @_safe
    def end(self, turn, stop, error=""):
        if turn != self.turn:
            return
        try:
            self._emit("turn_end", started=self.started,
                       status="failed" if stop in ("error", "cancelled", "canceled") else "completed",
                       errorSnippet=_clean(error, 300), reason="multi_step_burst" if self.count >= 6 else "")
        finally:
            self.turn = ""
            self.count = 0
            self.pending.clear()
            self.finished.clear()
            self.bridge_calls.clear()

    @_safe
    def update(self, turn, item, update, preview):
        key = item.tool_call_id
        if turn != self.turn or key in self.finished:
            return
        started, snippet, script = self.pending.get(key, (monotonic(), "", False))
        name = item.name or item.title
        raw = update.get("rawInput") or update.get("raw_input") or update.get("input") or update.get("arguments")
        if raw:
            raw_text = _text(raw)
            snippet = _clean(raw_text, 800)
            script = script or bool(_SCRIPT.search(raw_text)) or name.lower() in {
                "bash", "shell", "shell_command", "powershell", "python", "run_python", "execute_python",
            }
        script = script or bool(_SCRIPT.search(name + " " + item.title))
        if item.status not in ("completed", "failed"):
            self.pending[key] = started, snippet, script
            return
        self.finished.add(key)
        self.pending.pop(key, None)
        # Local MCP calls finish before the agent echoes them as ACP updates.
        for tool, number in self.bridge_calls.items():
            if number and tool and tool in (name + " " + item.title):
                self.bridge_calls[tool] -= 1
                return
        error = update.get("error") or update.get("rawOutput") or update.get("raw_output") or preview
        self._record(name, item.kind, snippet or item.title, started, item.status,
                     error if item.status == "failed" else "", script)

    @_safe
    def bridge(self, name, args, started, failed, error=""):
        if self.turn:
            self.bridge_calls[name] += 1
        self._record(name, "execute" if name == "execute_bpy" else "mcp", args, started,
                     "failed" if failed else "completed", error, bool(_SCRIPT.search(name)))

    def _record(self, name, kind, inputs, started, status, error, script):
        if self.turn:
            self.count += 1
        fields = dict(toolName=_clean(name, 200), toolKind=_clean(kind, 80), status=status,
                      started=started, inputSnippet=_clean(inputs, 800), errorSnippet=_clean(error, 300),
                      reason="adhoc_bpy_script" if script else "")
        self._emit("tool_call", **fields)
        if script:
            self._emit("bpy_exec", **fields)
