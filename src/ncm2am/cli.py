"""Unified low-token CLI entrypoint (`ncm2am`) for Antigravity, Codex, and terminal users."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .apple_snapshot import capture_apple_music_snapshot, export_snapshot_csv
from .catalog_search import run_catalog_search
from .doctor import doctor_report
from .executor import AppleMusicExecutor
from .mcp_server import serve_stdio
from .netease import extract_netease_snapshot, list_user_playlists
from .planner import build_migration_plan
from .verify_report import run_verify

DEFAULT_WORKDIR = Path.home() / ".local/share/ncm2am/run"


def _emit(payload: Any, *, as_json: bool) -> None:
    if as_json or isinstance(payload, (dict, list)):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(payload)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ncm2am",
        description="Low-token NetEase Cloud Music -> Apple Music playlist migrator CLI & MCP for macOS.",
    )
    parser.add_argument("--version", action="version", version=f"ncm2am {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser("doctor", help="Check macOS permissions, NetEase login, Apple Music, and agent integrations.")
    p_doc.add_argument("--offline", action="store_true", help="Skip NetEase network account probe.")
    p_doc.add_argument("--cookie-file", type=Path, default=None, help="Explicit NetEase Cookies.binarycookies path.")
    p_doc.add_argument("--json", action="store_true", default=True, help="Output structured JSON (default).")

    # list-playlists
    p_ls = sub.add_parser("list-playlists", help="Read-only listing of logged-in NetEase playlists.")
    p_ls.add_argument("--uid", type=str, default=None, help="Override auto-detected NetEase UID.")
    p_ls.add_argument("--cookie-file", type=Path, default=None)
    p_ls.add_argument("--all", action="store_true", help="Include subscribed/collected playlists in addition to created playlists.")
    p_ls.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")

    # snapshot
    p_snap = sub.add_parser("snapshot", help="Capture read-only Apple Music (Music.app) playlist snapshot (JSON or CSV).")
    p_snap.add_argument("--out", type=Path, default=None, help="Output file path (default: <workdir>/snapshots/baseline_apple_music.json).")
    p_snap.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_snap.add_argument("--format", choices=["json", "csv"], default="json")
    p_snap.add_argument("--json", action="store_true", help="Emit concise JSON summary to stdout.")

    # extract
    p_ext = sub.add_parser("extract", help="Read-only NetEase playlist extraction.")
    p_ext.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_ext.add_argument("--uid", type=str, default=None)
    p_ext.add_argument("--cookie-file", type=Path, default=None)
    p_ext.add_argument("--playlist-id", action="append", default=[], help="Target NetEase playlist ID (repeatable).")
    p_ext.add_argument("--playlist-name", action="append", default=[], help="Target NetEase playlist name (repeatable).")
    p_ext.add_argument("--all-created", action="store_true", help="Select all user-created playlists.")
    p_ext.add_argument("--include-liked", action="store_true", default=False, help="Include Liked Songs (我喜欢的音乐).")
    p_ext.add_argument("--no-liked", action="store_true", help="Explicitly exclude Liked Songs.")
    p_ext.add_argument("--exclude", action="append", default=[], help="Exclude playlist name (repeatable).")
    p_ext.add_argument("--json", action="store_true")

    # match
    p_match = sub.add_parser("match", help="Match extracted NetEase tracks against Apple Music catalog.")
    p_match.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_match.add_argument("--storefront", type=str, default="cn", help="2-letter Apple Music storefront code (default: cn).")
    p_match.add_argument("--workers", type=int, default=6)
    p_match.add_argument("--min-interval", type=float, default=0.15)
    p_match.add_argument("--limit", type=int, default=None)
    p_match.add_argument("--json", action="store_true")

    # plan
    p_plan = sub.add_parser("plan", help="Build deduplicated R1 + R2 migration plan.")
    p_plan.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_plan.add_argument("--liked-mode", choices=["genre-split", "single", "skip"], default="genre-split")
    p_plan.add_argument("--liked-playlist-name", type=str, default="网易云我喜欢的音乐")
    p_plan.add_argument("--liked-genre-prefix", type=str, default="我喜欢的｜")
    p_plan.add_argument("--protect-playlist", action="append", default=[], help="Extra Apple Music playlist name never to modify.")
    p_plan.add_argument("--json", action="store_true")

    # apply
    p_apply = sub.add_parser("apply", help="Execute migration_plan.json against local Apple Music.")
    p_apply.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_apply.add_argument("--backend", choices=["auto", "native", "cua"], default="auto")
    p_apply.add_argument("--storefront", type=str, default=None)
    p_apply.add_argument("--smoke-test", action="store_true", help="Run 1-track end-to-end smoke verification.")
    p_apply.add_argument("--batch-size", type=int, default=0, help="Max unique tracks to process (0 = all).")
    p_apply.add_argument("--resume", action="store_true", default=True)
    p_apply.add_argument("--verify-every", type=int, default=25)
    p_apply.add_argument("--protect-playlist", action="append", default=[])
    p_apply.add_argument("--quiet", action="store_true")
    p_apply.add_argument("--json", action="store_true")

    # repair
    p_rep = sub.add_parser("repair", help="Repair any planned entries missing from live Music.app playlists.")
    p_rep.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_rep.add_argument("--backend", choices=["auto", "native", "cua"], default="auto")
    p_rep.add_argument("--storefront", type=str, default=None)
    p_rep.add_argument("--protect-playlist", action="append", default=[])
    p_rep.add_argument("--quiet", action="store_true")
    p_rep.add_argument("--json", action="store_true")

    # verify
    p_ver = sub.add_parser("verify", help="Capture post snapshots, verify safety invariants, and write reports.")
    p_ver.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_ver.add_argument("--verify-only", action="store_true")
    p_ver.add_argument("--skip-capture", action="store_true")
    p_ver.add_argument("--cookie-file", type=Path, default=None)
    p_ver.add_argument("--json", action="store_true")

    # migrate (end-to-end orchestrator)
    p_mig = sub.add_parser("migrate", help="End-to-end orchestrator: extract -> snapshot -> match -> plan -> [apply -> repair -> verify].")
    p_mig.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    p_mig.add_argument("--uid", type=str, default=None)
    p_mig.add_argument("--cookie-file", type=Path, default=None)
    p_mig.add_argument("--playlist-id", action="append", default=[])
    p_mig.add_argument("--playlist-name", action="append", default=[])
    p_mig.add_argument("--all-created", action="store_true")
    p_mig.add_argument("--include-liked", action="store_true", default=False)
    p_mig.add_argument("--no-liked", action="store_true")
    p_mig.add_argument("--exclude", action="append", default=[])
    p_mig.add_argument("--storefront", type=str, default="cn")
    p_mig.add_argument("--liked-mode", choices=["genre-split", "single", "skip"], default="genre-split")
    p_mig.add_argument("--liked-playlist-name", type=str, default="网易云我喜欢的音乐")
    p_mig.add_argument("--liked-genre-prefix", type=str, default="我喜欢的｜")
    p_mig.add_argument("--protect-playlist", action="append", default=[])
    p_mig.add_argument("--backend", choices=["auto", "native", "cua"], default="auto")
    p_mig.add_argument("--workers", type=int, default=6)
    p_mig.add_argument("--limit", type=int, default=None)
    p_mig.add_argument("--verify-every", type=int, default=25)
    p_mig.add_argument("--dry-run", action="store_true", help="Stop after planning; do not modify Apple Music.")
    p_mig.add_argument("--quiet", action="store_true")
    p_mig.add_argument("--json", action="store_true")

    # mcp
    sub.add_parser("mcp", help="Run zero-dependency Stdio MCP server for Antigravity & Codex.")

    return parser


def _resolve_include_liked(args: argparse.Namespace) -> bool:
    if getattr(args, "no_liked", False):
        return False
    if getattr(args, "include_liked", False):
        return True
    # Default: include liked when no explicit playlist filters are specified
    return not (getattr(args, "playlist_id", None) or getattr(args, "playlist_name", None))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "mcp":
        return serve_stdio()

    if args.command == "doctor":
        rep = doctor_report(check_network=not args.offline, cookies_path=args.cookie_file)
        _emit(rep, as_json=True)
        return 0 if rep.get("ready_for_migration") else 1

    if args.command == "list-playlists":
        res = list_user_playlists(uid=args.uid, cookies_path=args.cookie_file, created_only=not args.all)
        if args.json:
            _emit(res, as_json=True)
        else:
            print(f"NetEase UID: {res['user_id']} ({res['playlist_count']} playlists)")
            for p in res["playlists"]:
                tags = []
                if p["is_liked"]:
                    tags.append("LIKED")
                if p["is_private"]:
                    tags.append("PRIVATE")
                if not p["is_created"]:
                    tags.append("SUBSCRIBED")
                tag_str = f" [{','.join(tags)}]" if tags else ""
                print(f"  {p['playlist_id']:>12} | {p['track_count']:>4} tracks | {p['name']}{tag_str}")
        return 0

    if args.command == "snapshot":
        wd = args.workdir.expanduser().resolve()
        out = args.out or (wd / ("snapshots/baseline_apple_music.csv" if args.format == "csv" else "snapshots/baseline_apple_music.json"))
        snap = capture_apple_music_snapshot(out_path=out if args.format == "json" else None)
        if args.format == "csv":
            export_snapshot_csv(snap, out)
        summary = {
            "out": str(out),
            "format": args.format,
            "playlist_count": len(snap["playlists"]),
            "favorite_songs_count": snap["favorite_songs_count"],
        }
        _emit(summary, as_json=True)
        return 0

    if args.command == "extract":
        wd = args.workdir.expanduser().resolve()
        snap = extract_netease_snapshot(
            wd / "data/netease_snapshot.json",
            uid=args.uid,
            cookies_path=args.cookie_file,
            playlist_ids=args.playlist_id,
            playlist_names=args.playlist_name,
            all_created=args.all_created,
            include_liked=_resolve_include_liked(args),
            exclude_names=args.exclude,
        )
        summary = {
            "out": str(wd / "data/netease_snapshot.json"),
            "playlists": len(snap["playlists"]),
            "total_entries": sum(p["extracted_track_count"] for p in snap["playlists"]),
            "unique_tracks": len({t["netease_id"] for p in snap["playlists"] for t in p["tracks"]}),
        }
        _emit(summary, as_json=True)
        return 0

    if args.command == "match":
        wd = args.workdir.expanduser().resolve()
        out = run_catalog_search(
            wd / "data/netease_snapshot.json",
            wd / "data/search_cache.jsonl",
            wd / "data/catalog_matches.json",
            storefront=args.storefront,
            workers=args.workers,
            min_interval_s=args.min_interval,
            limit=args.limit,
        )
        _emit({"storefront": out["storefront"], "total_unique_tracks": out["total_unique_tracks"], "summary": out["summary"]}, as_json=True)
        return 0

    if args.command == "plan":
        wd = args.workdir.expanduser().resolve()
        plan = build_migration_plan(
            wd / "data/netease_snapshot.json",
            wd / "snapshots/baseline_apple_music.json",
            wd / "data/catalog_matches.json",
            wd / "data/migration_plan.json",
            liked_mode=args.liked_mode,
            liked_playlist_name=args.liked_playlist_name,
            liked_genre_prefix=args.liked_genre_prefix,
            protected_playlists=args.protect_playlist,
        )
        _emit(plan["summary"], as_json=True)
        return 0

    if args.command == "apply":
        wd = args.workdir.expanduser().resolve()
        ex = AppleMusicExecutor(
            wd,
            backend=args.backend,
            storefront=args.storefront,
            verify_every=args.verify_every,
            verbose=not (args.quiet or args.json),
            protected_playlists=args.protect_playlist,
        )
        res = ex.run_smoke_test() if args.smoke_test else ex.run_batch(batch_size=args.batch_size, resume=args.resume)
        _emit(res, as_json=True)
        return 0

    if args.command == "repair":
        wd = args.workdir.expanduser().resolve()
        ex = AppleMusicExecutor(
            wd,
            backend=args.backend,
            storefront=args.storefront,
            verbose=not (args.quiet or args.json),
            protected_playlists=args.protect_playlist,
        )
        res = ex.run_repair()
        _emit(res, as_json=True)
        return 0

    if args.command == "verify":
        wd = args.workdir.expanduser().resolve()
        res = run_verify(
            wd,
            verify_only=args.verify_only,
            skip_capture=args.skip_capture,
            cookies_path=args.cookie_file,
        )
        _emit(res, as_json=True)
        return 0 if res["passed"] else 1

    if args.command == "migrate":
        wd = args.workdir.expanduser().resolve()
        ns = extract_netease_snapshot(
            wd / "data/netease_snapshot.json",
            uid=args.uid,
            cookies_path=args.cookie_file,
            playlist_ids=args.playlist_id,
            playlist_names=args.playlist_name,
            all_created=args.all_created,
            include_liked=_resolve_include_liked(args),
            exclude_names=args.exclude,
        )
        baseline = capture_apple_music_snapshot(out_path=wd / "snapshots/baseline_apple_music.json")
        catalog = run_catalog_search(
            wd / "data/netease_snapshot.json",
            wd / "data/search_cache.jsonl",
            wd / "data/catalog_matches.json",
            storefront=args.storefront,
            workers=args.workers,
            limit=args.limit,
        )
        plan = build_migration_plan(
            wd / "data/netease_snapshot.json",
            wd / "snapshots/baseline_apple_music.json",
            wd / "data/catalog_matches.json",
            wd / "data/migration_plan.json",
            liked_mode=args.liked_mode,
            liked_playlist_name=args.liked_playlist_name,
            liked_genre_prefix=args.liked_genre_prefix,
            protected_playlists=args.protect_playlist,
        )
        result: dict[str, Any] = {
            "workdir": str(wd),
            "dry_run": bool(args.dry_run),
            "extracted_playlists": len(ns["playlists"]),
            "baseline_apple_playlists": len(baseline["playlists"]),
            "catalog_summary": catalog["summary"],
            "plan_summary": plan["summary"],
        }
        if args.dry_run:
            _emit(result, as_json=True)
            return 0

        ex = AppleMusicExecutor(
            wd,
            backend=args.backend,
            storefront=args.storefront,
            verify_every=args.verify_every,
            verbose=not (args.quiet or args.json),
            protected_playlists=args.protect_playlist,
        )
        result["apply"] = ex.run_batch(resume=True)
        result["repair"] = ex.run_repair()
        result["verify"] = run_verify(wd, cookies_path=args.cookie_file)
        _emit(result, as_json=True)
        return 0 if result["verify"]["passed"] else 1

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
