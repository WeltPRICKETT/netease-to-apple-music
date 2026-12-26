"""Environment health checks (`ncm2am doctor`) for macOS, NetEase, Apple Music, AGY & Codex."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .apple_snapshot import probe_music_automation
from .netease import detect_logged_in_account, discover_cookie_path, discover_sqlite_path, read_netease_cookies_ro


def find_cua_driver_binary() -> str | None:
    """Discover cua-driver dynamically without hardcoding any username or home directory."""
    env_bin = os.environ.get("CUA_DRIVER_PATH", "").strip()
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin
    on_path = shutil.which("cua-driver")
    if on_path:
        return on_path
    candidates = (
        Path.home() / ".local/bin/cua-driver",
        Path("/Applications/CuaDriver.app/Contents/MacOS/cua-driver"),
        Path("/opt/homebrew/bin/cua-driver"),
        Path("/usr/local/bin/cua-driver"),
    )
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def probe_system_events_ax(timeout_s: float = 6.0) -> dict[str, Any]:
    """Check whether System Events Accessibility inspection works for Music.app."""
    script = (
        'const se = Application("System Events"); '
        'const enabled = Boolean(se.uiElementsEnabled()); '
        'const procs = se.processes.whose({bundleIdentifier: "com.apple.Music"}); '
        'JSON.stringify({ui_elements_enabled: enabled, music_running: procs.length > 0, '
        'music_windows: procs.length > 0 ? procs[0].windows.length : 0})'
    )
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if proc.returncode != 0:
        return {
            "ok": False,
            "error": (proc.stderr or proc.stdout).strip(),
            "hint": (
                "Grant Accessibility permission to your terminal/agent host in "
                "System Settings -> Privacy & Security -> Accessibility."
            ),
        }
    import json

    info = json.loads(proc.stdout.strip())
    ok = bool(info.get("ui_elements_enabled"))
    result: dict[str, Any] = {"ok": ok, **info}
    if not ok:
        result["hint"] = (
            "Accessibility UI scripting is not granted for this process. "
            "Enable it in System Settings -> Privacy & Security -> Accessibility "
            "(or install optional cua-driver for background UI automation)."
        )
    return result


def probe_cua_driver(timeout_s: float = 5.0) -> dict[str, Any]:
    binary = find_cua_driver_binary()
    if not binary:
        return {
            "installed": False,
            "binary": None,
            "note": "Optional. Native macOS JXA/Accessibility backend works without cua-driver.",
        }
    try:
        proc = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=timeout_s)
        first_line = (proc.stdout or proc.stderr or "").strip().splitlines()[0] if (proc.stdout or proc.stderr) else ""
        return {
            "installed": proc.returncode == 0,
            "binary": binary,
            "version": first_line,
        }
    except Exception as exc:
        return {"installed": False, "binary": binary, "error": str(exc)}


def probe_netease(check_network: bool = True, cookies_path: Path | None = None) -> dict[str, Any]:
    cookie_file = discover_cookie_path(cookies_path)
    sqlite_file = discover_sqlite_path()
    has_env_token = bool(os.environ.get("NETEASE_MUSIC_U", "").strip())
    result: dict[str, Any] = {
        "cookie_source": "env:NETEASE_MUSIC_U" if (has_env_token and cookies_path is None) else (str(cookie_file) if cookie_file else None),
        "sqlite_present": sqlite_file is not None,
        "auth_ready": False,
    }
    try:
        cookies = read_netease_cookies_ro(cookies_path)
        result["auth_ready"] = "MUSIC_U" in cookies
        if check_network and result["auth_ready"]:
            hdr = f"MUSIC_U={cookies['MUSIC_U']}; os=osx"
            acc = detect_logged_in_account(hdr)
            result["account_detected"] = True
            result["user_id"] = acc["user_id"]
    except Exception as exc:
        result["error"] = str(exc)
    return result


def probe_agent_integrations() -> dict[str, Any]:
    import json

    home = Path.home()
    agy_mcp_path = home / ".gemini/config/mcp_config.json"
    codex_cfg_path = home / ".codex/config.toml"

    agy_mcp_registered = False
    if agy_mcp_path.is_file():
        try:
            data = json.loads(agy_mcp_path.read_text(encoding="utf-8") or "{}")
            agy_mcp_registered = "ncm2am" in (data.get("mcpServers") or {})
        except Exception:
            agy_mcp_registered = False

    codex_mcp_registered = False
    if codex_cfg_path.is_file():
        try:
            codex_mcp_registered = "[mcp_servers.ncm2am]" in codex_cfg_path.read_text(encoding="utf-8")
        except Exception:
            codex_mcp_registered = False

    return {
        "cli_symlink": (home / ".local/bin/ncm2am").exists(),
        "shared_skill": (home / ".agents/skills/netease-to-apple-music/SKILL.md").exists(),
        "antigravity_skill": (home / ".gemini/config/skills/netease-to-apple-music/SKILL.md").exists(),
        "codex_skill": (home / ".codex/skills/netease-to-apple-music/SKILL.md").exists(),
        "antigravity_mcp_registered": agy_mcp_registered,
        "codex_mcp_registered": codex_mcp_registered,
    }


def doctor_report(*, check_network: bool = True, cookies_path: Path | None = None) -> dict[str, Any]:
    """Run full environment diagnostics without leaking credentials."""
    is_macos = platform.system() == "Darwin"
    netease_info = probe_netease(check_network=check_network, cookies_path=cookies_path)
    music_info = probe_music_automation() if is_macos else {"ok": False, "error": "macOS_only"}
    ax_info = probe_system_events_ax() if is_macos else {"ok": False, "error": "macOS_only"}
    cua_info = probe_cua_driver() if is_macos else {"installed": False}
    recommended_backend = "cua" if cua_info.get("installed") else ("native" if ax_info.get("ok") else "none")
    ready = bool(
        is_macos
        and netease_info.get("auth_ready")
        and music_info.get("ok")
        and (cua_info.get("installed") or ax_info.get("ok"))
    )
    return {
        "version": __version__,
        "platform": platform.platform(),
        "is_macos": is_macos,
        "python": sys.version.split()[0],
        "ready_for_migration": ready,
        "recommended_backend": recommended_backend,
        "netease": netease_info,
        "apple_music_automation": music_info,
        "macos_accessibility": ax_info,
        "cua_driver": cua_info,
        "agent_integrations": probe_agent_integrations(),
    }
