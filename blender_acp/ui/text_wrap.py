"""CJK-aware pixel and character-width line wrapping for Blender UILayout panels."""

from __future__ import annotations

from collections import OrderedDict
import unicodedata


_WRAP_CACHE: OrderedDict[tuple[str, int], list[str]] = OrderedDict()
_MAX_WRAP_CACHE = 512


def _char_visual_units(ch: str) -> float:
    if ch == "\t":
        return 4.0
    eaw = unicodedata.east_asian_width(ch)
    if eaw in ("W", "F"):
        return 1.85
    return 1.0


def _measure_px(text: str, font_id: int = 0) -> float:
    try:
        import blf  # type: ignore

        w, _ = blf.dimensions(font_id, text)
        if w > 0:
            return float(w)
    except Exception:
        pass
    # Fallback estimation (~7.2px per ASCII unit) when running headless or outside Blender
    return sum(_char_visual_units(c) for c in text) * 7.2


def wrap_text_for_width(text: str, region_width_px: int = 320, reserve_px: int = 44) -> list[str]:
    """Wrap mixed CJK/English text cleanly to fit inside a Blender N-Panel box."""
    if not text:
        return [""]

    usable_px = max(110, int(region_width_px) - int(reserve_px))
    bucket_px = (usable_px // 16) * 16
    cache_key = (text, bucket_px)
    cached = _WRAP_CACHE.get(cache_key)
    if cached is not None:
        _WRAP_CACHE.move_to_end(cache_key)
        return cached

    out_lines: list[str] = []
    for raw_para in text.splitlines():
        para = raw_para.rstrip()
        if not para:
            out_lines.append("")
            continue

        current = ""
        i = 0
        n = len(para)
        while i < n:
            ch = para[i]
            # Keep ASCII words grouped together for natural English word-wrapping
            if ch.isascii() and not ch.isspace():
                j = i + 1
                while j < n and para[j].isascii() and not para[j].isspace():
                    j += 1
                token = para[i:j]
                i = j
            else:
                token = ch
                i += 1

            candidate = current + token
            if not current or _measure_px(candidate) <= bucket_px:
                current = candidate
            else:
                if current.strip():
                    out_lines.append(current.rstrip())
                # If a single long ASCII token exceeds usable width, slice it safely
                if _measure_px(token) > bucket_px:
                    chunk = ""
                    for c in token:
                        if chunk and _measure_px(chunk + c) > bucket_px:
                            out_lines.append(chunk)
                            chunk = c
                        else:
                            chunk += c
                    current = chunk
                else:
                    current = token.lstrip()

        if current:
            out_lines.append(current.rstrip())

    if not out_lines:
        out_lines = [""]

    _WRAP_CACHE[cache_key] = out_lines
    while len(_WRAP_CACHE) > _MAX_WRAP_CACHE:
        _WRAP_CACHE.popitem(last=False)
    return out_lines
