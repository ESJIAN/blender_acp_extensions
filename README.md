# Blender ACP Extension (`blender_acp`)

将外部支持 **ACP (Agent Client Protocol)** 的 CLI Agent（**Antigravity CLI `agy acp`**、**Codex CLI `codex-acp`**、**Claude Code `claude-code-acp`** 及自定义 ACP 工具）无缝请入 **Blender 4.2+ / 5.x** 3D 视口侧边栏，并将软件内**鼠标实时选中的精确对象**作为结构化上下文传入 Agent，同时通过**自动注入的内置 MCP 执行桥**完成闭环建模操控与一键撤销。

详细的架构与协议设计见 [docs/design-spec.md](./docs/design-spec.md)。

---

## 核心特性

1. **「ACP 请进来 + 内置 MCP 握回去」零配置闭环**
   - 无需手动编辑外部 `mcp.json`：调用 ACP `session/new` 时自动将当前 Blender 窗口专属的 `blender-live` MCP 服务（`127.0.0.1:<随机端口>` + 会话一次性 Token）挂载给 CLI Agent，多开 Blender 绝不串台。
   - **100% Python 标准库协议栈**：无任何二进制 C/Rust Wheel 依赖，通吃 Blender 4.2 ~ 5.3+（Python 3.11 ~ 3.13）。
2. **「鼠标即上下文」跨编辑器精确采样 + `📌 锁定` 机制**
   - 支持 **Object 物体模式**（世界 AABB 包络、修改器、材质槽）、**Edit Mesh 编辑模式**（`bmesh` 实时点/边/面索引、世界质心、平均法向与内存快照句柄）、**Pose 骨骼模式**、**Shader / Geometry Nodes 节点编辑器**（按非本地化 `bl_idname` 采样）及 **Outliner 大纲选中项**。
   - 支持点击 `📌 锁定` 叠加跨步选中对象，支持一键勾选附带当前 3D 视口截图。
3. **原生 N-Panel 轻量 Markdown + 低级 HTML AST 块级排版**
   - 自动将标题、粗斜体/行内代码、`<details><summary>` 折叠框、GFM/`<table>` 表格、悬挂缩进列表、`> [!NOTE]` 提示卡片及围栏代码块（带 **`复制`** 与 **`试运行`** 按钮）渲染为原生 Blender 控件，流式吐字期间自动闭合半截标签，绝不裸露源码标记。
4. **内联权限审批与原子 Undo 回滚**
   - 原生对接 `session/request_permission` 在面板内审批；每次 `execute_bpy` 自动压入 Undo 检查点并返回结构化 `scene_diff`，支持一键回退。

---

## 安装与使用

1. **打包或直接安装扩展包**：
   ```powershell
   & "D:\Media\Blender 5.3\blender.exe" --command extension build --source-dir blender_acp --output-dir dist
   ```
2. 打开 Blender `编辑 (Edit) -> 偏好设置 (Preferences) -> 获取扩展 (Get Extensions) -> 右上角下拉箭头 -> 从磁盘安装 (Install from Disk...)`，选择生成的 `dist/blender_acp-0.1.0.zip`。
3. 在 3D 视口按 **`N`** 打开右侧边栏，切换到 **`ACP`** 标签页：
   - 选择预设 CLI（`Antigravity CLI (agy acp)` / `Codex CLI` / `Claude Code` / `Custom`），点击 **连接**。
   - 鼠标在视口或节点编辑器中选中目标对象/面/节点，观察上下文胶囊变化，输入需求回车发送即可。

---

## 运行自动化测试

```powershell
# 1. 纯 Python 单元测试 (AST 流式解析 + ACP/MCP 闭环测试)
python -m unittest discover -s tests -p "test_*.py" -v

# 2. Blender 5.3 + 本机 agy.exe acp 实机端到端无头联调测试
& "D:\Media\Blender 5.3\blender.exe" --factory-startup --background --python tests/blender53_live_integration.py
```
