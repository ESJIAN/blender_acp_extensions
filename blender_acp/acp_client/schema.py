"""Data models and content-block builders for Agent Client Protocol (ACP v1)."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any


ACP_PROTOCOL_VERSION = 1


@dataclass
class ConfigChoice:
    value: str
    name: str
    description: str = ""


@dataclass
class ConfigOption:
    id: str
    name: str
    category: str
    current_value: str
    options: list[ConfigChoice] = field(default_factory=list)
    source: str = "config_option"  # "config_option" | "models" | "modes"


@dataclass
class PermissionOption:
    option_id: str
    name: str
    kind: str = ""


@dataclass
class PendingPermission:
    request_id: str | int
    session_id: str
    title: str
    kind: str
    detail: str
    options: list[PermissionOption] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)


@dataclass
class ToolCallItem:
    tool_call_id: str
    title: str
    name: str = ""
    kind: str = "other"
    status: str = "pending"
    output_preview: str = ""


@dataclass
class ChatMessage:
    message_id: str
    role: str  # "user" | "assistant" | "system"
    text: str = ""
    thought: str = ""
    context_badges: list[str] = field(default_factory=list)
    tool_calls: list[ToolCallItem] = field(default_factory=list)
    undo_label: str = ""
    undo_steps: int = 0
    is_streaming: bool = False
    stop_reason: str = ""
    created_at: float = field(default_factory=time.time)


def make_text_block(text: str) -> dict[str, Any]:
    return {
        "type": "text",
        "text": text,
    }


def make_embedded_resource_block(
    uri: str,
    text: str,
    mime_type: str = "application/json",
) -> dict[str, Any]:
    return {
        "type": "resource",
        "resource": {
            "uri": uri,
            "mimeType": mime_type,
            "text": text,
        },
    }


def make_resource_link_block(
    uri: str,
    name: str = "Blender Selection Context",
    description: str = "Live mouse-selected objects, mesh elements, and nodes in Blender",
    mime_type: str = "application/json",
) -> dict[str, Any]:
    return {
        "type": "resource_link",
        "uri": uri,
        "name": name,
        "description": description,
        "mimeType": mime_type,
    }


def make_image_block(base64_data: str, mime_type: str = "image/png") -> dict[str, Any]:
    return {
        "type": "image",
        "data": base64_data,
        "mimeType": mime_type,
    }


def parse_config_options_from_session(result: dict[str, Any]) -> list[ConfigOption]:
    """Extract dynamic session selectors from ACP session/new response."""
    parsed: list[ConfigOption] = []
    seen_categories: set[str] = set()

    raw_opts = result.get("configOptions") or result.get("config_options") or []
    for item in raw_opts:
        if not isinstance(item, dict):
            continue
        opt_id = str(item.get("id") or "")
        if not opt_id:
            continue
        category = str(item.get("category") or opt_id)
        choices: list[ConfigChoice] = []
        for ch in item.get("options") or []:
            if isinstance(ch, dict) and ch.get("value") is not None:
                choices.append(
                    ConfigChoice(
                        value=str(ch["value"]),
                        name=str(ch.get("name") or ch["value"]),
                        description=str(ch.get("description") or ""),
                    )
                )
        if choices:
            current = str(item.get("currentValue") or item.get("current_value") or choices[0].value)
            parsed.append(
                ConfigOption(
                    id=opt_id,
                    name=str(item.get("name") or opt_id),
                    category=category,
                    current_value=current,
                    options=choices,
                    source="config_option",
                )
            )
            seen_categories.add(category)

    # Fallback for agents advertising legacy `models` / `modes` without `configOptions`
    models_obj = result.get("models")
    if isinstance(models_obj, dict) and "model" not in seen_categories:
        avail = models_obj.get("availableModels") or models_obj.get("available_models") or []
        choices = [
            ConfigChoice(
                value=str(m.get("modelId") or m.get("model_id")),
                name=str(m.get("name") or m.get("modelId") or m.get("model_id")),
                description=str(m.get("description") or ""),
            )
            for m in avail
            if isinstance(m, dict) and (m.get("modelId") or m.get("model_id"))
        ]
        if choices:
            curr = str(models_obj.get("currentModelId") or models_obj.get("current_model_id") or choices[0].value)
            parsed.append(
                ConfigOption(
                    id="model",
                    name="Model",
                    category="model",
                    current_value=curr,
                    options=choices,
                    source="models",
                )
            )

    modes_obj = result.get("modes")
    if isinstance(modes_obj, dict) and "mode" not in seen_categories:
        avail = modes_obj.get("availableModes") or modes_obj.get("available_modes") or []
        choices = [
            ConfigChoice(
                value=str(m.get("id")),
                name=str(m.get("name") or m.get("id")),
                description=str(m.get("description") or ""),
            )
            for m in avail
            if isinstance(m, dict) and m.get("id")
        ]
        if choices:
            curr = str(modes_obj.get("currentModeId") or modes_obj.get("current_mode_id") or choices[0].value)
            parsed.append(
                ConfigOption(
                    id="mode",
                    name="Mode",
                    category="mode",
                    current_value=curr,
                    options=choices,
                    source="modes",
                )
            )

    return parsed
