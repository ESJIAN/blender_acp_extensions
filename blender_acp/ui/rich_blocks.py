"""Streaming-fault-tolerant lightweight Markdown + basic HTML AST parser for Blender UILayout.

Transforms raw Markdown and low-level HTML tags (`<details>`, `<summary>`, `<pre><code>`,
`<table>`, `<ul>/<ol>/<li>`, `<b>/<strong>/<em>/<code>/<br>/<p>/<a href>`, `<blockquote>`)
into structured Blender-native block descriptors with zero raw formatting noise.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import html
import re
from typing import Union


@dataclass
class HeadingBlock:
    level: int
    text: str


@dataclass
class ParagraphBlock:
    text: str
    links: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class CodeBlock:
    language: str
    code: str
    block_key: str
    is_closed: bool = True


@dataclass
class DetailsBlock:
    summary: str
    children: list["AstBlock"]
    block_key: str
    default_open: bool = False


@dataclass
class ListItem:
    indent: int
    bullet: str
    text: str
    links: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class ListBlock:
    ordered: bool
    items: list[ListItem] = field(default_factory=list)


@dataclass
class TableBlock:
    headers: list[str]
    rows: list[list[str]]


@dataclass
class AlertBlock:
    kind: str  # NOTE | TIP | IMPORTANT | WARNING | CAUTION | QUOTE
    text: str
    links: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class HorizontalRuleBlock:
    pass


AstBlock = Union[
    HeadingBlock,
    ParagraphBlock,
    CodeBlock,
    DetailsBlock,
    ListBlock,
    TableBlock,
    AlertBlock,
    HorizontalRuleBlock,
]


_RE_TRAILING_INCOMPLETE_TAG = re.compile(r"<[a-zA-Z/!][^>\n]{0,80}$")
_RE_HTML_LINK = re.compile(r"""<a\s+[^>]*?href=["']([^"']+)["'][^>]*>(.*?)</a>""", re.IGNORECASE | re.DOTALL)
_RE_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+|file:///[^\s)]+)\)")
_RE_HTML_CODE_INLINE = re.compile(r"<code[^>]*>(.*?)</code>", re.IGNORECASE | re.DOTALL)
_RE_MD_CODE_INLINE = re.compile(r"`([^`\n]+)`")
_RE_HTML_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_RE_HTML_P_CLOSE = re.compile(r"</p\s*>", re.IGNORECASE)
_RE_ANY_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_RE_BOLD_ITALIC = [
    re.compile(r"\*\*\*(.+?)\*\*\*"),
    re.compile(r"\*\*(.+?)\*\*"),
    re.compile(r"__(.+?)__"),
    re.compile(r"(?<!\w)\*([^*\n]+?)\*(?!\w)"),
    re.compile(r"~~(.+?)~~"),
]

_RE_HTML_HEADING = re.compile(r"^\s*<h([1-6])[^>]*>(.*?)</h\1>\s*$", re.IGNORECASE | re.DOTALL)
_RE_MD_HEADING = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
_RE_HR = re.compile(r"^\s*(?:---+|===+|\*\*\*+|<hr\s*/?>)\s*$", re.IGNORECASE)
_RE_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})\s*([a-zA-Z0-9_+-]*)\s*$")
_RE_LIST_ITEM = re.compile(r"^(\s*)(?:([-*+•])|(\d+)[.)])\s+(.+)$")
_RE_ALERT_TAG = re.compile(r"^\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$", re.IGNORECASE)


def sanitize_inline(raw: str) -> tuple[str, list[tuple[str, str]]]:
    """Strip inline Markdown & low-level HTML tags cleanly, returning `(clean_text, [(label, url), ...])`."""
    if not raw:
        return "", []

    links: list[tuple[str, str]] = []
    text = _RE_TRAILING_INCOMPLETE_TAG.sub("", raw)

    # 1. Line breaks & paragraph boundaries
    text = _RE_HTML_BR.sub("\n", text)
    text = _RE_HTML_P_CLOSE.sub("\n", text)

    # 2. Extract HTML <a href="...">label</a>
    def _sub_html_link(m: re.Match[str]) -> str:
        url = html.unescape(m.group(1).strip())
        inner = _RE_ANY_HTML_TAG.sub("", m.group(2)).strip() or url
        label = html.unescape(inner)
        links.append((label, url))
        return f"{label} ↗"

    text = _RE_HTML_LINK.sub(_sub_html_link, text)

    # 3. Extract Markdown [label](url)
    def _sub_md_link(m: re.Match[str]) -> str:
        label = m.group(1).strip()
        url = m.group(2).strip()
        links.append((label, url))
        return f"{label} ↗"

    text = _RE_MD_LINK.sub(_sub_md_link, text)

    # 4. Format inline <code> and `code` with subtle visual brackets instead of raw backticks/tags
    def _sub_code(m: re.Match[str]) -> str:
        inner = html.unescape(m.group(1).strip())
        return f"「{inner}」" if inner else ""

    text = _RE_HTML_CODE_INLINE.sub(_sub_code, text)
    text = _RE_MD_CODE_INLINE.sub(_sub_code, text)

    # 5. Strip remaining HTML tags (<b>, <strong>, <i>, <em>, <span>, <div>, etc.)
    text = _RE_ANY_HTML_TAG.sub("", text)

    # 6. Strip Markdown bold / italic / strikethrough markers
    for pat in _RE_BOLD_ITALIC:
        text = pat.sub(r"\1", text)
    # Clean stray unclosed `**` at end of streaming token
    if text.endswith("**"):
        text = text[:-2]

    # 7. Unescape HTML entities (&lt;, &gt;, &amp;, &nbsp;, etc.)
    text = html.unescape(text).replace("\xa0", " ")
    return text.strip(), links


def _normalize_html_containers(raw: str) -> str:
    """Normalize multi-line low-level HTML blocks (<pre><code>, <table>, <ul>/<ol>, <blockquote>) into line-oriented tokens."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    # Strip trailing incomplete HTML tag during streaming
    text = _RE_TRAILING_INCOMPLETE_TAG.sub("", text)

    # Convert <pre><code class="language-py">...</code></pre> (including unclosed streaming <pre>) into fenced blocks
    def _replace_pre(m: re.Match[str]) -> str:
        attrs = m.group(1) or ""
        body = m.group(2) or ""
        lang_match = re.search(r"""(?:language-|lang=["'])([a-zA-Z0-9_+-]+)""", attrs, re.IGNORECASE)
        lang = lang_match.group(1) if lang_match else ""
        body = re.sub(r"^\s*<code[^>]*>", "", body, flags=re.IGNORECASE)
        body = re.sub(r"</code>\s*$", "", body, flags=re.IGNORECASE)
        body = html.unescape(body.strip("\n"))
        return f"\n```{lang}\n{body}\n```\n"

    text = re.sub(r"<pre([^>]*)>(.*?)(?:</pre>|$)", _replace_pre, text, flags=re.IGNORECASE | re.DOTALL)

    # Convert HTML <blockquote>...</blockquote> into `> ` lines
    def _replace_bq(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        quoted = "\n".join(f"> {ln}" for ln in inner.splitlines())
        return f"\n{quoted}\n"

    text = re.sub(r"<blockquote[^>]*>(.*?)(?:</blockquote>|$)", _replace_bq, text, flags=re.IGNORECASE | re.DOTALL)

    # Convert HTML <ul>/<ol>/<li>... into Markdown list lines
    def _replace_html_list(m: re.Match[str]) -> str:
        tag = m.group(1).lower()
        body = m.group(2)
        items = re.findall(r"<li[^>]*>(.*?)(?:</li>|(?=<li)|$)", body, flags=re.IGNORECASE | re.DOTALL)
        out = []
        for idx, it in enumerate(items, 1):
            clean_it = " ".join(ln.strip() for ln in it.strip().splitlines() if ln.strip())
            if not clean_it:
                continue
            prefix = f"{idx}. " if tag == "ol" else "- "
            out.append(prefix + clean_it)
        return "\n" + "\n".join(out) + "\n" if out else ""

    text = re.sub(r"<(ul|ol)[^>]*>(.*?)(?:</\1>|$)", _replace_html_list, text, flags=re.IGNORECASE | re.DOTALL)

    # Convert HTML <table>...</table> into pipe table rows
    def _replace_html_table(m: re.Match[str]) -> str:
        body = m.group(1)
        trs = re.findall(r"<tr[^>]*>(.*?)(?:</tr>|(?=<tr)|$)", body, flags=re.IGNORECASE | re.DOTALL)
        md_rows: list[str] = []
        header_emitted = False
        for tr in trs:
            cells = re.findall(r"<(th|td)[^>]*>(.*?)</\1>", tr, flags=re.IGNORECASE | re.DOTALL)
            if not cells:
                continue
            vals = [" ".join(c[1].splitlines()).strip() for c in cells]
            md_rows.append("| " + " | ".join(vals) + " |")
            if not header_emitted:
                md_rows.append("| " + " | ".join("---" for _ in vals) + " |")
                header_emitted = True
        return "\n" + "\n".join(md_rows) + "\n" if md_rows else ""

    text = re.sub(r"<table[^>]*>(.*?)(?:</table>|$)", _replace_html_table, text, flags=re.IGNORECASE | re.DOTALL)
    return text


def parse_rich_blocks(raw_text: str, message_id: str = "msg") -> list[AstBlock]:
    """Parse streaming Markdown + low-level HTML into structured Blender UILayout blocks."""
    if not raw_text or not raw_text.strip():
        return []

    # Handle <details><summary>...</summary>...</details> (including unclosed streaming <details>)
    blocks: list[AstBlock] = []
    pos = 0
    details_idx = 0
    details_pat = re.compile(r"<details(\s+[^>]*)?>", re.IGNORECASE)

    while pos < len(raw_text):
        m = details_pat.search(raw_text, pos)
        if not m:
            blocks.extend(_parse_segment(raw_text[pos:], f"{message_id}_seg{pos}"))
            break

        if m.start() > pos:
            blocks.extend(_parse_segment(raw_text[pos : m.start()], f"{message_id}_seg{pos}"))

        attrs = m.group(1) or ""
        default_open = "open" in attrs.lower()
        close_m = re.search(r"</details\s*>", raw_text[m.end() :], re.IGNORECASE)
        if close_m:
            inner = raw_text[m.end() : m.end() + close_m.start()]
            pos = m.end() + close_m.end()
        else:
            # Streaming fault-tolerance: virtual close at end of current text
            inner = raw_text[m.end() :]
            pos = len(raw_text)

        sum_m = re.search(r"<summary[^>]*>(.*?)</summary\s*>", inner, re.IGNORECASE | re.DOTALL)
        if sum_m:
            summary_clean, _ = sanitize_inline(sum_m.group(1))
            rest_body = inner[: sum_m.start()] + inner[sum_m.end() :]
        else:
            summary_clean = "展开详情"
            rest_body = inner

        details_idx += 1
        d_key = f"{message_id}_details_{details_idx}"
        child_blocks = _parse_segment(rest_body, d_key)
        blocks.append(
            DetailsBlock(
                summary=summary_clean or "展开详情",
                children=child_blocks,
                block_key=d_key,
                default_open=default_open,
            )
        )

    return blocks


def _is_table_divider(line: str) -> bool:
    stripped = line.strip()
    if "|" not in stripped:
        return False
    cells = [c.strip() for c in stripped.strip("|").split("|")]
    return bool(cells) and all(bool(re.match(r"^:?-{2,}:?$", c)) for c in cells)


def _split_pipe_row(line: str) -> list[str]:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return [sanitize_inline(c)[0] for c in cells]


def _parse_segment(segment: str, key_prefix: str) -> list[AstBlock]:
    norm = _normalize_html_containers(segment)
    lines = norm.split("\n")
    blocks: list[AstBlock] = []

    i = 0
    n = len(lines)
    code_idx = 0
    para_acc: list[str] = []

    def flush_para() -> None:
        if not para_acc:
            return
        joined = "\n".join(para_acc).strip()
        para_acc.clear()
        if not joined:
            return
        clean, links = sanitize_inline(joined)
        if clean or links:
            blocks.append(ParagraphBlock(text=clean, links=links))

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 1. Blank line
        if not stripped:
            flush_para()
            i += 1
            continue

        # 2. Fenced Code Block (```lang ... ```)
        fence_m = _RE_FENCE_OPEN.match(line)
        if fence_m:
            flush_para()
            marker_char = fence_m.group(1)[0]
            marker_len = len(fence_m.group(1))
            lang = (fence_m.group(2) or "").strip().lower()
            code_lines: list[str] = []
            i += 1
            is_closed = False
            while i < n:
                cl = lines[i]
                if re.match(rf"^\s*{re.escape(marker_char)}{{{marker_len},}}\s*$", cl):
                    is_closed = True
                    i += 1
                    break
                code_lines.append(cl)
                i += 1
            code_idx += 1
            blocks.append(
                CodeBlock(
                    language=lang or "text",
                    code="\n".join(code_lines),
                    block_key=f"{key_prefix}_code_{code_idx}",
                    is_closed=is_closed,
                )
            )
            continue

        # 3. Horizontal Rule
        if _RE_HR.match(line):
            flush_para()
            blocks.append(HorizontalRuleBlock())
            i += 1
            continue

        # 4. HTML Heading or Markdown Heading
        hh_m = _RE_HTML_HEADING.match(line)
        if hh_m:
            flush_para()
            lvl = int(hh_m.group(1))
            clean_h, _ = sanitize_inline(hh_m.group(2))
            if clean_h:
                blocks.append(HeadingBlock(level=lvl, text=clean_h))
            i += 1
            continue

        mh_m = _RE_MD_HEADING.match(line)
        if mh_m:
            flush_para()
            lvl = len(mh_m.group(1))
            clean_h, _ = sanitize_inline(mh_m.group(2))
            if clean_h:
                blocks.append(HeadingBlock(level=lvl, text=clean_h))
            i += 1
            continue

        # 5. GFM Pipe Table
        if "|" in stripped and (i + 1 < n) and _is_table_divider(lines[i + 1]):
            flush_para()
            headers = _split_pipe_row(line)
            col_count = max(1, len(headers))
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip():
                row_cells = _split_pipe_row(lines[i])
                if len(row_cells) < col_count:
                    row_cells.extend([""] * (col_count - len(row_cells)))
                rows.append(row_cells[:col_count])
                i += 1
            blocks.append(TableBlock(headers=headers, rows=rows))
            continue

        # 6. Blockquote / GitHub Alert (`> [!NOTE]` / `> ...`)
        if stripped.startswith(">"):
            flush_para()
            quote_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_content = re.sub(r"^\s*>\s?", "", lines[i])
                quote_lines.append(q_content)
                i += 1
            kind = "QUOTE"
            if quote_lines:
                alert_m = _RE_ALERT_TAG.match(quote_lines[0])
                if alert_m:
                    kind = alert_m.group(1).upper()
                    first_rest = alert_m.group(2).strip()
                    if first_rest:
                        quote_lines[0] = first_rest
                    else:
                        quote_lines = quote_lines[1:]
            clean_q, q_links = sanitize_inline("\n".join(quote_lines))
            if clean_q or kind != "QUOTE":
                blocks.append(AlertBlock(kind=kind, text=clean_q or kind, links=q_links))
            continue

        # 7. Unordered / Ordered List
        li_m = _RE_LIST_ITEM.match(line)
        if li_m:
            flush_para()
            is_ordered = bool(li_m.group(3))
            items: list[ListItem] = []
            while i < n:
                m_cur = _RE_LIST_ITEM.match(lines[i])
                if not m_cur:
                    break
                indent_spaces = len(m_cur.group(1).expandtabs(2))
                indent_lvl = min(3, indent_spaces // 2)
                bullet = f"{m_cur.group(3)}." if m_cur.group(3) else "•"
                clean_item, item_links = sanitize_inline(m_cur.group(4))
                items.append(ListItem(indent=indent_lvl, bullet=bullet, text=clean_item, links=item_links))
                i += 1
            blocks.append(ListBlock(ordered=is_ordered, items=items))
            continue

        # 8. Regular paragraph text line
        para_acc.append(line)
        i += 1

    flush_para()
    return blocks


class RichBlockCache:
    """Memoizes parsed AST blocks per message so completed chat history costs 0 CPU on 60fps redraws."""

    def __init__(self, max_entries: int = 128) -> None:
        self.max_entries = max_entries
        self._cache: OrderedDict[str, tuple[str, list[AstBlock]]] = OrderedDict()

    def get_blocks(self, message_id: str, raw_text: str) -> list[AstBlock]:
        if not raw_text:
            return []
        digest = hashlib.md5(raw_text.encode("utf-8", errors="replace")).hexdigest()
        existing = self._cache.get(message_id)
        if existing is not None and existing[0] == digest:
            self._cache.move_to_end(message_id)
            return existing[1]

        parsed = parse_rich_blocks(raw_text, message_id=message_id)
        self._cache[message_id] = (digest, parsed)
        self._cache.move_to_end(message_id)
        while len(self._cache) > self.max_entries:
            self._cache.popitem(last=False)
        return parsed
