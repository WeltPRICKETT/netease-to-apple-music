"""Zero-dependency Stdio MCP Server for Antigravity (AGY) and Codex."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .apple_snapshot import capture_apple_music_snapshot
from .catalog_search import run_catalog_search
from .doctor import doctor_report
from .executor import AppleMusicExecutor
from .netease import extract_netease_snapshot, list_user_playlists
from .planner import build_migration_plan
from .verify_report import run_verify

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "ncm2am_doctor",
        "description": "Check macOS permissions (Music.app Automation, Accessibility), NetEase desktop login status, and optional cua-driver availability.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "check_network": {"type": "boolean", "default": True, "description": "Verify NetEase account UID via read-only API."},
            },
        },
    },
    {
        "name": "ncm2am_list_playlists",
        "description": "Read-only listing of the logged-in NetEase Cloud Music user's playlists (with IDs, track counts, private flags, and liked flag).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "created_only": {"type": "boolean", "default": True, "description": "Return only playlists created by the logged-in user."},
                "uid": {"type": "string", "description": "Optional NetEase UID override (auto-detected by default)."},
            },
        },
    },
    {
        "name": "ncm2am_snapshot_apple_music",
        "description": "Capture a read-only snapshot of local Apple Music (Music.app) playlists and favorite counts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workdir": {"type": "string", "description": "Working directory to store snapshots/baseline_apple_music.json."},
            },
            "required": ["workdir"],
        },
    },
    {
        "name": "ncm2am_prepare_plan",
        "description": "Run read-only NetEase extraction, Apple Music baseline snapshot, Apple Music catalog matching, and deduplicated migration planning (zero Apple Music mutations).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workdir": {"type": "string", "description": "Working directory for migration artifacts."},
                "playlist_ids": {"type": "array", "items": {"type": "string"}, "description": "Specific NetEase playlist IDs to migrate."},
                "playlist_names": {"type": "array", "items": {"type": "string"}, "description": "Specific NetEase playlist names to migrate."},
                "all_created": {"type": "boolean", "default": False, "description": "Include all user-created playlists."},
                "include_liked": {"type": "boolean", "default": True, "description": "Include NetEase Liked Songs."},
                "exclude_names": {"type": "array", "items": {"type": "string"}, "description": "Playlist names to exclude."},
                "storefront": {"type": "string", "default": "cn", "description": "Apple Music 2-letter storefront code (cn, us, jp, hk, tw, gb, ...)."},
                "liked_mode": {"type": "string", "enum": ["genre-split", "single", "skip"], "default": "genre-split"},
                "liked_playlist_name": {"type": "string", "default": "网易云我喜欢的音乐"},
                "limit": {"type": "integer", "description": "Optional track cap for quick dry-run testing."},
            },
            "required": ["workdir"],
        },
    },
    {
        "name": "ncm2am_apply_migration",
        "description": "Execute a prepared migration_plan.json against Apple Music (hybrid osascript duplicate + native AX or cua-driver UI automation) with checkpoint/resume.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workdir": {"type": "string", "description": "Working directory containing data/migration_plan.json."},
                "backend": {"type": "string", "enum": ["auto", "native", "cua"], "default": "auto"},
                "resume": {"type": "boolean", "default": True},
                "repair": {"type": "boolean", "default": False, "description": "Run targeted repair pass for missing tracks instead of batch run."},
                "smoke_test": {"type": "boolean", "default": False, "description": "Run 1-track end-to-end smoke test first."},
                "batch_size": {"type": "integer", "default": 0, "description": "Max unique tracks to process (0 = all)."},
                "verify_every": {"type": "integer", "default": 25},
            },
            "required": ["workdir"],
        },
    },
    {
        "name": "ncm2am_verify_migration",
        "description": "Capture post-migration Apple Music & read-only NetEase snapshots, run all safety/accounting invariants, and build Markdown/JSON/CSV reports.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workdir": {"type": "string", "description": "Working directory of the migration."},
                "verify_only": {"type": "boolean", "default": False},
                "skip_capture": {"type": "boolean", "default": False},
            },
            "required": ["workdir"],
        },
    },
]


def dispatch_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    args = arguments or {}
    if name == "ncm2am_doctor":
        return doctor_report(check_network=bool(args.get("check_network", True)))

    if name == "ncm2am_list_playlists":
        return list_user_playlists(
            uid=args.get("uid"),
            created_only=bool(args.get("created_only", True)),
        )

    if name == "ncm2am_snapshot_apple_music":
        wd = Path(args["workdir"]).expanduser().resolve()
        snap = capture_apple_music_snapshot(out_path=wd / "snapshots/baseline_apple_music.json")
        return {
            "snapshot_path": str(wd / "snapshots/baseline_apple_music.json"),
            "playlist_count": len(snap["playlists"]),
            "favorite_songs_count": snap["favorite_songs_count"],
            "playlists": [{"name": p["name"], "track_count": p["track_count"]} for p in snap["playlists"]],
        }

    if name == "ncm2am_prepare_plan":
        wd = Path(args["workdir"]).expanduser().resolve()
        sf = str(args.get("storefront") or "cn")
        ns = extract_netease_snapshot(
            wd / "data/netease_snapshot.json",
            playlist_ids=args.get("playlist_ids"),
            playlist_names=args.get("playlist_names"),
            all_created=bool(args.get("all_created", False)),
            include_liked=bool(args.get("include_liked", True)),
            exclude_names=args.get("exclude_names"),
        )
        baseline = capture_apple_music_snapshot(out_path=wd / "snapshots/baseline_apple_music.json")
        catalog = run_catalog_search(
            wd / "data/netease_snapshot.json",
            wd / "data/search_cache.jsonl",
            wd / "data/catalog_matches.json",
            storefront=sf,
            limit=args.get("limit"),
        )
        plan = build_migration_plan(
            wd / "data/netease_snapshot.json",
            wd / "snapshots/baseline_apple_music.json",
            wd / "data/catalog_matches.json",
            wd / "data/migration_plan.json",
            liked_mode=str(args.get("liked_mode") or "genre-split"),
            liked_playlist_name=str(args.get("liked_playlist_name") or "网易云我喜欢的音乐"),
        )
        return {
            "workdir": str(wd),
            "extracted_playlists": len(ns["playlists"]),
            "baseline_apple_playlists": len(baseline["playlists"]),
            "catalog_summary": catalog["summary"],
            "plan_summary": plan["summary"],
        }

    if name == "ncm2am_apply_migration":
        wd = Path(args["workdir"]).expanduser().resolve()
        ex = AppleMusicExecutor(
            wd,
            backend=str(args.get("backend") or "auto"),
            verify_every=int(args.get("verify_every") or 25),
            verbose=False,
        )
        if args.get("smoke_test"):
            return ex.run_smoke_test()
        if args.get("repair"):
            return ex.run_repair()
        return ex.run_batch(batch_size=int(args.get("batch_size") or 0), resume=bool(args.get("resume", True)))

    if name == "ncm2am_verify_migration":
        wd = Path(args["workdir"]).expanduser().resolve()
        return run_verify(
            wd,
            verify_only=bool(args.get("verify_only", False)),
            skip_capture=bool(args.get("skip_capture", False)),
        )

    raise ValueError(f"Unknown MCP tool: {name}")


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = msg.get("method")

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ncm2am", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments") or {}
        try:
            payload = dispatch_tool(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                    "isError": True,
                },
            }
    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    """Run newline-delimited JSON-RPC Stdio MCP loop."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_jsonrpc_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
