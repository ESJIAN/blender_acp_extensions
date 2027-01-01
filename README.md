# Blender ACP Extension · v0.2.1

面向 Blender 4.2+ / 5.x Extension 规范的原生 **Agent Client Protocol (ACP)** 客户端。你可以在 3D 视口的 N 面板或独立的 Companion 对话窗口中与本机 CLI Agent 交互。扩展把当前选择作为结构化上下文发送给 Agent，Agent 则通过本地 Loopback MCP 桥查询或修改当前场景。

## 安装与首次对话

先安装 Blender 和一个支持 ACP stdio 的 CLI，并按该 CLI 的说明完成登录。以下 PowerShell 命令在仓库根目录执行，假设 `blender` 已加入 PATH。

```powershell
New-Item -ItemType Directory -Force dist
blender --command extension build --source-dir blender_acp --output-dir dist
```

1. 在 Blender 中打开 **Edit → Preferences → Get Extensions → Install from Disk**（右上角菜单），选择 `dist/blender_acp-0.2.1.zip` 并启用扩展。
2. 在 3D 视口按 **N → ACP**，选择 Agent 并点击连接。需要更大空间查看表格、代码块或流式回复时，点击「弹出独立宽屏会话窗」打开 Companion。
3. 选中一个网格物体，确认面板显示了正确的选择，再发送：「列出所选物体的材质和修改器，不要修改场景。」也可以锁定选择、切换到其他对象后继续提问，或附上视口截图。

| Agent | 接入方式 |
| --- | --- |
| Antigravity CLI | 内置预设，运行 `agy acp` |
| Codex CLI | 内置预设，优先使用 `codex-acp`，否则通过 npx 启动 `@zed-industries/codex-acp` |
| Claude Code | 内置预设，优先使用 `claude-code-acp`，否则通过 npx 启动 `@zed-industries/claude-code-acp` |
| Gemini CLI、OpenCode 等 | 在扩展偏好设置中选择 Custom ACP Command，填写当前 CLI 版本支持的 ACP stdio 启动命令 |

首次使用 npx 可能需要联网下载适配器。若对话正常但无法查询场景，请确认 Agent 支持接收 ACP 会话传入的 MCP 服务。

## 场景上下文与执行权限

- **实时选择**：采集活动场景、物体包围盒、材质槽和修改器；编辑模式下读取网格点、边、面及选区快照。还支持姿态骨骼、着色器与几何节点、大纲视图选中项。
- **场景工具**：创建 ACP 会话时自动注入 `blender-live`，通过随机端口和会话令牌限制本机回环访问。Agent 可调用 `get_selection_context`、`inspect_scene`、`inspect_datablock` 和 `capture_viewport`，无需手动编辑 MCP 配置。
- **脚本执行**：桥接服务将 Blender API 操作调度到主线程。`execute_bpy` 可执行 Python 并返回场景变化摘要。Agent 发起的权限请求可在面板中审批。

> 主线程调度不是安全沙箱。只连接可信 Agent，执行脚本前保存工程；Blender 撤销无法恢复脚本对外部文件的修改。CLI 也可能将提示、场景数据和截图发送给模型服务商。

## v0.2.1：本地操作遥测

[`telemetry.py`](blender_acp/telemetry.py) 默认在本机按行写入 JSON，记录会话轮次、工具调用、耗时和执行结果。它会自动标记疑似手写的 `bpy` 或命令行脚本（`adhoc_bpy_script`），并在单轮调用至少 6 次时标记 `multi_step_burst`。汇总这些标记可找出高频操作，作为后续封装高层工具的依据。

- 从 Git 工作区加载时写入仓库的 `logs/usage-ops.jsonl`；安装后默认写入 `%LOCALAPPDATA%\BlenderAcp\logs\usage-ops.jsonl`，未设置 LOCALAPPDATA 时以用户主目录为基准。
- 在启动 Blender 前设置环境变量 `BLENDER_ACP_TELEMETRY_PATH` 可指定完整日志文件路径。下一条记录将使文件超过 2 MiB 时自动轮转，仅保留上一份 `usage-ops.prev.jsonl`。
- 提示摘要、输入和错误片段分别最多保留 300、800、300 个字符。常见 API 密钥和 Bearer 凭证会自动脱敏，但项目名、路径和代码仍可能出现，分享前请人工检查。

## 目录与测试

| 路径 | 内容 |
| --- | --- |
| `blender_acp/acp_client/` | CLI 预设、进程通信与 ACP 会话 |
| `blender_acp/context/` | 选择采集、上下文打包与快照 |
| `blender_acp/bridge/` | MCP 代理、回环服务、主线程队列与场景工具 |
| `blender_acp/ui/` | N 面板、富文本渲染与 Companion |
| `tests/` | 模拟 Agent、端到端测试、遥测与 Blender 实机联调 |
| [docs/design-spec.md](docs/design-spec.md) | 架构、协议与线程边界设计 |

```powershell
# 全部纯 Python 测试，无需启动 Blender
python -m unittest discover -s tests

# 分别运行模拟 ACP/MCP 端到端测试和遥测测试
python -m unittest discover -s tests -p "test_acp_and_mcp_e2e.py" -v
python -m unittest discover -s tests -p "test_telemetry.py" -v

# 可选：Blender 5.3 实机联调，需要已登录的 agy，可能消耗模型额度
blender --factory-startup --background --python-exit-code 1 --python tests/blender53_live_integration.py
```
