"""Unit tests for streaming Markdown + low-level HTML AST parser (`ui/rich_blocks.py`)."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from blender_acp.ui.rich_blocks import (
    AlertBlock,
    CodeBlock,
    DetailsBlock,
    HeadingBlock,
    ListBlock,
    ParagraphBlock,
    RichBlockCache,
    TableBlock,
    parse_rich_blocks,
    sanitize_inline,
)


class TestRichBlocksParser(unittest.TestCase):
    def test_inline_html_and_markdown_sanitization(self) -> None:
        raw = '已更新 <b>Drone_Canopy</b> 的 `Roughness` &amp; <code>IOR</code>，详见 <a href="https://blender.org">官方文档</a>'
        clean, links = sanitize_inline(raw)
        self.assertNotIn("<b>", clean)
        self.assertNotIn("<code>", clean)
        self.assertNotIn("&amp;", clean)
        self.assertIn("Drone_Canopy", clean)
        self.assertIn("「Roughness」", clean)
        self.assertIn("「IOR」", clean)
        self.assertEqual(links, [("官方文档", "https://blender.org")])

    def test_full_mixed_markdown_and_low_html_blocks(self) -> None:
        sample = """### 拓扑修改报告

已处理选中的 **8 个顶面**。<br>参数对比：

| 属性 | 修改前 | 修改后 |
| --- | --- | --- |
| 高度 | 0.0m | 0.08m |

<details><summary>展开 <b>BMesh</b> 明细</summary>
- 顶点数: +32
- 法线: 已向外重算
</details>

```python
with acp_ctx.edit_bmesh("snap_0001") as (bm, sel):
    print(len(sel.faces))
```

> [!WARNING] 请在导出 FBX 前检查修改器栈顺序。
"""
        blocks = parse_rich_blocks(sample, message_id="m1")
        types = [type(b) for b in blocks]
        self.assertEqual(
            types,
            [HeadingBlock, ParagraphBlock, TableBlock, DetailsBlock, CodeBlock, AlertBlock],
        )

        heading = blocks[0]
        assert isinstance(heading, HeadingBlock)
        self.assertEqual(heading.level, 3)
        self.assertEqual(heading.text, "拓扑修改报告")

        table = blocks[2]
        assert isinstance(table, TableBlock)
        self.assertEqual(table.headers, ["属性", "修改前", "修改后"])
        self.assertEqual(table.rows, [["高度", "0.0m", "0.08m"]])

        details = blocks[3]
        assert isinstance(details, DetailsBlock)
        self.assertEqual(details.summary, "展开 BMesh 明细")
        self.assertEqual(len(details.children), 1)
        self.assertIsInstance(details.children[0], ListBlock)

        code = blocks[4]
        assert isinstance(code, CodeBlock)
        self.assertEqual(code.language, "python")
        self.assertTrue(code.is_closed)
        self.assertIn("acp_ctx.edit_bmesh", code.code)

        alert = blocks[5]
        assert isinstance(alert, AlertBlock)
        self.assertEqual(alert.kind, "WARNING")
        self.assertIn("FBX", alert.text)

    def test_streaming_unclosed_fence_and_incomplete_html_tags(self) -> None:
        # Simulate mid-stream chunk where `<details>`, ```python, and trailing `<sp` are not yet closed
        partial = (
            "正在生成脚本 <b\n\n"
            "<details><summary>实时日志</summary>\n"
            "```python\n"
            "import bpy\n"
            "bpy.ops.mesh.primitive_cube_add()"
        )
        blocks = parse_rich_blocks(partial, message_id="stream1")
        details = next((b for b in blocks if isinstance(b, DetailsBlock)), None)
        self.assertIsNotNone(details)
        assert isinstance(details, DetailsBlock)
        code = next((c for c in details.children if isinstance(c, CodeBlock)), None)
        self.assertIsNotNone(code)
        assert isinstance(code, CodeBlock)
        self.assertEqual(code.language, "python")
        self.assertFalse(code.is_closed)
        self.assertIn("primitive_cube_add", code.code)

    def test_html_table_and_pre_code_conversion(self) -> None:
        html_sample = """
<table>
  <tr><th>节点</th><th>类型</th></tr>
  <tr><td>BSDF</td><td><code>ShaderNodeBsdfPrincipled</code></td></tr>
</table>
<pre><code class="language-python">x = 42</code></pre>
"""
        blocks = parse_rich_blocks(html_sample, message_id="h1")
        self.assertEqual([type(b) for b in blocks], [TableBlock, CodeBlock])
        tbl = blocks[0]
        assert isinstance(tbl, TableBlock)
        self.assertEqual(tbl.headers, ["节点", "类型"])
        self.assertEqual(tbl.rows[0][1], "「ShaderNodeBsdfPrincipled」")

    def test_cache_memoization(self) -> None:
        cache = RichBlockCache()
        b1 = cache.get_blocks("m99", "### 标题\n正文")
        b2 = cache.get_blocks("m99", "### 标题\n正文")
        self.assertIs(b1, b2)
        b3 = cache.get_blocks("m99", "### 标题\n正文新增")
        self.assertIsNot(b1, b3)


if __name__ == "__main__":
    unittest.main()
