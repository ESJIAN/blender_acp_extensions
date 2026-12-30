"""Protocol-adaptive ACP content block packer for Blender selection context and viewport images."""

from __future__ import annotations

import json
from typing import Any

from ..acp_client.schema import (
    make_embedded_resource_block,
    make_image_block,
    make_resource_link_block,
    make_text_block,
)


SELECTION_URI = "blender://current/selection_context.json"


def pack_prompt_with_context(
    user_text: str,
    selection_payload: dict[str, Any] | None,
    prompt_capabilities: dict[str, Any] | None = None,
    include_selection: bool = True,
    viewport_png_b64: str | None = None,
) -> list[dict[str, Any]]:
    """Pack user prompt + live Blender selection context + optional viewport image into ACP blocks."""
    caps = prompt_capabilities or {}
    supports_embedded = bool(caps.get("embeddedContext") or caps.get("embedded_context"))
    supports_image = bool(caps.get("image"))

    blocks: list[dict[str, Any]] = []
    final_text = user_text.strip()

    if include_selection and selection_payload:
        json_str = json.dumps(selection_payload, ensure_ascii=False, indent=2)
        if supports_embedded:
            blocks.append(
                make_embedded_resource_block(
                    uri=SELECTION_URI,
                    text=json_str,
                    mime_type="application/json",
                )
            )
        else:
            # Universal ACP v1 baseline: ResourceLink + inline structured XML block for zero-round-trip accuracy
            blocks.append(
                make_resource_link_block(
                    uri=SELECTION_URI,
                    name="Blender Selection Context",
                    mime_type="application/json",
                )
            )
            compact_json = json.dumps(selection_payload, ensure_ascii=False)
            final_text = f"<blender_selection_context>\n{compact_json}\n</blender_selection_context>\n\n{final_text}"

    if viewport_png_b64 and supports_image:
        blocks.append(make_image_block(viewport_png_b64, mime_type="image/png"))

    blocks.append(make_text_block(final_text))
    return blocks
