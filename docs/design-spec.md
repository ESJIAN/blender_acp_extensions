# Blender ACP Extension 架构设计规范

> **定位**：基于 **ACP (Agent Client Protocol)** 将外部 CLI Agent（**Antigravity CLI `agy acp`**、**Codex CLI `codex-acp`**、**Claude Code `claude-code-acp`** 及自定义 ACP 工具）无缝请入 **Blender 4.2+ / 5.x**（含本机 Blender 5.3）内部面板，并将用户在软件内**鼠标选中的实时操作对象**（物体、网格点边面、材质/几何节点、骨骼、大纲数据块）作为**结构化精确上下文**注入对话，同时通过**自动挂载的内置 MCP 执行桥**完成对 Blender 场景的安全闭环操控与原子级撤销。

---

## 1. 核心设计洞察：为什么是「ACP 请进来 + 内置 MCP 握回去」？

在现有生态中，纯 MCP 插件和纯内置 LLM 插件各自缺失了一半拼图：

| 维度 | 传统 Blender MCP 插件 | 内置 LLM 聊天插件 | **本设计（Blender ACP Extension）** |
| :--- | :--- | :--- | :--- |
| **主交互阵地** | 切出 Blender 到外部终端/IDE | Blender 内部面板 | **Blender 内部面板（免切窗）** |
| **Agent 能力复用** | 复用本地 CLI（订阅额度、Skills、工程读写） | 需单独配 API Key，无成熟 Agent 循环 | **直接复用外部 CLI Agent 全套能力与配额** |
| **鼠标选中感知** | 弱（需 Agent 主动调工具盲查场景） | 强（发消息时直接附带上下文） | **极强（实时显示选中胶囊 + 支持跨步锁定 Pin + 自动随消息注入）** |
| **回写 Blender 通道** | 需用户手动在外部客户端配 `mcp.json` | 插件内部直调 `bpy` | **零配置闭环：ACP `session/new` 自动把内置 MCP 桥注入给 CLI** |

### 关键协议契合点

ACP 规范并非只管聊天流：
1. **`session/new` 原生支持 `mcpServers` 注入**：Blender 作为 ACP Client 创建会话时，可直接在参数里把**当前 Blender 实例自带的本地 MCP 代理进程**（绑定当前窗口随机端口与一次性 Token）传给外部 CLI Agent。用户无需手动配置任何外部 `mcp.json`，且**同一台电脑多开多个 Blender 窗口时互不串台**。
2. **`session/prompt` 原生支持多模态内容块**：除用户输入文本（`TextContentBlock`）外，原生支持 `EmbeddedResource` / `ResourceLink`（承载精确选中对象的 JSON 快照）以及 `ImageContentBlock`（可选附带当前 3D 视口离屏截图）。
3. **`session/request_permission` 原生支持权限回调**：当外部 CLI 需要执行终端命令、读写工程文件或运行高危脚本时，权限审批卡片直接呈现在 Blender N 面板内。

---

## 2. 总体系统架构与线程边界

Blender 的 `bpy` API **严格非线程安全**（后台线程直接读写 `bpy.context` 或 `bpy.data` 会导致 C 层崩溃），而 ACP 与 MCP 均为异步流式 I/O。因此系统采用**严格双域隔离架构**：

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                           Blender 宿主进程 (Host Process)                        │
│                                                                                 │
│  ┌───────────────────────────────────┐     ┌─────────────────────────────────┐  │
│  │   主线程安全域 (bpy Main Thread)   │     │   后台异步域 (Asyncio Daemon)    │  │
│  │                                   │     │                                 │  │
│  │ 1. N-Panel UI / 浮动 HUD 渲染      │◄───►│ 1. ACP Client 协议引擎           │  │
│  │ 2. Context Harvester (多区采样器)  │State│    - JSON-RPC 2.0 over stdio    │  │
│  │    - temp_override 跨编辑器扫描    │Store│    - initialize / session/new   │  │
│  │    - BMesh 点边面 / NodeTree 直读  │     │    - session/prompt & cancel    │  │
│  │    - Pin 锁定槽 & 内存选择集句柄   │Queue│    - session/update 流式消费    │  │
│  │ 3. MainThread Executor (timers泵) │◄────┤    - request_permission 挂起唤醒│  │
│  │    - 原子 ed.undo_push 检查点      │     │                                 │  │
│  │    - Scene Diff 场景差分计算       │────►│ 2. Local Loopback RPC Server    │  │
│  └───────────────────────────────────┘Result│    - 127.0.0.1:<ephemeral_port> │  │
└─────────────────────────────────────────────┼────▲────────────────────────────┘  │
                                              │    │ TCP Loopback + Session Token
                         stdio (ACP JSON-RPC) │    │
                                              ▼    │
                        ┌──────────────────────────┴────────────┐
                        │   外部 CLI Agent 子进程 (ACP Server)   │
                        │  - Antigravity CLI: agy acp (原生支持) │
                        │  - Codex CLI: npx @zed-industries/codex-acp
                        │  - Claude Code: npx @zed-industries/claude-code-acp
                        │  - 自定义 ACP CLI 命令                 │
                        │                   │                   │
                        │     stdio (MCP)   ▼ (由 session/new   │
                        │                      mcpServers 自动拉起)
                        │  ┌─────────────────────────────────┐  │
                        │  │ bridge/mcp_stdio_proxy.py       │  │
                        │  │ (纯标准库超轻量 stdio↔TCP 转发器) │  │
                        │  └─────────────────────────────────┘  │
                        └───────────────────────────────────────┘
```

### 工程选型：零二进制依赖（100% Python 标准库传输层）

Blender 内置独立 Python 环境（Blender 4.2~4.5 为 Python 3.11，后续版本升级 Python 小版本），若强依赖含 Rust/C 扩展的包（如 `pydantic-core`），跨平台跨版本分发 `.zip` 极易因 ABI 不匹配失败。
由于 ACP 与 MCP 在传输层均为 **基于 stdio 的换行分隔 JSON-RPC 2.0**：
- **核心传输层与 Schema 层全部采用 Python `3.11+` 标准库**（`asyncio`、`dataclasses`、`json`、`queue`、`threading`）严格按照 ACP v1 规范与 MCP 规范实现。
- 优势：**零第三方 Wheel 编译依赖**，一键拖入 Blender 4.2+ / 5.x 即可作为标准 Extension 运行；同时在测试套件中可直接用官方 `agent-client-protocol` SDK 做端到端协议互操作测试。

---

## 3. 「鼠标即上下文」：多编辑器精确选中采样引擎

在 Blender 中，“鼠标选中的对象”随当前工作的编辑器和模式截然不同。仅读取 `bpy.context.selected_objects` 在进入网格编辑模式或节点编辑器时会完全失效。

### 3.1 解决 Blender 上下文丢失的两大关键机制

1. **`WindowManager` 全窗口扫描 + `bpy.context.temp_override`**：
   在定时器或发送前采样时，遍历 `wm.windows -> screen.areas`，对 `VIEW_3D`、`NODE_EDITOR`、`OUTLINER`、`IMAGE_EDITOR` 分别构造 `temp_override(window=win, area=area, region=window_region)` 安全提取各编辑器内的真实激活态。
2. **焦点记忆与「📌 锁定上下文（Pin Context）」**：
   - 当用户从 `NODE_EDITOR` 移开鼠标去 N 面板打字时，采样器保留最近活跃的非面板区域状态。
   - 用户可点击上下文胶囊旁的 **`📌 锁定`** 按钮，将当前选中的“物体 A 的 4 个顶面”锁入上下文篮，再去选中“物体 B 的底座边”一并发送（例如：*“把第一个锁定面严丝合缝对齐到当前选中的边上”*）。

### 3.2 五大领域采样矩阵与防 Token 爆炸分级策略

坚决避免把数万个顶点坐标直接塞进 Prompt JSON，采用**“精确几何统计摘要 + 小规模内联 + 大规模内存句柄引用”**三级策略：

| 领域 / 模式 | 采样数据源 | 注入 Prompt 的精确字段 | 大规模数据保护机制 |
| :--- | :--- | :--- | :--- |
| **Object Mode**<br>（物体模式） | `view_layer.objects.active`<br>`selected_objects` | 激活物体与选中列表：名称、类型、集合归属、父物体、世界空间 `location` / `rotation_euler` / `scale`、**世界包围盒 `world_aabb` (min, max, size, center)**、Modifier 栈摘要（类型+关键参数）、材质槽列表 | 选中 `≤ 20` 个物体输出完整卡片；`> 20` 个输出激活物体完整详情 + 按类型分组统计与名称列表，并登记句柄 `sel_objs` |
| **Edit Mesh**<br>（网格编辑） | `bmesh.from_edit_mesh(me)`<br>*(严禁读未刷新的 `me.polygons`)* | 当前选择模式（点/边/面）、总计与选中数量、活动元素 `select_history.active`、**选中子集的世界空间质心 `centroid`、世界 AABB、平均法向 `avg_normal`**、关联材质槽与顶点组/UV 层名 | 选中元素 `≤ 64` 时直接附带精确 `vert_indices` / `edge_indices` / `face_indices`；`> 64` 时缓存索引集并生成快照 ID（如 `snap_edit_01`），Agent 在 `execute_bpy` 中调 `acp_ctx.selected_faces()` 即可零误差获取 |
| **Armature / Pose**<br>（骨骼与姿态） | `selected_pose_bones`<br>`selected_editable_bones` | 骨架名称、活动骨骼、选中骨骼列表（名称、父骨骼、世界空间 Head/Tail 坐标、长度、旋转模式、当前姿态偏移、骨骼约束列表） | 选中 `≤ 32` 根完整展开，超出折叠为层级摘要 + 句柄 |
| **Node Editor**<br>（材质/几何节点/合成） | `space_data.edit_tree`<br>`space_data.path`<br>`node.select` / `nodes.active` | 节点树类型（`ShaderNodeTree` / `GeometryNodeTree`）、归属宿主（材质名或物体修改器名）、嵌套组路径、**选中节点的 `name` 与 `bl_idname`**（不依赖中英文界面本地化标签）、未连接输入插槽当前值、上下游连接拓扑边 | 仅展开选中节点及其一跳（1-hop）相邻连接插槽；整棵树详情可通过 `inspect_datablock` 按需读取 |
| **Outliner & 全局态**<br>（大纲与场景环境） | `context.selected_ids`<br>`context.scene` | Outliner 选中的数据块（Collection / Material / Image / NodeGroup）、Blender 版本、当前帧 `frame_current`、渲染引擎（Cycles / EEVEE）、单位制式 | 固定轻量元数据（`< 300 tokens`） |

### 3.3 示例：网格编辑模式下注入 `session/prompt` 的上下文载荷

```json
{
  "schema_version": "1.0",
  "blender_version": "4.3.2",
  "blend_file": "D:/Projects/mech_drone.blend",
  "scene": { "name": "Scene", "render_engine": "BLENDER_EEVEE_NEXT", "frame_current": 1, "unit_scale": 1.0 },
  "focus": {
    "mode": "EDIT_MESH",
    "active_object": {
      "name": "Drone_Canopy",
      "type": "MESH",
      "world_location": [0.0, 0.0, 1.42],
      "world_dimensions": [1.85, 2.40, 0.65],
      "world_aabb": { "min": [-0.925, -1.2, 1.095], "max": [0.925, 1.2, 1.745] },
      "modifiers": [{ "name": "Mirror", "type": "MIRROR", "use_axis": [true, false, false] }],
      "materials": ["Mat_CarbonFiber", "Mat_Glass_Tint"]
    },
    "edit_mesh_selection": {
      "snapshot_id": "snap_0042",
      "select_mode": ["FACE"],
      "totals": { "verts": 1240, "edges": 2450, "faces": 1212 },
      "selected_counts": { "verts": 18, "edges": 25, "faces": 8 },
      "active_face_index": 314,
      "selected_face_indices": [310, 311, 312, 313, 314, 315, 318, 319],
      "selection_geometry_world": {
        "centroid": [0.0, -0.45, 1.68],
        "aabb_min": [-0.32, -0.85, 1.59],
        "aabb_max": [0.32, -0.05, 1.74],
        "average_normal": [0.0, -0.24, 0.97],
        "total_area": 0.412
      }
    },
    "node_editor": {
      "tree_type": "ShaderNodeTree",
      "owner": "bpy.data.materials['Mat_Glass_Tint']",
      "active_node": {
        "name": "Principled BSDF",
        "bl_idname": "ShaderNodeBsdfPrincipled",
        "inputs": { "Base Color": [0.08, 0.12, 0.16, 1.0], "Roughness": 0.08, "Transmission Weight": 0.92 }
      },
      "selected_nodes": ["Principled BSDF", "Fresnel"]
    },
    "pinned_items": []
  }
}
```

### 3.4 ACP 协议自适应打包策略 (`context/packer.py`)

在握手阶段读取 Agent 返回的 `agentCapabilities.promptCapabilities`：
1. **标准内嵌资源模式**（当 `embeddedContext == true`）：
   向 `session/prompt` 的 `prompt` 数组先压入一个 `EmbeddedResource`：
   ```json
   {
     "type": "resource",
     "resource": {
       "uri": "blender://current/selection_context.json",
       "mimeType": "application/json",
       "text": "<上述 JSON 字符串>"
     }
   }
   ```
2. **全兼容保底模式**（当 Agent 未声明 `embeddedContext`）：
   同时附加一个 ACP 基础必选的 `ResourceLink`（指向内置 MCP Server 暴露的 `blender://current/selection_context.json` 资源）并在用户 `TextContentBlock` 头部附上紧凑的 `<blender_selection_context>...</blender_selection_context>` 块，确保**任何外部 ACP CLI 均无需额外网络往返即可首轮拿到精确上下文**。
3. **可选视口快照**（当面板勾选 `[📷 附带视口图]` 且 `image == true`）：
   利用离屏 OpenGL 快速渲染当前活动 `VIEW_3D`（缩放至长边 `≤ 1024px` PNG），附加 `ImageContentBlock`。

---

## 4. 内置 MCP 执行桥设计（Agent 如何安全操控 Blender）

外部 CLI Agent 本身极其擅长编写 Python 代码。如果暴露上百个琐碎的建模小工具，反而会挤占 CLI Agent 的工具上下文窗口并限制其组合能力。因此内置 MCP 桥采用**“6 个高内聚原语 + `acp_ctx` 运行时辅助库”**设计：

| MCP 工具名 | 核心职责 | 关键设计细节 |
| :--- | :--- | :--- |
| `get_selection_context` | 重新实时采样当前 Blender 鼠标选中上下文 | 支持 Agent 在多步交互中途确认用户最新选择，或展开指定字段 |
| `inspect_scene` | 分层浏览场景集合树、对象概览、相机与灯光 | 支持按集合/类型过滤与深度限制，防止大场景输出失控 |
| `inspect_datablock` | 深度内省单个数据块（Mesh统计/修改器全参/材质与几何节点全拓扑） | 节点树输出统一使用 `bl_idname` 与插槽 `identifier`（规避中英文界面本地化坑） |
| `execute_bpy` | 在 Blender 主线程执行 Python (`bpy` / `bmesh` / `mathutils`) 脚本 | 自动预注入 `acp_ctx` 辅助对象；执行前后自动压入原子 Undo 检查点并计算 **Scene Diff** 返回给 Agent |
| `apply_node_patch` | 声明式批量增删、设值、连接 Shader / Geometry Nodes 节点 | 自动校验插槽标识符并做拓扑自动排版，大幅降低手写节点坐标与枚举报错率 |
| `capture_viewport` | 截取当前或指定视角的 3D 视口画面（返回 MCP ImageContent） | 支持隔离显示选中物体（Local View）或切换线框/材质预览，供 Agent 视觉自检 |

### `acp_ctx` 运行时辅助对象（解决 Agent 写 `bmesh` 样板代码易错痛点）

在 `execute_bpy` 的执行命名空间中注入 `acp_ctx`：
- `acp_ctx.active_obj` / `acp_ctx.selected_objs`：安全获取当前或本次对话快照绑定的对象。
- `acp_ctx.edit_bmesh(obj=None)`：上下文管理器（`with acp_ctx.edit_bmesh() as (bm, sel):`），自动处理 Object/Edit 模式兼容、`bm.verts.ensure_lookup_table()`、`bmesh.update_edit_mesh(me)` 与法线重算，并直接返回用户刚才鼠标选中的 `sel.verts` / `sel.edges` / `sel.faces`（也可传入 `snapshot_id="snap_0042"` 或锁定项 ID）！

---

## 5. ACP 会话生命周期、UI 交互与权限安全

### 5.1 完整交互时序

1. **连接启动**：用户在 N 面板选择预设 CLI（如 `Codex CLI` / `Claude Code`）点击连接 → 后台启动本地 Loopback RPC（生成随机端口与 `session_token`）→ 拉起 CLI 的 ACP 子进程 → 发送 `initialize` → 发送 `session/new`（`cwd` 设为当前 `.blend` 目录，自动注入 `blender-live` MCP Server）。
2. **选中即见**：用户在视口框选模型顶面 8 个面 → N 面板上方实时亮起胶囊：`[🎯 Drone_Canopy]` `[✏️ Edit: 8 Faces]` `[🎨 Mat_Glass_Tint: Principled BSDF]`。
3. **发送消息**：用户输入 *“把我现在选中的这几个面往法线方向挤出 0.08m 并倒角，然后赋上当前选中的玻璃材质”* → 主线程拍下精确快照 `snap_0042` → 后台组装 `session/prompt` 发送。
4. **流式反馈与权限审批**：
   - Agent 推送 `session/update`（思考片段、文本流、工具调用状态）→ 写入线程安全状态仓 → `timers` 触发面板平滑重绘。
   - 若 Agent 请求 `session/request_permission`（例如写外部脚本或执行高危命令），面板内联弹出审批条（`允许一次` / `本会话允许` / `拒绝`），用户点击后唤醒挂起的 `asyncio.Future` 返回结果。
5. **主线程原子执行与一键回滚**：
   - Agent 调用 `execute_bpy` → 主线程先执行 `bpy.ops.ed.undo_push(message="ACP: Extrude & bevel 8 faces")` 并记录前态摘要 → 执行修改 → 计算变更 Diff 返回 Agent → 视口实时刷新。
   - 对话气泡底部提供 **`[↩ 撤销此步修改]`** 按钮，随时一键无损回退。

### 5.2 插件内会话渲染方案：原生 N-Panel + 轻量 Markdown/基础 HTML AST 块级排版引擎

Blender 原生 `UILayout` 本身不具备浏览器级 Markdown 或 HTML 渲染内核；若直接把 Agent 回复原样塞进 `layout.label()`，面板上会充斥 `**`、`` ``` ``、`<details>`、`&gt;` 等裸露标记，既难读又无法交互。

为此，插件内置一个**零外部依赖的流式轻量 AST 排版器（`ui/rich_blocks.py`）**，在**不引入外部浏览器窗口**的前提下，将 Markdown 与常见低级 HTML 标签子集实时映射为 **8 类原生 Blender UI 控件块**：

| 输入语法（Markdown + 基础 HTML 子集） | 映射的原生 Blender `UILayout` 控件结构 | 交互与视觉处理细节 |
| :--- | :--- | :--- |
| **标题**<br>`# ~ ####` / `<h1>~<h4>` | 带左侧图标与底部分隔的强调 `row()` | 自动剥离 `#` 与标签，按层级匹配视觉图标与醒目间距 |
| **正文段落与行内标记**<br>`**粗体**`、`*斜体*`、`` `code` ``、`<b>`、`<strong>`、`<em>`、`<code>`、`<br>`、`<p>`、HTML 实体 (`&lt;`/`&amp;`) | 经 `blf` 字体像素宽度精确计算的自适应多行 `column(align=True)` | 彻底清洗裸格式符与闭合标签；行内 `code` 自动用 `「code」` 或等宽视觉定界呈现，支持 `<br>` 强制换行与中英文混排断词 |
| **围栏代码块**<br>```` ```python ... ``` ```` / `<pre><code>` | 深色内凹独立 `layout.box()` + 顶部工具栏 | 顶部显示语言标识 + **`[📋 复制代码]`** 按钮；若语言为 `python` / `bpy` 则额外提供 **`[▶ 在主线程试运行]`** 快捷按钮（同样受 Undo 保护） |
| **折叠详情块**<br>`<details><summary>标题</summary>正文</details>` | 绑定折叠布尔状态的三角展开框（`TRIA_DOWN` / `TRIA_RIGHT`） | 默认折叠长日志/推理细节，点击标题栏在面板内原地展开，内部递归支持子代码块与列表 |
| **无序 / 有序列表**<br>`- `、`* `、`1. `、`<ul>/<ol>/<li>` | 带层级缩进（`layout.split(factor=...)`）的对齐列表行 | 子项续行与首字严格左对齐（悬挂缩进），不再出现第二行顶到最左侧的混乱排版 |
| **表格**<br>GFM `| a | b |` / `<table><tr><th><td>` | `layout.box()` + `layout.grid_flow(columns=N, even_columns=True)` | 表头行高亮区分，超宽单元格自动按列宽折行 |
| **引用与提示块**<br>`> ...`、`> [!NOTE\|WARNING]`、`<blockquote>` | 带 Blender 原生状态图标（`INFO` / `ERROR` / `LIGHT`）的提示框 | 清晰突出 Agent 给出的注意事项与破坏性修改警告 |
| **链接**<br>`[标题](url)` / `<a href="...">` | 正文清洁显示标题，块底部自动汇总可点击跳转按钮 | Web 链接调用 `wm.url_open`；本地工作区路径支持一键打开对应脚本或定位 Blender 数据块 |

#### 流式未闭合容错与帧率保护
- **未闭合语法自动补全**：在 `AgentMessageChunk` 逐 token 流式到达过程中，解析器自动在内存副本末尾虚拟闭合未结束的 ```` ``` ```` 代码围栏、未闭合的 `<details>` 块以及尾部半截 `<ta` HTML 标签残片，**杜绝流式吐字期间裸露半截标签或界面跳动**。
- **增量 Hash 缓存**：仅对当前正在流式增长的最后一条消息重新解析 AST，历史已完成消息及代码块折行结果按 `(message_id, panel_width_bucket, text_len)` 缓存，确保长对话下 Blender 3D 视口保持满帧流畅。

### 5.3 三大首发 CLI 预设与动态 `configOptions` 协议映射

基于本机实测探测（已验证本机 `D:\Tools\antigravity\cli\agy.exe acp` v1.6.2、`codex` 与 `D:\Media\Blender 5.3`）：

1. **Antigravity CLI (`agy acp`) — 原生一级集成**
   - 启动命令：`agy acp`（自动探测 `PATH` 及常见安装路径如 `D:\Tools\antigravity\cli\agy.exe`）。
   - 能力对齐：原生支持 `protocolVersion: 1`、`promptCapabilities: { image: true, embeddedContext: true }`、`mcpCapabilities: { http: true }`。
   - **动态配置下拉栏**：`session/new` 返回标准 `configOptions`（`model` 如 Gemini Neon / Carbon / Hydrogen / Orchestrator / Claude Opus、`thought_level` 思考深度、`mode` 执行模式 `Default / Accept edits / Auto / Plan`），N-Panel 自动据此动态生成下拉菜单，切换时调用 `session/set_config_option` 即时同步给 CLI！
2. **Codex CLI (`codex-acp`)**
   - 启动命令：`npx -y @zed-industries/codex-acp`（支持在插件偏好设置中覆盖本地全局安装路径）。
3. **Claude Code (`claude-code-acp`)**
   - 启动命令：优先探测原生 `claude --acp` 或 `npx -y @zed-industries/claude-code-acp`。
4. **Custom ACP Agent**
   - 支持用户自定义任意可执行文件路径、参数数组与附加环境变量字典。

---

## 6. 项目目录规划（遵循 Blender 4.2+ / 5.x Extension 标准）

```text
blender_acp_extensions/
├── docs/
│   └── design-spec.md              # 本架构设计规范
├── blender_acp/                    # Blender Extension 主包目录
│   ├── blender_manifest.toml       # Blender 4.2+/5.x 扩展清单 (permissions: network, subprocess, files)
│   ├── __init__.py                 # 插件注册入口、定时器生命周期与偏好设置挂载
│   ├── preferences.py              # CLI Agent 预设管理 (Codex / Claude Code / Gemini / 自定义命令与环境变量)
│   ├── acp_client/                 # ACP 客户端核心 (纯标准库实现，可脱离 bpy 独立单测)
│   │   ├── __init__.py
│   │   ├── schema.py               # ACP JSON-RPC 数据模型 (Initialize, NewSession, ContentBlocks, Updates)
│   │   ├── transport.py            # Asyncio 子进程 stdio 行分隔 JSON-RPC 2.0 双向传输引擎
│   │   ├── session.py              # 会话状态机、流式消息聚合、权限 Future 挂起/唤醒与客户端能力处理
│   │   └── presets.py              # 主流 CLI ACP 启动命令探测与预设模板 (Windows .cmd/npx 兼容处理)
│   ├── context/                    # 「鼠标即上下文」精确采样与打包系统
│   │   ├── __init__.py
│   │   ├── harvester.py            # temp_override 跨区域采样 (Object / BMesh / Armature / NodeTree / Outliner)
│   │   ├── snapshot_store.py       # 大规模选中索引内存快照与 Pin 锁定上下文篮管理
│   │   └── packer.py               # 按 Agent Capabilities 自适应组装 EmbeddedResource / ResourceLink / Image
│   ├── bridge/                     # 内置 MCP 执行桥与主线程安全调度
│   │   ├── __init__.py
│   │   ├── main_thread_queue.py    # bpy.app.timers 驱动的主线程命令队列、ed.undo_push 与 Scene Diff
│   │   ├── loopback_server.py      # 127.0.0.1 随机端口 + Token 鉴权 RPC 服务端
│   │   ├── mcp_tools.py            # 6 个核心 Blender 工具实现 + acp_ctx 辅助运行时
│   │   └── mcp_stdio_proxy.py      # 独立纯标准库脚本：由外部 CLI Agent 拉起，将 MCP stdio 转发至 Loopback
│   └── ui/                         # Blender 交互层
│       ├── __init__.py
│       ├── state.py                # 线程安全 UI 视图状态、动态 configOptions 与 bpy PropertyGroup 映射
│       ├── rich_blocks.py          # 流式轻量 Markdown + 基础 HTML AST 解析器与未闭合容错缓存
│       ├── operators.py            # 连接/断开、发送/取消、Pin 锁定、复制代码/试运行、权限审批、一键回滚
│       ├── panels.py               # 3D 视口 N-Panel (动态模型/模式栏、上下文胶囊、AST 块级渲染器、输入栏)
│       └── text_wrap.py            # 基于 blf 像素测量的中英文/悬挂缩进智能折行工具
└── tests/                          # 脱离 Blender GUI 也可运行的自动化测试套件
    ├── mock_acp_agent.py           # 标准模拟 ACP Agent (验证握手、mcpServers 接收、流式回复、权限请求)
    ├── test_acp_transport.py       # ACP 协议层、动态 configOptions 与权限回调单元测试
    ├── test_rich_blocks.py         # Markdown + 基础 HTML 流式未闭合容错 AST 解析单元测试
    ├── test_mcp_proxy_loopback.py  # MCP stdio proxy ↔ Loopback server 端到端工具调用测试
    └── test_context_packer.py      # 上下文分级截断、快照句柄与协议块打包测试
```

---

## 7. Windows 平台与 Blender 环境关键避坑清单

1. **Windows 下 `npx` / `codex` / `claude` 子进程启动**：
   在 Windows 上，`npx`、`codex` 等通常为 `.cmd` 批处理包装器（如 `codex.cmd`、`npx.cmd`），`asyncio.create_subprocess_exec("npx", ...)` 若不经 `shutil.which()` 解析完整 `.cmd` 路径会直接报 `FileNotFoundError`。`presets.py` 必须统一通过 `shutil.which()` 解析可执行文件绝对路径，并妥善处理无控制台窗口标志 `CREATE_NO_WINDOW`（防止弹出黑框抢夺 Blender 焦点）。
2. **节点与枚举严禁依赖显示名称**：
   用户可能开启 Blender 简体中文界面（例如 `"Principled BSDF"` 在中文下节点标题可能变化，枚举描述本地化）。所有采样器与 `apply_node_patch` 必须统一基于 `node.bl_idname`（如 `ShaderNodeBsdfPrincipled`）和 socket `identifier` 进行读写。
3. **进程孤儿清理**：
   当 Blender 卸载插件、切换 `.blend` 文件（`load_pre` handler）或退出（`atexit`）时，必须优雅关闭 ACP 会话并终止 CLI Agent 子进程树，释放回环端口。

---

## 8. 分阶段落地路线图（已锁定工程选型）

- **目标平台**：Blender `4.2+` ~ `5.3+` 标准 Extension（`blender_manifest.toml`）
- **首发预设 CLI**：`Antigravity CLI (agy acp)`、`Codex CLI (codex-acp)`、`Claude Code (claude-code-acp)` + 自定义 ACP 命令
- **会话界面渲染**：原生 3D 视口 N-Panel + `rich_blocks.py` 流式轻量 Markdown/基础 HTML AST 块级排版器 + 多行输入弹窗

### Phase 1 — 核心闭环 MVP
1. 纯标准库 ACP Client 引擎 + Windows `.cmd`/`exe` 子进程管理，打通 `agy acp`、`codex-acp`、`claude-code-acp` 握手与动态 `configOptions`（模型/思考等级/执行模式）切换。
2. 内置 MCP Loopback Server + `mcp_stdio_proxy.py` 自动随 `session/new` 注入（提供 `execute_bpy`、`get_selection_context`、`inspect_scene`、`inspect_datablock`、`capture_viewport` 及 `acp_ctx` 运行时）。
3. 3D 视口（Object + Edit Mesh `bmesh` + Pose）、Node Editor、Outliner 跨区实时选中采样、Pin 锁定胶囊与 `EmbeddedResource` / 视口截图注入。
4. 原生 N-Panel 对话流 + `rich_blocks.py` AST 块级排版（代码块+一键复制/试运行、`<details>` 折叠框、列表悬挂缩进、表格网格、超链接按钮）+ 内联权限审批与原子 Undo 回滚。

### Phase 2 — 深度建模进阶
1. `apply_node_patch` 声明式几何节点/材质节点批量编辑与自动拓扑排版。
2. 3D 视口快捷键呼出浮动迷你提问条（指哪改哪）。
3. 会话持久化与 `session/resume` 跨 `.blend` 存档恢复历史对话。
