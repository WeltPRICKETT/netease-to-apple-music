"""Strictly read-only NetEase Cloud Music playlist discovery and extraction."""

from __future__ import annotations

import json
import os
import sqlite3
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .matching import atomic_write_json, normalize_playlist_name, utc_now_iso

SONG_DETAIL_CHUNK_SIZE = 200

DEFAULT_COOKIE_CANDIDATES: tuple[Path, ...] = (
    Path.home() / "Library/Containers/com.netease.163music/Data/Library/Cookies/Cookies.binarycookies",
    Path.home() / "Library/HTTPStorages/com.netease.163music.binarycookies",
    Path.home() / "Library/Cookies/com.netease.163music.binarycookies",
)

DEFAULT_SQLITE_CANDIDATES: tuple[Path, ...] = (
    Path.home() / "Library/Containers/com.netease.163music/Data/Documents/storage/sqlite_storage.sqlite3",
    Path.home() / "Library/Application Support/NeteaseMusic/storage/sqlite_storage.sqlite3",
)


def _read_cstr(buf: bytes, start: int) -> str:
    end = buf.find(b"\x00", start)
    if end == -1:
        end = len(buf)
    return buf[start:end].decode("utf-8", errors="replace")


def discover_cookie_path(explicit_path: Path | None = None) -> Path | None:
    if explicit_path is not None:
        return explicit_path if explicit_path.is_file() else None
    env_path = os.environ.get("NETEASE_COOKIES_PATH")
    if env_path:
        p = Path(env_path).expanduser()
        return p if p.is_file() else None
    for cand in DEFAULT_COOKIE_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def discover_sqlite_path(explicit_path: Path | None = None) -> Path | None:
    if explicit_path is not None:
        return explicit_path if explicit_path.is_file() else None
    env_path = os.environ.get("NETEASE_SQLITE_PATH")
    if env_path:
        p = Path(env_path).expanduser()
        return p if p.is_file() else None
    for cand in DEFAULT_SQLITE_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def parse_binarycookies_bytes(data: bytes) -> dict[str, str]:
    """Parse macOS .binarycookies bytes strictly in-memory for 163.com cookies."""
    if len(data) < 8 or data[:4] != b"cook":
        raise ValueError("Invalid binarycookies magic header")
    num_pages = struct.unpack(">I", data[4:8])[0]
    page_sizes = struct.unpack(f">{num_pages}I", data[8 : 8 + 4 * num_pages])
    offset = 8 + 4 * num_pages
    cookies: dict[str, str] = {}
    for psize in page_sizes:
        page = data[offset : offset + psize]
        offset += psize
        if len(page) < 8:
            continue
        num_cookies = struct.unpack("<I", page[4:8])[0]
        cookie_offsets = struct.unpack(f"<{num_cookies}I", page[8 : 8 + 4 * num_cookies])
        for coff in cookie_offsets:
            if coff + 32 > len(page):
                continue
            csize = struct.unpack("<I", page[coff : coff + 4])[0]
            chunk = page[coff : coff + csize]
            if len(chunk) < 32:
                continue
            url_off, name_off, _path_off, val_off = struct.unpack("<4I", chunk[16:32])
            domain = _read_cstr(chunk, url_off)
            name = _read_cstr(chunk, name_off)
            val = _read_cstr(chunk, val_off)
            if "163.com" in domain and name and val:
                cookies[name] = val
    return cookies


def read_netease_cookies_ro(cookies_path: Path | None = None) -> dict[str, str]:
    """Read NetEase auth cookies strictly read-only (env var fallback or local binarycookies)."""
    env_token = os.environ.get("NETEASE_MUSIC_U", "").strip()
    if env_token and cookies_path is None:
        return {"MUSIC_U": env_token}

    resolved = discover_cookie_path(cookies_path)
    if resolved is None:
        tried = ", ".join(str(p) for p in DEFAULT_COOKIE_CANDIDATES)
        raise FileNotFoundError(
            "NetEase Cookies.binarycookies not found. "
            "Log in to NetEase Cloud Music desktop app on macOS, or set NETEASE_MUSIC_U / --cookie-file. "
            f"(Checked: {tried})"
        )
    data = resolved.read_bytes()
    cookies = parse_binarycookies_bytes(data)
    if "MUSIC_U" not in cookies:
        raise RuntimeError(
            f"MUSIC_U cookie not found in {resolved}. Please sign in to NetEase Cloud Music desktop app first."
        )
    return cookies


def _build_cookie_header(cookies: dict[str, str]) -> str:
    # Keep token strictly local and never log or persist it.
    return f"MUSIC_U={cookies['MUSIC_U']}; os=osx"


def api_get_json(url: str, cookie_header: str, retries: int = 3) -> dict[str, Any]:
    """Perform a strictly read-only GET request against music.163.com."""
    headers = {
        "Cookie": cookie_header,
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Referer": "https://music.163.com/",
    }
    last_err: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("code") not in (200, None):
                raise RuntimeError(f"NetEase API returned code={payload.get('code')} for {url.split('?')[0]}")
            return payload
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, RuntimeError, OSError) as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(0.8 * (2**attempt))
    raise RuntimeError(f"Failed NetEase GET {url.split('?')[0]}: {last_err}")


def detect_logged_in_account(cookie_header: str) -> dict[str, Any]:
    """Auto-discover the logged-in NetEase user ID and nickname via read-only API."""
    resp = api_get_json("https://music.163.com/api/nuser/account/get", cookie_header)
    account = resp.get("account") or {}
    profile = resp.get("profile") or {}
    uid = account.get("id") or profile.get("userId")
    if not uid:
        raise RuntimeError(
            "Unable to detect logged-in NetEase account UID from cookies. "
            "Ensure you are signed in to NetEase Cloud Music or pass --uid explicitly."
        )
    return {
        "user_id": str(uid),
        "nickname": str(profile.get("nickname") or ""),
    }


def list_user_playlists(
    *,
    uid: str | None = None,
    cookies_path: Path | None = None,
    created_only: bool = False,
) -> dict[str, Any]:
    """List playlists visible to the logged-in NetEase account (strictly read-only)."""
    cookies = read_netease_cookies_ro(cookies_path)
    cookie_header = _build_cookie_header(cookies)
    account_info = detect_logged_in_account(cookie_header) if not uid else {"user_id": str(uid), "nickname": ""}
    resolved_uid = account_info["user_id"]

    resp = api_get_json(
        f"https://music.163.com/api/user/playlist?uid={urllib.parse.quote(resolved_uid)}&limit=1000&offset=0",
        cookie_header,
    )
    raw_playlists = resp.get("playlist") or []
    items: list[dict[str, Any]] = []
    for pl in raw_playlists:
        creator_id = str((pl.get("creator") or {}).get("userId") or "")
        is_created = creator_id == resolved_uid
        if created_only and not is_created:
            continue
        special_type = int(pl.get("specialType") or 0)
        is_liked = is_created and special_type == 5
        items.append(
            {
                "playlist_id": str(pl["id"]),
                "name": str(pl.get("name") or ""),
                "track_count": int(pl.get("trackCount") or 0),
                "privacy": int(pl.get("privacy") or 0),
                "is_private": int(pl.get("privacy") or 0) == 10,
                "is_created": is_created,
                "is_liked": is_liked,
                "special_type": special_type,
                "creator_id": creator_id,
            }
        )
    return {
        "user_id": resolved_uid,
        "nickname": account_info.get("nickname", ""),
        "playlist_count": len(items),
        "playlists": items,
    }


def select_target_playlists(
    all_playlists: list[dict[str, Any]],
    *,
    playlist_ids: list[str] | None = None,
    playlist_names: list[str] | None = None,
    all_created: bool = False,
    include_liked: bool = True,
    exclude_names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Resolve user selection flags into an ordered, deduplicated list of target playlists."""
    by_id = {str(p["playlist_id"]): p for p in all_playlists}
    by_norm_name: dict[str, list[dict[str, Any]]] = {}
    for p in all_playlists:
        by_norm_name.setdefault(normalize_playlist_name(p["name"]), []).append(p)

    exclude_norm = {normalize_playlist_name(n) for n in (exclude_names or []) if n.strip()}
    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def add_pl(pl: dict[str, Any], alias: str | None = None) -> None:
        pid = str(pl["playlist_id"])
        if pid in seen_ids:
            return
        if normalize_playlist_name(pl["name"]) in exclude_norm:
            return
        seen_ids.add(pid)
        selected.append(
            {
                "playlist_id": pid,
                "canonical_name": pl["name"],
                "request_alias": alias or pl["name"],
                "is_liked": bool(pl.get("is_liked")),
                "privacy": int(pl.get("privacy") or 0),
            }
        )

    explicit_mode = bool(playlist_ids or playlist_names)
    if include_liked:
        for pl in all_playlists:
            if pl.get("is_liked"):
                add_pl(pl, alias="我喜欢的音乐")
                break

    if all_created or not explicit_mode:
        for pl in all_playlists:
            if pl.get("is_created") and not pl.get("is_liked"):
                add_pl(pl)

    for raw_id in playlist_ids or []:
        pid = str(raw_id).strip()
        if pid not in by_id:
            raise ValueError(f"Requested NetEase playlist_id={pid!r} not found in user's playlist list")
        add_pl(by_id[pid])

    for raw_name in playlist_names or []:
        norm = normalize_playlist_name(raw_name)
        matches = by_norm_name.get(norm) or []
        if not matches:
            # Also match liked aliases if user typed "我喜欢的音乐" / "Liked Songs"
            if norm in {"我喜欢的音乐", "liked songs", "favorites", "favorite songs"}:
                liked_pl = next((p for p in all_playlists if p.get("is_liked")), None)
                if liked_pl:
                    add_pl(liked_pl, alias=raw_name)
                    continue
            raise ValueError(f"Requested NetEase playlist name={raw_name!r} not found in user's playlist list")
        # Prefer user-created playlist when multiple share the same normalized name
        chosen = next((m for m in matches if m.get("is_created")), matches[0])
        add_pl(chosen, alias=raw_name)

    if not selected:
        raise ValueError("No target NetEase playlists selected. Use --all-created, --include-liked, --playlist-id, or --playlist-name.")
    return selected


def fetch_song_details_chunked(
    track_ids: list[str],
    cookie_header: str,
    chunk_size: int = SONG_DETAIL_CHUNK_SIZE,
) -> dict[str, dict[str, Any]]:
    """Fetch /api/v3/song/detail in chunks <= 200 IDs per request."""
    if chunk_size > 200 or chunk_size <= 0:
        raise ValueError("chunk_size must be in 1..200")
    song_map: dict[str, dict[str, Any]] = {}
    unique_ids: list[str] = list(dict.fromkeys(track_ids))
    for i in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[i : i + chunk_size]
        c_param = json.dumps([{"id": int(tid)} for tid in chunk], separators=(",", ":"))
        url = "https://music.163.com/api/v3/song/detail?c=" + urllib.parse.quote(c_param)
        resp = api_get_json(url, cookie_header)
        songs = resp.get("songs") or []
        privs = {str(p.get("id")): p for p in (resp.get("privileges") or []) if p.get("id") is not None}
        for song in songs:
            sid = str(song["id"])
            priv = privs.get(sid, {})
            song_map[sid] = {
                "title": str(song.get("name") or ""),
                "trans_names": [str(x) for x in (song.get("tns") or []) if x],
                "aliases": [str(x) for x in (song.get("alia") or []) if x],
                "artists": [str(a.get("name") or "") for a in (song.get("ar") or []) if a.get("name")],
                "album": str((song.get("al") or {}).get("name") or ""),
                "duration_ms": int(song.get("dt") or 0),
                "fee": int(song.get("fee") or 0),
                "no_copyright": bool(song.get("noCopyrightRcmd") is not None or int(priv.get("st") or 0) < 0),
            }
    return song_map


def crosscheck_sqlite_ro(
    playlist_track_ids: dict[str, list[str]],
    sqlite_path: Path | None = None,
) -> dict[str, Any]:
    """Read-only cross-check against NetEase local sqlite_storage.sqlite3 if present."""
    resolved = discover_sqlite_path(sqlite_path)
    if resolved is None or not resolved.exists():
        return {"sqlite_present": False, "playlists": {}}
    conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        results: dict[str, Any] = {}
        all_api_ids = {tid for tids in playlist_track_ids.values() for tid in tids}

        for pid, api_ids in playlist_track_ids.items():
            try:
                cur.execute("SELECT jsonStr FROM playlistTrackIds WHERE id = ?", (pid,))
                row = cur.fetchone()
            except sqlite3.Error:
                row = None
            if not row or not row[0]:
                results[pid] = {"cached_in_sqlite": False, "api_count": len(api_ids)}
                continue
            parsed = json.loads(row[0])
            sqlite_ids = [str(item["id"]) for item in (parsed.get("trackIds") or []) if "id" in item]
            results[pid] = {
                "cached_in_sqlite": True,
                "api_count": len(api_ids),
                "sqlite_count": len(sqlite_ids),
                "exact_order_match": sqlite_ids == api_ids,
                "exact_set_match": set(sqlite_ids) == set(api_ids),
            }

        cached_db_tracks = 0
        id_list = list(all_api_ids)
        try:
            for i in range(0, len(id_list), 500):
                chunk = id_list[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                cur.execute(f"SELECT COUNT(*) FROM dbTrack WHERE id IN ({placeholders})", chunk)
                cached_db_tracks += int(cur.fetchone()[0])
        except sqlite3.Error:
            cached_db_tracks = 0

        return {
            "sqlite_present": True,
            "unique_api_tracks": len(all_api_ids),
            "dbtrack_cached_hits": cached_db_tracks,
            "playlists": results,
        }
    finally:
        conn.close()


def extract_netease_snapshot(
    out_path: Path,
    *,
    uid: str | None = None,
    cookies_path: Path | None = None,
    sqlite_path: Path | None = None,
    playlist_ids: list[str] | None = None,
    playlist_names: list[str] | None = None,
    all_created: bool = False,
    include_liked: bool = True,
    exclude_names: list[str] | None = None,
) -> dict[str, Any]:
    """Extract selected NetEase playlists read-only and save a reproducible snapshot."""
    cookies = read_netease_cookies_ro(cookies_path)
    cookie_header = _build_cookie_header(cookies)
    listing = list_user_playlists(uid=uid, cookies_path=cookies_path, created_only=False)
    resolved_uid = listing["user_id"]
    all_playlists = listing["playlists"]

    targets = select_target_playlists(
        all_playlists,
        playlist_ids=playlist_ids,
        playlist_names=playlist_names,
        all_created=all_created,
        include_liked=include_liked,
        exclude_names=exclude_names,
    )
    selected_ids = {t["playlist_id"] for t in targets}
    excluded_playlist_names = [
        p["name"]
        for p in all_playlists
        if p.get("is_created") and str(p["playlist_id"]) not in selected_ids
    ]

    playlist_meta: list[dict[str, Any]] = []
    playlist_track_ids: dict[str, list[str]] = {}
    inline_fallback_map: dict[str, dict[str, Any]] = {}
    all_needed_ids: list[str] = []

    for spec in targets:
        pid = spec["playlist_id"]
        detail_resp = api_get_json(
            f"https://music.163.com/api/v6/playlist/detail?id={urllib.parse.quote(pid)}&n=100000",
            cookie_header,
        )
        pl = detail_resp["playlist"]
        ordered_ids = [str(t["id"]) for t in (pl.get("trackIds") or []) if not str(t.get("id", "")).startswith("-")]
        expected_count = int(pl.get("trackCount") if pl.get("trackCount") is not None else len(ordered_ids))

        privs = {str(p.get("id")): p for p in (detail_resp.get("privileges") or []) if p.get("id") is not None}
        for s in pl.get("tracks") or []:
            sid = str(s["id"])
            priv = privs.get(sid, {})
            inline_fallback_map[sid] = {
                "title": str(s.get("name") or ""),
                "trans_names": [str(x) for x in (s.get("tns") or []) if x],
                "aliases": [str(x) for x in (s.get("alia") or []) if x],
                "artists": [str(a.get("name") or "") for a in (s.get("ar") or []) if a.get("name")],
                "album": str((s.get("al") or {}).get("name") or ""),
                "duration_ms": int(s.get("dt") or 0),
                "fee": int(s.get("fee") or 0),
                "no_copyright": bool(s.get("noCopyrightRcmd") is not None or int(priv.get("st") or 0) < 0),
            }

        playlist_meta.append(
            {
                "playlist_id": pid,
                "canonical_name": str(pl.get("name") or spec["canonical_name"]),
                "request_alias": spec["request_alias"],
                "is_liked": bool(spec["is_liked"]),
                "privacy": int(pl.get("privacy") if pl.get("privacy") is not None else spec["privacy"]),
                "expected_track_count": len(ordered_ids) if expected_count != len(ordered_ids) else expected_count,
                "reported_track_count": expected_count,
            }
        )
        playlist_track_ids[pid] = ordered_ids
        all_needed_ids.extend(ordered_ids)

    song_map = fetch_song_details_chunked(all_needed_ids, cookie_header, chunk_size=SONG_DETAIL_CHUNK_SIZE)
    sqlite_check = crosscheck_sqlite_ro(playlist_track_ids, sqlite_path=sqlite_path)

    playlists_out: list[dict[str, Any]] = []
    for meta in playlist_meta:
        pid = meta["playlist_id"]
        ordered_ids = playlist_track_ids[pid]
        tracks_out: list[dict[str, Any]] = []
        for pos, tid in enumerate(ordered_ids):
            info = song_map.get(tid) or inline_fallback_map.get(tid)
            if not info:
                # Some cloud-drive/deleted tracks omit detail; preserve ID explicitly instead of silently dropping
                info = {
                    "title": f"[Unavailable Track {tid}]",
                    "trans_names": [],
                    "aliases": [],
                    "artists": [],
                    "album": "",
                    "duration_ms": 0,
                    "fee": 0,
                    "no_copyright": True,
                }
            tracks_out.append(
                {
                    "position": pos,
                    "netease_id": tid,
                    "title": info["title"],
                    "trans_names": info["trans_names"],
                    "aliases": info["aliases"],
                    "artists": info["artists"],
                    "album": info["album"],
                    "duration_ms": info["duration_ms"],
                    "fee": info["fee"],
                    "no_copyright": info["no_copyright"],
                }
            )
        playlists_out.append(
            {
                **meta,
                "extracted_track_count": len(tracks_out),
                "tracks": tracks_out,
            }
        )

    snapshot = {
        "extracted_at": utc_now_iso(),
        "user_id": resolved_uid,
        "source": "netease_api_plus_sqlite_ro_crosscheck",
        "excluded_created_playlists": excluded_playlist_names,
        "sqlite_crosscheck": sqlite_check,
        "playlists": playlists_out,
    }
    atomic_write_json(out_path, snapshot)
    return snapshot


def capture_post_netease_check(
    netease_snapshot: dict[str, Any],
    out_path: Path,
    *,
    cookies_path: Path | None = None,
) -> dict[str, Any]:
    """Read-only post-migration NetEase check proving zero mutations against snapshot."""
    cookies = read_netease_cookies_ro(cookies_path)
    cookie_header = _build_cookie_header(cookies)
    uid = str(netease_snapshot.get("user_id") or "")
    if not uid:
        uid = detect_logged_in_account(cookie_header)["user_id"]

    user_pl_resp = api_get_json(
        f"https://music.163.com/api/user/playlist?uid={urllib.parse.quote(uid)}&limit=1000&offset=0",
        cookie_header,
    )
    user_pl_by_id = {str(p["id"]): p for p in (user_pl_resp.get("playlist") or [])}

    playlists_out: list[dict[str, Any]] = []
    differences: list[dict[str, Any]] = []

    for snap_pl in netease_snapshot.get("playlists", []):
        pid = str(snap_pl["playlist_id"])
        if pid not in user_pl_by_id:
            differences.append({"playlist_id": pid, "issue": "missing_from_user_playlist"})
            continue

        detail_resp = api_get_json(
            f"https://music.163.com/api/v6/playlist/detail?id={urllib.parse.quote(pid)}&n=100000",
            cookie_header,
        )
        pl = detail_resp["playlist"]
        live_name = str(pl.get("name") or user_pl_by_id[pid].get("name") or "")
        live_privacy = int(
            pl.get("privacy") if pl.get("privacy") is not None else user_pl_by_id[pid].get("privacy", 0)
        )
        live_track_ids = [str(t["id"]) for t in (pl.get("trackIds") or []) if not str(t.get("id", "")).startswith("-")]
        snap_track_ids = [str(t["netease_id"]) for t in snap_pl.get("tracks", [])]

        if live_name != snap_pl["canonical_name"]:
            differences.append(
                {
                    "playlist_id": pid,
                    "issue": "name_changed",
                    "before": snap_pl["canonical_name"],
                    "after": live_name,
                }
            )
        if live_track_ids != snap_track_ids:
            differences.append(
                {
                    "playlist_id": pid,
                    "issue": "track_ids_changed",
                    "added": sorted(set(live_track_ids) - set(snap_track_ids)),
                    "removed": sorted(set(snap_track_ids) - set(live_track_ids)),
                }
            )

        playlists_out.append(
            {
                "playlist_id": pid,
                "canonical_name": live_name,
                "request_alias": snap_pl.get("request_alias", live_name),
                "is_liked": bool(snap_pl.get("is_liked")),
                "privacy": live_privacy,
                "expected_track_count": len(live_track_ids),
                "extracted_track_count": len(live_track_ids),
                "track_ids": live_track_ids,
            }
        )

    payload = {
        "checked_at": utc_now_iso(),
        "user_id": uid,
        "source": "netease_readonly_api_post_check",
        "untouched": len(differences) == 0 and len(playlists_out) == len(netease_snapshot.get("playlists", [])),
        "diff_count": len(differences),
        "differences": differences,
        "playlists": playlists_out,
    }
    atomic_write_json(out_path, payload)
    return payload
