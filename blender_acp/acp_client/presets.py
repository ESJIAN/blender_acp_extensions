"""CLI Agent preset registry and cross-platform executable resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shlex
import shutil
import sys


@dataclass
class ResolvedAgentCommand:
    preset_id: str
    display_name: str
    executable: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


AGENT_PRESETS: list[tuple[str, str, str]] = [
    ("antigravity", "Antigravity CLI (agy acp)", "Native Google Antigravity CLI ACP stdio server"),
    ("codex", "Codex CLI (codex-acp)", "OpenAI Codex CLI via @zed-industries/codex-acp"),
    ("claude_code", "Claude Code (claude-code-acp)", "Anthropic Claude Code via @zed-industries/claude-code-acp"),
    ("custom", "Custom ACP Command", "User-defined ACP stdio executable and arguments"),
]


def _which_candidates(names: list[str], extra_paths: list[str] | None = None) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for candidate in extra_paths or []:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    return None


def _find_agy_executable() -> str | None:
    local_app = os.environ.get("LOCALAPPDATA", "")
    user_profile = os.environ.get("USERPROFILE", "")
    extras = [
        r"D:\Tools\antigravity\cli\agy.exe",
        os.path.join(local_app, "Programs", "antigravity", "cli", "agy.exe") if local_app else "",
        os.path.join(local_app, "antigravity", "cli", "agy.exe") if local_app else "",
        os.path.join(user_profile, ".antigravity", "bin", "agy.exe") if user_profile else "",
        "/usr/local/bin/agy",
    ]
    return _which_candidates(["agy", "agy.exe"], extras)


def _find_npx_executable() -> str | None:
    appdata = os.environ.get("APPDATA", "")
    extras = [
        r"D:\Computer\SDK\NodeJs\node-v24.13.1-win-x64\npx.cmd",
        os.path.join(appdata, "npm", "npx.cmd") if appdata else "",
        r"C:\Program Files\nodejs\npx.cmd",
    ]
    if sys.platform == "win32":
        return _which_candidates(["npx.cmd", "npx.exe", "npx"], extras)
    return _which_candidates(["npx"], extras)


def resolve_agent_command(
    preset_id: str,
    custom_command: str = "",
    extra_env: dict[str, str] | None = None,
    extra_dirs: list[str] | None = None,
) -> ResolvedAgentCommand:
    """Resolve an ACP agent preset or custom command string into an executable + args."""
    env = dict(extra_env or {})

    if preset_id == "custom" or custom_command.strip():
        raw = custom_command.strip()
        if not raw:
            raise ValueError("Custom ACP command is empty. Please configure an ACP command in preferences.")
        parts = shlex.split(raw, posix=(sys.platform != "win32"))
        if not parts:
            raise ValueError("Failed to parse custom ACP command.")
        exe_token = parts[0].strip('"').strip("'")
        resolved_exe = shutil.which(exe_token) or exe_token
        if not Path(resolved_exe).exists() and shutil.which(resolved_exe) is None:
            raise FileNotFoundError(f"Executable not found: {exe_token}")
        return ResolvedAgentCommand(
            preset_id=preset_id,
            display_name=f"Custom ({Path(resolved_exe).name})",
            executable=resolved_exe,
            args=parts[1:],
            env=env,
        )

    if preset_id == "antigravity":
        exe = _find_agy_executable()
        if not exe:
            raise FileNotFoundError(
                "Antigravity CLI ('agy') not found in PATH. Install Antigravity CLI or specify a custom command."
            )
        args = ["acp"]
        for d in extra_dirs or []:
            if d:
                args.extend(["--add-dir", d])
        return ResolvedAgentCommand(
            preset_id="antigravity",
            display_name="Antigravity CLI (agy acp)",
            executable=exe,
            args=args,
            env=env,
        )

    if preset_id == "codex":
        direct = _which_candidates(["codex-acp.cmd", "codex-acp.exe", "codex-acp"] if sys.platform == "win32" else ["codex-acp"])
        if direct:
            return ResolvedAgentCommand(
                preset_id="codex",
                display_name="Codex CLI (codex-acp)",
                executable=direct,
                args=[],
                env=env,
            )
        npx = _find_npx_executable()
        if not npx:
            raise FileNotFoundError("Neither 'codex-acp' nor 'npx' was found in PATH.")
        return ResolvedAgentCommand(
            preset_id="codex",
            display_name="Codex CLI (npx codex-acp)",
            executable=npx,
            args=["-y", "@zed-industries/codex-acp"],
            env=env,
        )

    if preset_id == "claude_code":
        direct = _which_candidates(
            ["claude-code-acp.cmd", "claude-code-acp.exe", "claude-code-acp"]
            if sys.platform == "win32"
            else ["claude-code-acp"]
        )
        if direct:
            return ResolvedAgentCommand(
                preset_id="claude_code",
                display_name="Claude Code (claude-code-acp)",
                executable=direct,
                args=[],
                env=env,
            )
        npx = _find_npx_executable()
        if not npx:
            raise FileNotFoundError("Neither 'claude-code-acp' nor 'npx' was found in PATH.")
        return ResolvedAgentCommand(
            preset_id="claude_code",
            display_name="Claude Code (npx claude-code-acp)",
            executable=npx,
            args=["-y", "@zed-industries/claude-code-acp"],
            env=env,
        )

    raise ValueError(f"Unknown ACP preset: {preset_id}")
