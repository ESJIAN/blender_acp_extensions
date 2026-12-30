"""Self-contained offline HTML/CSS/JS frontend for the standalone resizable Blender ACP Companion Window."""

from __future__ import annotations


COMPANION_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Blender ACP 独立宽屏会话窗</title>
<style>
  *, *::before, *::after { box-sizing: border-box; }
  :root {
    --bg-app: #181a1f;
    --bg-header: #21242b;
    --bg-card: #242830;
    --bg-code: #13161b;
    --bg-user: #2b3a52;
    --border: #343a46;
    --border-accent: #4c6894;
    --text: #e6e9ef;
    --text-muted: #9aa3b2;
    --bl-orange: #ea7600;
    --bl-orange-soft: rgba(234, 118, 0, 0.16);
    --bl-blue: #4772b3;
    --bl-blue-hover: #5885ca;
    --ok: #4ade80;
    --warn: #fbbf24;
    --err: #f87171;
  }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background: var(--bg-app);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 14px;
    line-height: 1.58;
  }
  .app-shell {
    display: flex;
    flex-direction: column;
    height: 100vh;
    overflow: hidden;
  }

  /* Top Header */
  .topbar {
    background: var(--bg-header);
    border-bottom: 1px solid var(--border);
    padding: 10px 16px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    flex-shrink: 0;
  }
  .topbar-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .brand-group {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .bl-badge {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--bl-orange);
    display: inline-block;
  }
  select, button {
    font-family: inherit;
    font-size: 12.5px;
  }
  .ctrl-select {
    background: #16181d;
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 9px;
    outline: none;
  }
  .ctrl-select:focus { border-color: var(--bl-blue); }
  .btn {
    background: #2f3440;
    color: var(--text);
    border: 1px solid #434a59;
    border-radius: 6px;
    padding: 5px 11px;
    cursor: pointer;
    font-weight: 500;
    transition: background 0.12s ease;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .btn:hover { background: #3b4150; }
  .btn.primary {
    background: var(--bl-blue);
    border-color: #5c87c7;
    color: #fff;
    font-weight: 600;
  }
  .btn.primary:hover { background: var(--bl-blue-hover); }
  .btn.danger {
    background: #4b2528;
    border-color: #7f373d;
    color: #fecaca;
  }
  .btn.mini {
    padding: 2px 8px;
    font-size: 11.5px;
    border-radius: 4px;
  }

  .status-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--text-muted);
    background: #17191e;
    border: 1px solid var(--border);
    padding: 3px 10px;
    border-radius: 999px;
  }
  .status-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #64748b;
  }
  .status-dot.ready { background: var(--ok); }
  .status-dot.busy, .status-dot.connecting { background: var(--warn); animation: pulse 1.1s infinite; }
  .status-dot.error { background: var(--err); }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }

  /* Context Bar */
  .context-strip {
    background: #1c1f26;
    border-bottom: 1px solid var(--border);
    padding: 8px 16px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    flex-shrink: 0;
  }
  .ctx-controls {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .toggle-group {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: #cbd5e1;
  }
  .toggle-label {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    cursor: pointer;
    user-select: none;
  }
  .chips-row {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .chip {
    font-size: 12px;
    padding: 2px 9px;
    border-radius: 5px;
    background: #282d37;
    border: 1px solid #3c4352;
    color: #dbe2ef;
  }
  .chip.active-focus {
    background: var(--bl-orange-soft);
    border-color: rgba(234, 118, 0, 0.55);
    color: #ffd3a3;
  }
  .chip.pinned {
    background: rgba(71, 114, 179, 0.24);
    border-color: #5b87c9;
    color: #dbeafe;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .chip-rm {
    background: none;
    border: none;
    color: #93c5fd;
    cursor: pointer;
    padding: 0 2px;
    font-size: 13px;
    line-height: 1;
  }
  .json-drawer {
    background: var(--bg-code);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 10px;
    max-height: 190px;
    overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 11.5px;
    color: #93c5fd;
    white-space: pre;
    display: none;
  }
  .json-drawer.open { display: block; }

  /* Permissions Banner */
  .perm-area {
    padding: 0 16px;
    flex-shrink: 0;
  }
  .perm-card {
    margin-top: 10px;
    background: #2f2418;
    border: 1px solid #a16207;
    border-radius: 8px;
    padding: 10px 14px;
  }
  .perm-title {
    font-weight: 700;
    color: #fde68a;
    font-size: 13px;
    margin-bottom: 4px;
  }
  .perm-detail {
    font-size: 12px;
    color: #e5e7eb;
    font-family: ui-monospace, Consolas, monospace;
    white-space: pre-wrap;
    margin-bottom: 8px;
  }

  /* Main Chat Feed */
  .chat-scroll {
    flex: 1;
    overflow-y: auto;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .empty-state {
    margin: auto;
    max-width: 460px;
    text-align: center;
    color: var(--text-muted);
    background: var(--bg-card);
    border: 1px dashed var(--border);
    border-radius: 10px;
    padding: 24px;
  }
  .msg-card {
    border-radius: 9px;
    padding: 12px 15px;
    border: 1px solid var(--border);
    max-width: 100%;
  }
  .msg-card.user {
    background: var(--bg-user);
    border-color: var(--border-accent);
    align-self: flex-end;
    min-width: 240px;
    max-width: 88%;
  }
  .msg-card.assistant {
    background: var(--bg-card);
    align-self: stretch;
  }
  .msg-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-size: 12px;
    color: var(--text-muted);
    margin-bottom: 6px;
  }
  .msg-author {
    font-weight: 700;
    color: #f1f5f9;
  }
  .user-badges {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    margin-bottom: 6px;
  }
  .user-badge {
    font-size: 11px;
    padding: 1px 6px;
    border-radius: 4px;
    background: rgba(15, 23, 42, 0.45);
    color: #bfdbfe;
  }

  /* Thought & Tool Strips */
  .thought-box {
    background: #1a1d24;
    border: 1px solid #303642;
    border-radius: 6px;
    margin-bottom: 8px;
    font-size: 12.5px;
  }
  .thought-box summary {
    padding: 5px 10px;
    cursor: pointer;
    color: var(--text-muted);
    font-weight: 600;
    user-select: none;
  }
  .thought-content {
    padding: 8px 12px;
    border-top: 1px solid #2b303b;
    color: #aab2c0;
    white-space: pre-wrap;
    max-height: 220px;
    overflow-y: auto;
  }
  .tool-list {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin-bottom: 9px;
  }
  .tool-pill {
    background: #181c23;
    border-left: 3px solid var(--bl-blue);
    padding: 4px 10px;
    border-radius: 0 5px 5px 0;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12px;
    color: #93c5fd;
    display: flex;
    justify-content: space-between;
    gap: 8px;
  }
  .tool-pill.completed { border-left-color: var(--ok); }
  .tool-pill.failed { border-left-color: var(--err); color: #fca5a5; }

  /* Rich Content Typography */
  .rich-body {
    color: var(--text);
    word-break: break-word;
  }
  .rich-body h1, .rich-body h2, .rich-body h3, .rich-body h4 {
    margin: 12px 0 6px 0;
    color: #f8fafc;
    line-height: 1.35;
  }
  .rich-body h1 { font-size: 18px; border-bottom: 1px solid var(--border); padding-bottom: 4px; }
  .rich-body h2 { font-size: 16px; border-bottom: 1px solid var(--border); padding-bottom: 3px; }
  .rich-body h3 { font-size: 14.5px; color: #ffbe76; }
  .rich-body p { margin: 6px 0; }
  .rich-body ul, .rich-body ol { margin: 6px 0; padding-left: 22px; }
  .rich-body li { margin: 3px 0; }
  .rich-body code.inline {
    background: #15181e;
    border: 1px solid #363d4a;
    border-radius: 4px;
    padding: 1px 5px;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12.5px;
    color: #93c5fd;
  }
  .rich-body a { color: #60a5fa; text-decoration: none; }
  .rich-body a:hover { text-decoration: underline; }

  .code-card {
    background: var(--bg-code);
    border: 1px solid #323946;
    border-radius: 7px;
    margin: 9px 0;
    overflow: hidden;
  }
  .code-bar {
    background: #1d2129;
    border-bottom: 1px solid #2e3440;
    padding: 5px 10px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 11.5px;
    color: var(--text-muted);
    font-family: ui-monospace, Consolas, monospace;
  }
  .code-pre {
    margin: 0;
    padding: 10px 12px;
    overflow-x: auto;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12.5px;
    line-height: 1.48;
    color: #dbeafe;
    white-space: pre;
  }

  .rich-table {
    width: 100%;
    border-collapse: collapse;
    margin: 9px 0;
    font-size: 13px;
  }
  .rich-table th, .rich-table td {
    border: 1px solid #38404f;
    padding: 6px 10px;
    text-align: left;
  }
  .rich-table th { background: #1d2129; font-weight: 700; }
  .rich-table td { background: #191c23; }

  .rich-alert {
    border-left: 3.5px solid var(--bl-blue);
    background: #1b2029;
    padding: 8px 12px;
    border-radius: 0 6px 6px 0;
    margin: 8px 0;
    font-size: 13px;
  }
  .rich-alert.WARNING, .rich-alert.CAUTION {
    border-left-color: var(--warn);
    background: #292218;
  }
  .rich-details {
    background: #1b1e25;
    border: 1px solid #343a46;
    border-radius: 6px;
    margin: 8px 0;
  }
  .rich-details summary {
    padding: 6px 11px;
    cursor: pointer;
    font-weight: 600;
    color: #e2e8f0;
  }
  .rich-details-body {
    padding: 8px 12px;
    border-top: 1px solid #2e3440;
  }

  .msg-footer {
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px solid #323844;
    display: flex;
    justify-content: flex-end;
  }

  /* Bottom Composer */
  .composer {
    background: var(--bg-header);
    border-top: 1px solid var(--border);
    padding: 10px 16px 12px 16px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    flex-shrink: 0;
  }
  .composer-box {
    display: flex;
    gap: 8px;
    align-items: flex-end;
  }
  .prompt-area {
    flex: 1;
    background: #14171c;
    color: var(--text);
    border: 1px solid #3d4454;
    border-radius: 7px;
    padding: 9px 11px;
    font-family: inherit;
    font-size: 13.5px;
    line-height: 1.45;
    resize: vertical;
    min-height: 54px;
    max-height: 220px;
    outline: none;
  }
  .prompt-area:focus { border-color: var(--bl-blue); }
  .error-banner {
    background: #3b1c20;
    border: 1px solid #7f1d1d;
    color: #fecaca;
    padding: 6px 12px;
    border-radius: 6px;
    font-size: 12.5px;
    display: none;
  }
</style>
</head>
<body>
<div class="app-shell">
  <header class="topbar">
    <div class="topbar-row">
      <div class="brand-group">
        <span class="bl-badge"></span>
        <strong style="font-size:13.5px;">Blender ACP 宽屏工作台</strong>
        <select id="preset-select" class="ctrl-select" onchange="onPresetChange(this.value)"></select>
        <button id="conn-btn" class="btn primary" onclick="onConnectToggle()">连接</button>
        <button id="new-sess-btn" class="btn" onclick="postAction({action:'new_session'})" style="display:none;">+ 新会话</button>
      </div>
      <div class="status-pill">
        <span id="status-dot" class="status-dot"></span>
        <span id="status-text">未连接</span>
      </div>
    </div>
    <div id="config-row" class="topbar-row" style="display:none;justify-content:flex-start;"></div>
    <div id="error-banner" class="error-banner"></div>
  </header>

  <section class="context-strip">
    <div class="ctx-controls">
      <div class="toggle-group">
        <label class="toggle-label" title="发消息时自动注入当前在 Blender 中鼠标选中的物体、网格点边面或节点">
          <input type="checkbox" id="chk-selection" checked onchange="setToggle('include_selection', this.checked)">
          <span>实时注入选中上下文</span>
        </label>
        <label class="toggle-label" title="保护你当前的编辑/雕刻/姿态模式、点边面模式与鼠标工具，防止 Agent 执行脚本后自动切回物体模式箭头">
          <input type="checkbox" id="chk-preserve-mode" checked onchange="setToggle('preserve_interaction_mode', this.checked)">
          <span>🔒 锁定原有编辑/指针模式</span>
        </label>
        <label class="toggle-label" title="发送时附带当前 3D 视口快照图像">
          <input type="checkbox" id="chk-viewport" onchange="setToggle('include_viewport', this.checked)">
          <span>📷 附带视口图</span>
        </label>
      </div>
      <div style="display:flex;gap:6px;">
        <button class="btn mini" onclick="postAction({action:'pin_selection'})">📌 锁定当前选中</button>
        <button class="btn mini" onclick="toggleJsonPreview()">🔍 查看上下文 JSON</button>
      </div>
    </div>
    <div id="chips-row" class="chips-row"></div>
    <pre id="json-drawer" class="json-drawer"></pre>
  </section>

  <div id="perm-area" class="perm-area"></div>

  <main id="chat-scroll" class="chat-scroll">
    <div class="empty-state">
      <div style="font-size:15px;font-weight:700;color:#e2e8f0;margin-bottom:6px;">鼠标在 Blender 点选对象，直接在此大窗对话</div>
      <div>你可以将此窗口自由拉宽或拖到副屏。在 Blender 3D 视口或节点编辑器中点选任何物体、网格面或材质节点，上方胶囊会实时同步，且不会改变你在 Blender 内的鼠标工具与编辑模式。</div>
    </div>
  </main>

  <footer class="composer">
    <div class="composer-box">
      <textarea id="prompt-input" class="prompt-area" placeholder="针对 Blender 当前选中对象输入指令... (Enter 发送，Shift+Enter 换行)"></textarea>
      <button id="send-btn" class="btn primary" style="height:54px;padding:0 18px;" onclick="onSendOrCancel()">发送 ↵</button>
    </div>
  </footer>
</div>

<script>
const UI_TOKEN = "__BLENDER_ACP_UI_TOKEN__";
let lastRevision = -1;
let currentStatus = "disconnected";
const openDetailsIds = new Set();
const codeStore = new Map();
let codeSeq = 0;

async function apiFetch(path, opts = {}) {
  const headers = Object.assign({ "X-ACP-Token": UI_TOKEN, "Content-Type": "application/json" }, opts.headers || {});
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  return await res.json();
}

async function postAction(payload) {
  try {
    await apiFetch("/api/action", { method: "POST", body: JSON.stringify(payload) });
    await pollState(true);
  } catch (e) {
    console.error(e);
  }
}

function setToggle(field, value) {
  postAction({ action: "set_toggle", field, value });
}

function onPresetChange(val) {
  postAction({ action: "set_preset", preset_id: val });
}

function onConnectToggle() {
  if (currentStatus === "ready" || currentStatus === "busy" || currentStatus === "connecting") {
    postAction({ action: "disconnect" });
  } else {
    const preset = document.getElementById("preset-select").value;
    postAction({ action: "connect", preset_id: preset });
  }
}

function onSendOrCancel() {
  if (currentStatus === "busy") {
    postAction({ action: "cancel_turn" });
    return;
  }
  const box = document.getElementById("prompt-input");
  const text = box.value.trim();
  if (!text) return;
  box.value = "";
  postAction({ action: "send_prompt", text });
}

document.getElementById("prompt-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    onSendOrCancel();
  }
});

async function toggleJsonPreview() {
  const drawer = document.getElementById("json-drawer");
  if (drawer.classList.contains("open")) {
    drawer.classList.remove("open");
    return;
  }
  drawer.textContent = "正在从 Blender 主线程采样精确上下文...";
  drawer.classList.add("open");
  const data = await apiFetch("/api/context_preview");
  drawer.textContent = JSON.stringify(data.payload || data, null, 2);
}

/* ---------- Safe Offline Markdown + Low-Level HTML Renderer ---------- */
function escHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatInline(raw) {
  let s = String(raw || "");
  // Strip incomplete trailing HTML tag while streaming
  s = s.replace(/<[a-zA-Z/!][^>\n]{0,80}$/, "");

  // Stash inline code spans (`...` and <code>...</code>) first
  const stash = [];
  const putStash = (htmlStr) => {
    const idx = stash.length;
    stash.push(htmlStr);
    return `\u0000STASH_${idx}\u0000`;
  };

  s = s.replace(/<code[^>]*>([\s\S]*?)<\/code>/gi, (_, inner) =>
    putStash(`<code class="inline">${escHtml(inner)}</code>`)
  );
  s = s.replace(/`([^`\n]+)`/g, (_, inner) =>
    putStash(`<code class="inline">${escHtml(inner)}</code>`)
  );
  s = s.replace(/<a\s+[^>]*?href=["'](https?:\/\/[^"']+)["'][^>]*>([\s\S]*?)<\/a>/gi, (_, url, label) =>
    putStash(`<a href="${escHtml(url)}" target="_blank" rel="noopener">${escHtml(label.replace(/<[^>]+>/g, ""))} ↗</a>`)
  );
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) =>
    putStash(`<a href="${escHtml(url)}" target="_blank" rel="noopener">${escHtml(label)} ↗</a>`)
  );

  // Convert safe inline HTML tags to markers before escaping
  s = s.replace(/<br\s*\/?>/gi, "\n");
  s = s.replace(/<(b|strong)>([\s\S]*?)<\/\1>/gi, (_, _t, inner) => putStash(`<strong>${escHtml(inner)}</strong>`));
  s = s.replace(/<(i|em)>([\s\S]*?)<\/\1>/gi, (_, _t, inner) => putStash(`<em>${escHtml(inner)}</em>`));
  s = s.replace(/<\/?[a-zA-Z][^>]*>/g, "");

  s = escHtml(s);
  s = s.replace(/\*\*\*(.+?)\*\*\*/g, "<strong><em>$1</em></strong>");
  s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/__(.+?)__/g, "<strong>$1</strong>");
  s = s.replace(/(?<!\w)\*([^*\n]+?)\*(?!\w)/g, "<em>$1</em>");
  s = s.replace(/\n/g, "<br>");

  s = s.replace(/\u0000STASH_(\d+)\u0000/g, (_, i) => stash[Number(i)] || "");
  return s;
}

function normalizeHtmlBlocks(raw) {
  let t = String(raw || "").replace(/\r\n/g, "\n");
  t = t.replace(/<pre([^>]*)>([\s\S]*?)(?:<\/pre>|$)/gi, (_, attrs, body) => {
    const lm = /language-([a-zA-Z0-9_+-]+)/i.exec(attrs || "");
    const lang = lm ? lm[1] : "";
    const clean = body.replace(/^\s*<code[^>]*>/i, "").replace(/<\/code>\s*$/i, "").trim();
    return `\n\`\`\`${lang}\n${clean}\n\`\`\`\n`;
  });
  t = t.replace(/<table[^>]*>([\s\S]*?)(?:<\/table>|$)/gi, (_, body) => {
    const trs = [...body.matchAll(/<tr[^>]*>([\s\S]*?)(?:<\/tr>|$)/gi)];
    const rows = [];
    let hdr = false;
    for (const tr of trs) {
      const cells = [...tr[1].matchAll(/<(th|td)[^>]*>([\s\S]*?)<\/\1>/gi)].map(c => c[2].replace(/\n+/g, " ").trim());
      if (!cells.length) continue;
      rows.push("| " + cells.join(" | ") + " |");
      if (!hdr) {
        rows.push("| " + cells.map(() => "---").join(" | ") + " |");
        hdr = true;
      }
    }
    return rows.length ? "\n" + rows.join("\n") + "\n" : "";
  });
  return t;
}

function renderSegmentMarkdown(seg, keyPrefix) {
  const norm = normalizeHtmlBlocks(seg);
  const lines = norm.split("\n");
  let out = "";
  let i = 0;
  let codeIdx = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) { i++; continue; }

    // Fenced code block
    const fm = /^\s*(`{3,}|~{3,})\s*([a-zA-Z0-9_+-]*)\s*$/.exec(line);
    if (fm) {
      const ch = fm[1][0];
      const flen = fm[1].length;
      const lang = (fm[2] || "text").toLowerCase();
      const closeRe = new RegExp(`^\\s*\\${ch}{${flen},}\\s*$`);
      i++;
      const clines = [];
      let closed = false;
      while (i < lines.length) {
        if (closeRe.test(lines[i])) { closed = true; i++; break; }
        clines.push(lines[i]);
        i++;
      }
      codeIdx++;
      const cid = `${keyPrefix}_c${codeIdx}`;
      const rawCode = clines.join("\n");
      codeStore.set(cid, rawCode);
      const canRun = closed && (lang === "python" || lang === "py" || lang === "bpy");
      out += `<div class="code-card">
        <div class="code-bar">
          <span>${escHtml(lang.toUpperCase())}${closed ? "" : " · 生成中..."}</span>
          <div style="display:flex;gap:6px;">
            <button class="btn mini" onclick="copyCode('${cid}', this)">📋 复制</button>
            ${canRun ? `<button class="btn mini primary" onclick="runCode('${cid}', this)">▶ 在 Blender 试运行</button>` : ""}
          </div>
        </div>
        <pre class="code-pre">${escHtml(rawCode)}</pre>
      </div>`;
      continue;
    }

    // Heading
    const hm = /^\s*(#{1,4})\s+(.+?)\s*$/.exec(line);
    if (hm) {
      const lvl = hm[1].length;
      out += `<h${lvl}>${formatInline(hm[2])}</h${lvl}>`;
      i++;
      continue;
    }

    // Pipe table
    if (trimmed.includes("|") && i + 1 < lines.length && /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(lines[i + 1])) {
      const parseCells = (r) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => formatInline(c.trim()));
      const headers = parseCells(line);
      i += 2;
      let rowsHtml = "";
      while (i < lines.length && lines[i].trim().includes("|")) {
        const rc = parseCells(lines[i]);
        rowsHtml += "<tr>" + headers.map((_, idx) => `<td>${rc[idx] || ""}</td>`).join("") + "</tr>";
        i++;
      }
      out += `<table class="rich-table"><thead><tr>${headers.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rowsHtml}</tbody></table>`;
      continue;
    }

    // Blockquote / Alert
    if (trimmed.startsWith(">")) {
      const qlines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qlines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      let kind = "NOTE";
      const am = /^\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i.exec(qlines[0] || "");
      if (am) {
        kind = am[1].toUpperCase();
        if (am[2].trim()) qlines[0] = am[2].trim(); else qlines.shift();
      }
      out += `<div class="rich-alert ${kind}">${formatInline(qlines.join("\n"))}</div>`;
      continue;
    }

    // Lists
    const lm = /^(\s*)(?:([-*+•])|(\d+)[.)])\s+(.+)$/.exec(line);
    if (lm) {
      const ordered = Boolean(lm[3]);
      const tag = ordered ? "ol" : "ul";
      let itemsHtml = "";
      while (i < lines.length) {
        const cur = /^(\s*)(?:([-*+•])|(\d+)[.)])\s+(.+)$/.exec(lines[i]);
        if (!cur) break;
        itemsHtml += `<li>${formatInline(cur[4])}</li>`;
        i++;
      }
      out += `<${tag}>${itemsHtml}</${tag}>`;
      continue;
    }

    // Paragraph
    const plines = [line];
    i++;
    while (i < lines.length && lines[i].trim() && !/^\s*(`{3,}|~{3,}|#{1,4}\s|>|[-*+•]\s|\d+[.)]\s)/.test(lines[i])) {
      plines.push(lines[i]);
      i++;
    }
    out += `<p>${formatInline(plines.join("\n"))}</p>`;
  }
  return out;
}

function renderRichMessage(raw, msgId) {
  if (!raw || !raw.trim()) return "";
  const re = /<details(\s+[^>]*)?>/gi;
  let pos = 0;
  let m;
  let htmlOut = "";
  let dIdx = 0;

  while ((m = re.exec(raw)) !== null) {
    if (m.index > pos) {
      htmlOut += renderSegmentMarkdown(raw.slice(pos, m.index), `${msgId}_s${pos}`);
    }
    const afterOpen = m.index + m[0].length;
    const closeMatch = /<\/details\s*>/i.exec(raw.slice(afterOpen));
    let inner;
    if (closeMatch) {
      inner = raw.slice(afterOpen, afterOpen + closeMatch.index);
      pos = afterOpen + closeMatch.index + closeMatch[0].length;
      re.lastIndex = pos;
    } else {
      inner = raw.slice(afterOpen);
      pos = raw.length;
      re.lastIndex = pos;
    }
    let summary = "展开详情";
    const sm = /<summary[^>]*>([\s\S]*?)<\/summary\s*>/i.exec(inner);
    if (sm) {
      summary = sm[1].replace(/<[^>]+>/g, "").trim() || summary;
      inner = inner.slice(0, sm.index) + inner.slice(sm.index + sm[0].length);
    }
    dIdx++;
    const did = `${msgId}_det_${dIdx}`;
    const isOpen = openDetailsIds.has(did) || /open/i.test(m[1] || "");
    htmlOut += `<details class="rich-details" data-did="${did}" ${isOpen ? "open" : ""} ontoggle="trackDetails(this)">
      <summary>${escHtml(summary)}</summary>
      <div class="rich-details-body">${renderSegmentMarkdown(inner, did)}</div>
    </details>`;
  }
  if (pos < raw.length) {
    htmlOut += renderSegmentMarkdown(raw.slice(pos), `${msgId}_s${pos}`);
  }
  return htmlOut;
}

function trackDetails(el) {
  const id = el.getAttribute("data-did");
  if (!id) return;
  if (el.open) openDetailsIds.add(id); else openDetailsIds.delete(id);
}

async function copyCode(cid, btn) {
  const txt = codeStore.get(cid) || "";
  await navigator.clipboard.writeText(txt);
  const old = btn.textContent;
  btn.textContent = "✓ 已复制";
  setTimeout(() => { btn.textContent = old; }, 1200);
}

async function runCode(cid, btn) {
  const txt = codeStore.get(cid) || "";
  const old = btn.textContent;
  btn.textContent = "执行中...";
  await postAction({ action: "run_code", code: txt });
  btn.textContent = "✓ 已执行";
  setTimeout(() => { btn.textContent = old; }, 1400);
}

/* ---------- State Sync Loop ---------- */
function renderState(st) {
  currentStatus = st.status;

  // Presets
  const pSel = document.getElementById("preset-select");
  if (!pSel.options.length && st.presets) {
    pSel.innerHTML = st.presets.map(p => `<option value="${escHtml(p[0])}">${escHtml(p[1])}</option>`).join("");
  }
  if (document.activeElement !== pSel && st.selected_preset) {
    pSel.value = st.selected_preset;
  }

  // Connection controls
  const connBtn = document.getElementById("conn-btn");
  const newBtn = document.getElementById("new-sess-btn");
  if (st.status === "ready" || st.status === "busy") {
    connBtn.textContent = "断开";
    connBtn.className = "btn danger";
    newBtn.style.display = "inline-flex";
  } else if (st.status === "connecting") {
    connBtn.textContent = "取消连接";
    connBtn.className = "btn";
    newBtn.style.display = "none";
  } else {
    connBtn.textContent = "连接";
    connBtn.className = "btn primary";
    newBtn.style.display = "none";
  }

  // Status pill
  document.getElementById("status-dot").className = "status-dot " + st.status;
  const portTxt = st.mcp_port ? ` · MCP:${st.mcp_port}` : "";
  document.getElementById("status-text").textContent = (st.status_detail || st.status) + portTxt;

  // Error banner
  const errEl = document.getElementById("error-banner");
  if (st.last_error) {
    errEl.style.display = "block";
    errEl.textContent = "错误: " + st.last_error;
  } else {
    errEl.style.display = "none";
  }

  // Dynamic ACP configOptions
  const cfgRow = document.getElementById("config-row");
  if (st.config_options && st.config_options.length) {
    cfgRow.style.display = "flex";
    cfgRow.innerHTML = st.config_options.map(opt => {
      const optsHtml = opt.options.map(ch =>
        `<option value="${escHtml(ch.value)}" ${ch.value === opt.current_value ? "selected" : ""}>${escHtml(opt.name)}: ${escHtml(ch.name)}</option>`
      ).join("");
      return `<select class="ctrl-select" onchange="postAction({action:'set_config', option_id:'${escHtml(opt.id)}', value:this.value})">${optsHtml}</select>`;
    }).join("");
  } else {
    cfgRow.style.display = "none";
  }

  // Toggles
  document.getElementById("chk-selection").checked = Boolean(st.include_selection);
  document.getElementById("chk-preserve-mode").checked = Boolean(st.preserve_interaction_mode);
  document.getElementById("chk-viewport").checked = Boolean(st.include_viewport);

  // Live Context Chips
  const chipsRow = document.getElementById("chips-row");
  let chipsHtml = "";
  for (const pin of (st.pinned_items || [])) {
    chipsHtml += `<span class="chip pinned">📌 ${escHtml(pin.label)} <button class="chip-rm" title="移除锁定" onclick="postAction({action:'remove_pin', pin_id:'${escHtml(pin.pin_id)}'})">×</button></span>`;
  }
  (st.live_badges || []).forEach((b, idx) => {
    if (b.startsWith("📌 ")) return;
    chipsHtml += `<span class="chip ${idx === 0 ? "active-focus" : ""}">${escHtml(b)}</span>`;
  });
  chipsRow.innerHTML = chipsHtml;

  // Permissions
  const permArea = document.getElementById("perm-area");
  permArea.innerHTML = (st.pending_permissions || []).map(p => {
    const btns = (p.options || []).map(o => {
      const isAllow = /allow/i.test(o.kind || o.option_id);
      const isAlways = /always/i.test(o.kind || "");
      return `<button class="btn ${isAllow ? "primary" : ""}" onclick="postAction({action:'resolve_permission', request_id:'${escHtml(p.request_id)}', option_id:'${escHtml(o.option_id)}', always_session:${isAlways}})">${escHtml(o.name)}</button>`;
    }).join("");
    return `<div class="perm-card">
      <div class="perm-title">🔒 权限请求：${escHtml(p.title)}</div>
      ${p.detail ? `<div class="perm-detail">${escHtml(p.detail)}</div>` : ""}
      <div style="display:flex;gap:8px;flex-wrap:wrap;">${btns}</div>
    </div>`;
  }).join("");

  // Send / Cancel button
  const sendBtn = document.getElementById("send-btn");
  if (st.status === "busy") {
    sendBtn.textContent = "⏹ 停止";
    sendBtn.className = "btn danger";
  } else {
    sendBtn.textContent = "发送 ↵";
    sendBtn.className = "btn primary";
  }

  // Messages
  const scroller = document.getElementById("chat-scroll");
  const nearBottom = (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight) < 90;

  if (st.messages && st.messages.length) {
    scroller.innerHTML = st.messages.map(m => {
      if (m.role === "user") {
        const bHtml = (m.context_badges || []).length
          ? `<div class="user-badges">${m.context_badges.map(x => `<span class="user-badge">${escHtml(x)}</span>`).join("")}</div>`
          : "";
        return `<div class="msg-card user">
          <div class="msg-meta"><span class="msg-author">你</span></div>
          ${bHtml}
          <div style="white-space:pre-wrap;">${escHtml(m.text)}</div>
        </div>`;
      }

      const thId = `${m.message_id}_thought`;
      const thOpen = openDetailsIds.has(thId);
      const thoughtHtml = (m.thought && m.thought.trim())
        ? `<details class="thought-box" data-did="${thId}" ${thOpen ? "open" : ""} ontoggle="trackDetails(this)">
            <summary>💭 思考过程 (${m.thought.length} 字)</summary>
            <div class="thought-content">${escHtml(m.thought)}</div>
          </details>`
        : "";

      const toolsHtml = (m.tool_calls && m.tool_calls.length)
        ? `<div class="tool-list">${m.tool_calls.map(tc =>
            `<div class="tool-pill ${escHtml(tc.status)}"><span>⚡ ${escHtml(tc.title)}</span><span>${escHtml(tc.status)}</span></div>`
          ).join("")}</div>`
        : "";

      const bodyHtml = renderRichMessage(m.text, m.message_id)
        || (m.is_streaming ? `<span style="color:var(--text-muted);">正在思考并生成响应...</span>` : "");

      const undoHtml = (m.undo_steps > 0)
        ? `<div class="msg-footer">
            <button class="btn mini" onclick="postAction({action:'undo', steps:${Number(m.undo_steps)}})">↩ 撤销本轮 Blender 修改 (${Number(m.undo_steps)} 步)</button>
          </div>`
        : "";

      return `<div class="msg-card assistant">
        <div class="msg-meta">
          <span class="msg-author">${escHtml(st.agent_name || "ACP Agent")}</span>
          <span>${m.is_streaming ? "● 流式输出中..." : ""}</span>
        </div>
        ${thoughtHtml}
        ${toolsHtml}
        <div class="rich-body">${bodyHtml}</div>
        ${undoHtml}
      </div>`;
    }).join("");

    if (nearBottom) {
      scroller.scrollTop = scroller.scrollHeight;
    }
  }
}

async function pollState(force = false) {
  try {
    const revParam = force ? -1 : lastRevision;
    const data = await apiFetch(`/api/state?since_rev=${revParam}`);
    if (!data.unchanged) {
      lastRevision = data.revision;
      renderState(data);
    }
  } catch (e) {
    // Ignore transient poll errors during shutdown
  }
}

setInterval(() => pollState(false), 160);
pollState(true);
</script>
</body>
</html>
"""
