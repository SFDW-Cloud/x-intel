"""Multi-Agent MCP configuration detector, backup manager, and lossless one-click installer.

Supports 17 mainstream desktop IDEs, terminal Agent CLIs, and AI clients + Streamable HTTP:
  - Desktop AI IDEs: Antigravity, Cursor, Windsurf, VS Code (GitHub Copilot), Trae, Qoder, Kiro, ZCode
  - Terminal Agent CLIs: Claude Code, OpenAI Codex (config.toml), Gemini CLI, OpenCode
  - Desktop Clients & Extensions: Claude Desktop, WorkBuddy, Cherry Studio, Cline, Roo Code
  - Remote / Workflow Agents: Streamable HTTP (`http://127.0.0.1:18765/mcp` for Dify, n8n, LangGraph)
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
from typing import Any

from .config import PROJECT_ROOT

SUPPORTED_CLIENTS = [
    "all",
    "detect",
    "antigravity",
    "cursor",
    "windsurf",
    "vscode",
    "trae",
    "qoder",
    "kiro",
    "zcode",
    "claude-code",
    "codex",
    "gemini-cli",
    "opencode",
    "claude-desktop",
    "workbuddy",
    "cherry-studio",
    "cline",
    "roo-code",
    "http",
]


def build_stdio_entry() -> dict[str, Any]:
    return {
        "command": sys.executable,
        "args": ["-m", "x_intel.mcp_server"],
        "env": {
            "PYTHONPATH": str(PROJECT_ROOT),
            "PYTHONUTF8": "1",
            "X_INTEL_DATA_DIR": str(PROJECT_ROOT / "data"),
        },
    }


def _roaming_dir() -> Path:
    home = Path.home()
    sys_name = platform.system().lower()
    if sys_name == "windows":
        return Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming")))
    if sys_name == "darwin":
        return home / "Library" / "Application Support"
    return home / ".config"


def resolve_client_config_path(client: str) -> Path | None:
    home = Path.home()
    roaming = _roaming_dir()
    c = client.lower()

    mapping: dict[str, Path] = {
        "antigravity": home / ".gemini" / "config" / "mcp_config.json",
        "cursor": home / ".cursor" / "mcp.json",
        "windsurf": home / ".codeium" / "windsurf" / "mcp_config.json",
        "vscode": Path.cwd() / ".vscode" / "mcp.json",
        "trae": home / ".trae" / "mcp.json",
        "qoder": home / ".qoder" / "mcp.json",
        "kiro": home / ".kiro" / "settings" / "mcp.json",
        "zcode": home / ".zcode" / "mcp.json",
        "claude-code": home / ".claude.json",
        "codex": home / ".codex" / "config.toml",
        "gemini-cli": home / ".gemini" / "settings.json",
        "opencode": home / ".config" / "opencode" / "opencode.json",
        "claude-desktop": roaming / "Claude" / "claude_desktop_config.json",
        "workbuddy": home / ".workbuddy" / "mcp.json",
        "cherry-studio": roaming / "CherryStudio" / "config" / "mcp.json",
        "cline": roaming / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json",
        "roo-code": roaming / "Code" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json",
    }
    return mapping.get(c)


def detect_installed_clients() -> list[dict[str, Any]]:
    """Fast zero-subprocess detection of installed AI clients on the current machine."""
    home = Path.home()
    roaming = _roaming_dir()
    probes: list[tuple[str, Path]] = [
        ("antigravity", home / ".gemini" / "antigravity"),
        ("cursor", home / ".cursor"),
        ("windsurf", home / ".codeium" / "windsurf"),
        ("vscode", roaming / "Code"),
        ("trae", home / ".trae"),
        ("qoder", home / ".qoder"),
        ("kiro", home / ".kiro"),
        ("zcode", home / ".zcode"),
        ("claude-code", home / ".claude.json"),
        ("codex", home / ".codex"),
        ("gemini-cli", home / ".gemini"),
        ("opencode", home / ".config" / "opencode"),
        ("claude-desktop", roaming / "Claude"),
        ("workbuddy", home / ".workbuddy"),
        ("cherry-studio", roaming / "CherryStudio"),
        ("cline", roaming / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev"),
        ("roo-code", roaming / "Code" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline"),
    ]
    found = []
    for name, marker in probes:
        cfg_path = resolve_client_config_path(name)
        detected = marker.exists() or (cfg_path is not None and cfg_path.exists())
        found.append(
            {
                "client": name,
                "detected": detected,
                "config_path": str(cfg_path) if cfg_path else None,
            }
        )
    return found


def _build_codex_toml_block() -> str:
    py_esc = sys.executable.replace("\\", "\\\\")
    root_esc = str(PROJECT_ROOT).replace("\\", "\\\\")
    data_esc = str(PROJECT_ROOT / "data").replace("\\", "\\\\")
    return (
        "[mcp_servers.x-intel]\n"
        f'command = "{py_esc}"\n'
        'args = ["-m", "x_intel.mcp_server"]\n'
        f'env = {{ PYTHONPATH = "{root_esc}", PYTHONUTF8 = "1", X_INTEL_DATA_DIR = "{data_esc}" }}\n'
    )


def generate_client_snippet(client: str, http_port: int = 18765) -> dict[str, Any]:
    entry = build_stdio_entry()
    c = client.lower()

    if c == "detect":
        return {"detected_clients": detect_installed_clients()}
    if c == "vscode":
        return {"servers": {"x-intel": {"type": "stdio", **entry}}}
    if c == "opencode":
        return {
            "mcp": {
                "x-intel": {
                    "type": "local",
                    "command": [entry["command"], *entry["args"]],
                    "environment": entry["env"],
                }
            }
        }
    if c == "zcode":
        return {"mcp": {"servers": {"x-intel": entry}}}
    if c == "codex":
        return {"toml": _build_codex_toml_block()}
    if c == "http":
        return {"mcpServers": {"x-intel": {"url": f"http://127.0.0.1:{http_port}/mcp"}}}
    if c == "all":
        return {
            "stdio_mcpServers (Antigravity / Claude Desktop / Cursor / Windsurf / Trae / Qoder / Kiro / Gemini CLI / Cherry Studio / WorkBuddy / Cline / Roo Code)": {
                "mcpServers": {"x-intel": entry}
            },
            "vscode_copilot (.vscode/mcp.json)": {"servers": {"x-intel": {"type": "stdio", **entry}}},
            "opencode (opencode.json)": {
                "mcp": {"x-intel": {"type": "local", "command": [entry["command"], *entry["args"]], "environment": entry["env"]}}
            },
            "openai_codex (~/.codex/config.toml)": _build_codex_toml_block(),
            "streamable_http (Run `xintel serve` first; for Dify / n8n / LangGraph / remote agents)": {
                "mcpServers": {"x-intel": {"url": f"http://127.0.0.1:{http_port}/mcp"}}
            },
            "claude_code_cli": (
                f'claude mcp add x-intel -e PYTHONPATH="{PROJECT_ROOT}" '
                f'-e PYTHONUTF8=1 -- "{sys.executable}" -m x_intel.mcp_server'
            ),
        }
    return {"mcpServers": {"x-intel": entry}}


def _backup_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    backup_dir = PROJECT_ROOT / "data" / "config_backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = backup_dir / f"{path.stem}_{ts}{path.suffix}"
    shutil.copy2(path, dst)
    return str(dst)


def install_to_client(client: str, *, write: bool = False, http_port: int = 18765) -> dict[str, Any]:
    c = client.lower()
    snippet = generate_client_snippet(c, http_port=http_port)
    target_path = resolve_client_config_path(c)

    if not write or target_path is None:
        return {
            "ok": True,
            "client": c,
            "written": False,
            "target_path": str(target_path) if target_path else None,
            "config": snippet,
        }

    target_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = _backup_file(target_path)

    # Special TOML handling for OpenAI Codex
    if c == "codex":
        existing_toml = target_path.read_text(encoding="utf-8") if target_path.is_file() else ""
        cleaned = re.sub(r"(?ms)^\[mcp_servers\.x-intel\]\r?\n(?:^(?!\[).*\r?\n?)*", "", existing_toml).rstrip()
        block = _build_codex_toml_block()
        final_toml = (cleaned + "\n\n" + block) if cleaned else block
        target_path.write_text(final_toml, encoding="utf-8")
        return {
            "ok": True,
            "client": c,
            "written": True,
            "target_path": str(target_path),
            "backup_path": backup_path,
            "config": snippet,
        }

    existing: dict[str, Any] = {}
    if target_path.is_file():
        try:
            loaded = json.loads(target_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            pass

    if c == "vscode":
        bucket = existing.get("servers") if isinstance(existing.get("servers"), dict) else {}
        bucket["x-intel"] = snippet["servers"]["x-intel"]
        existing["servers"] = bucket
    elif c == "opencode":
        bucket = existing.get("mcp") if isinstance(existing.get("mcp"), dict) else {}
        bucket["x-intel"] = snippet["mcp"]["x-intel"]
        existing["mcp"] = bucket
    elif c == "zcode":
        mcp_obj = existing.get("mcp") if isinstance(existing.get("mcp"), dict) else {}
        srv_obj = mcp_obj.get("servers") if isinstance(mcp_obj.get("servers"), dict) else {}
        srv_obj["x-intel"] = snippet["mcp"]["servers"]["x-intel"]
        mcp_obj["servers"] = srv_obj
        existing["mcp"] = mcp_obj
    else:
        bucket = existing.get("mcpServers") if isinstance(existing.get("mcpServers"), dict) else {}
        bucket["x-intel"] = snippet["mcpServers"]["x-intel"]
        existing["mcpServers"] = bucket

    target_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "ok": True,
        "client": c,
        "written": True,
        "target_path": str(target_path),
        "backup_path": backup_path,
        "config": snippet,
    }
