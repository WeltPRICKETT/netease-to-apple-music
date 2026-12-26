#!/usr/bin/env python3
"""Portable idempotent installer & uninstaller for ncm2am across Antigravity (AGY), Codex, and Cursor on macOS."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
NCM2AM_BIN = os.path.join(REPO_ROOT, "bin", "ncm2am")
BUNDLED_SKILL_DIR = os.path.join(REPO_ROOT, "skills", "netease-to-apple-music")
HOME = os.path.expanduser("~")
SERVER_NAME = "ncm2am"
SKILL_NAME = "netease-to-apple-music"


def detect_python_bin() -> str:
    for candidate in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", shutil.which("python3"), sys.executable):
        if candidate and os.path.exists(candidate):
            return candidate
    return sys.executable


def build_default_path() -> str:
    local_bin = os.path.join(HOME, ".local", "bin")
    parts = [local_bin, "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return os.pathsep.join(parts)


def ensure_symlink(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.islink(dst) or os.path.exists(dst):
        if os.path.realpath(dst) == os.path.realpath(src):
            return
        if os.path.islink(dst):
            os.unlink(dst)
        else:
            raise RuntimeError(f"Refusing to overwrite existing non-symlink path: {dst}")
    os.symlink(src, dst)


def remove_symlink_if_ours(dst: str, target_prefix: str) -> bool:
    if os.path.islink(dst) and os.path.realpath(dst).startswith(os.path.realpath(target_prefix)):
        os.unlink(dst)
        return True
    return False


def ensure_json_mcp(config_path: str, python_bin: str, env_path: str) -> bool:
    os.makedirs(os.path.dirname(config_path), exist_ok=True)
    if os.path.isfile(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        data = json.loads(raw) if raw else {}
    else:
        data = {}

    servers = data.setdefault("mcpServers", {})
    desired = {
        "command": python_bin,
        "args": [NCM2AM_BIN, "mcp"],
        "env": {"PATH": env_path},
    }
    if servers.get(SERVER_NAME) == desired:
        return False
    servers[SERVER_NAME] = desired
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return True


def remove_json_mcp(config_path: str) -> bool:
    if not os.path.isfile(config_path):
        return False
    with open(config_path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw:
        return False
    data = json.loads(raw)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or SERVER_NAME not in servers:
        return False
    del servers[SERVER_NAME]
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return True


def ensure_codex_toml_mcp(toml_path: str, python_bin: str, env_path: str) -> bool:
    os.makedirs(os.path.dirname(toml_path), exist_ok=True)
    content = ""
    if os.path.isfile(toml_path):
        with open(toml_path, "r", encoding="utf-8") as f:
            content = f.read()
    if f"[mcp_servers.{SERVER_NAME}]" in content:
        return False
    snippet = (
        f"\n[mcp_servers.{SERVER_NAME}]\n"
        f'command = "{python_bin}"\n'
        f'args = ["{NCM2AM_BIN}", "mcp"]\n\n'
        f"[mcp_servers.{SERVER_NAME}.env]\n"
        f'PATH = "{env_path}"\n'
    )
    with open(toml_path, "w", encoding="utf-8") as f:
        f.write((content.rstrip() + "\n" if content.strip() else "") + snippet)
    return True


def remove_codex_toml_mcp(toml_path: str) -> bool:
    if not os.path.isfile(toml_path):
        return False
    with open(toml_path, "r", encoding="utf-8") as f:
        content = f.read()
    cleaned = re.sub(
        rf"\n*\[mcp_servers\.{re.escape(SERVER_NAME)}\]\n(?:[^\[]*\n)*?(?:\[mcp_servers\.{re.escape(SERVER_NAME)}\.env\]\n(?:[^\[]*\n)*?)?",
        "\n",
        content,
    )
    if cleaned == content:
        return False
    with open(toml_path, "w", encoding="utf-8") as f:
        f.write(cleaned.lstrip("\n"))
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install or uninstall ncm2am CLI, Skills, and optional Stdio MCP for Antigravity, Codex, and Cursor."
    )
    parser.add_argument("--client", choices=["all", "agy", "codex", "cursor"], default="all")
    parser.add_argument("--no-mcp", action="store_true", help="Install CLI + Skills only (skip MCP config registration).")
    parser.add_argument("--uninstall", action="store_true", help="Remove installed symlinks and MCP entries.")
    parser.add_argument("--check", action="store_true", help="Run health check (`ncm2am doctor --offline`) without installing.")
    args = parser.parse_args(argv)

    sys.path.insert(0, os.path.join(REPO_ROOT, "src"))
    from ncm2am.doctor import doctor_report  # noqa: E402

    if args.check:
        print(json.dumps(doctor_report(check_network=False), ensure_ascii=False, indent=2))
        return 0

    clients = {"agy", "codex", "cursor"} if args.client == "all" else {args.client}
    shared_skill_dst = os.path.join(HOME, ".agents", "skills", SKILL_NAME)

    if args.uninstall:
        remove_symlink_if_ours(os.path.join(HOME, ".local", "bin", "ncm2am"), REPO_ROOT)
        remove_symlink_if_ours(os.path.join(HOME, ".local", "bin", "netease-to-apple-music"), REPO_ROOT)
        for p in (
            os.path.join(HOME, ".gemini", "config", "skills", SKILL_NAME),
            os.path.join(HOME, ".codex", "skills", SKILL_NAME),
            os.path.join(HOME, ".cursor", "skills", SKILL_NAME),
            shared_skill_dst,
        ):
            remove_symlink_if_ours(p, REPO_ROOT)
        if "agy" in clients:
            agy_primary = os.path.join(HOME, ".gemini", "config", "mcp_config.json")
            agy_legacy = os.path.join(HOME, ".gemini", "antigravity", "mcp_config.json")
            remove_json_mcp(agy_primary)
            if os.path.isfile(agy_legacy) and not os.path.islink(agy_legacy):
                remove_json_mcp(agy_legacy)
        if "cursor" in clients:
            remove_json_mcp(os.path.join(HOME, ".cursor", "mcp.json"))
        if "codex" in clients:
            remove_codex_toml_mcp(os.path.join(HOME, ".codex", "config.toml"))
        print(json.dumps(doctor_report(check_network=False), ensure_ascii=False, indent=2))
        return 0

    os.chmod(NCM2AM_BIN, 0o755)
    ensure_symlink(NCM2AM_BIN, os.path.join(HOME, ".local", "bin", "ncm2am"))
    ensure_symlink(NCM2AM_BIN, os.path.join(HOME, ".local", "bin", "netease-to-apple-music"))

    skill_src = shared_skill_dst if (os.path.isdir(shared_skill_dst) and not os.path.islink(shared_skill_dst)) else BUNDLED_SKILL_DIR
    if not os.path.exists(shared_skill_dst):
        ensure_symlink(BUNDLED_SKILL_DIR, shared_skill_dst)

    if "agy" in clients:
        ensure_symlink(skill_src, os.path.join(HOME, ".gemini", "config", "skills", SKILL_NAME))
    if "codex" in clients:
        ensure_symlink(skill_src, os.path.join(HOME, ".codex", "skills", SKILL_NAME))
    if "cursor" in clients:
        ensure_symlink(skill_src, os.path.join(HOME, ".cursor", "skills", SKILL_NAME))

    if not args.no_mcp:
        python_bin = detect_python_bin()
        env_path = build_default_path()
        if "agy" in clients:
            agy_primary = os.path.join(HOME, ".gemini", "config", "mcp_config.json")
            agy_legacy = os.path.join(HOME, ".gemini", "antigravity", "mcp_config.json")
            ensure_json_mcp(agy_primary, python_bin, env_path)
            if os.path.isfile(agy_legacy) and not os.path.islink(agy_legacy):
                ensure_json_mcp(agy_legacy, python_bin, env_path)
        if "cursor" in clients:
            ensure_json_mcp(os.path.join(HOME, ".cursor", "mcp.json"), python_bin, env_path)
        if "codex" in clients:
            ensure_codex_toml_mcp(os.path.join(HOME, ".codex", "config.toml"), python_bin, env_path)

    print(json.dumps(doctor_report(check_network=False), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
