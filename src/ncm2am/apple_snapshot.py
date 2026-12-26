"""Read-only Apple Music (Music.app) JXA snapshotter and CSV/JSON exporter."""

from __future__ import annotations

import csv
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .matching import atomic_write_json, is_favorite_playlist, utc_now_iso

JXA_PREFLIGHT_SCRIPT = (
    'JSON.stringify({name: Application("Music").name(), '
    'version: Application("Music").version(), '
    'user_playlist_count: Application("Music").userPlaylists.length})'
)

JXA_SNAPSHOT_SCRIPT = r"""
(() => {
  const Music = Application("Music");
  const pls = Music.userPlaylists();
  const playlists = [];
  for (let pIdx = 0; pIdx < pls.length; pIdx++) {
    const p = pls[pIdx];
    const n = p.tracks.length;
    const tracks = [];
    if (n > 0) {
      const pids = p.tracks.persistentID();
      const dbids = p.tracks.databaseID();
      const names = p.tracks.name();
      const artists = p.tracks.artist();
      const albums = p.tracks.album();
      const durations = p.tracks.duration();
      let favs = [];
      try {
        favs = p.tracks.favorited();
      } catch (e) {
        try {
          favs = p.tracks.loved();
        } catch (e2) {
          favs = [];
        }
      }
      for (let i = 0; i < n; i++) {
        tracks.push({
          persistent_id: String(pids[i] || ""),
          database_id: Number(dbids[i] || 0),
          name: String(names[i] || ""),
          artist: String(artists[i] || ""),
          album: String(albums[i] || ""),
          duration: Number(durations[i] || 0),
          favorited: Boolean(favs[i])
        });
      }
    }
    playlists.push({
      name: String(p.name() || ""),
      persistent_id: String(p.persistentID() || ""),
      special_kind: String(p.specialKind() || "none"),
      track_count: n,
      tracks: tracks
    });
  }

  let favoriteSongsCount = 0;
  const libs = Music.libraryPlaylists();
  if (libs.length > 0 && libs[0].tracks.length > 0) {
    let libFavs = [];
    try {
      libFavs = libs[0].tracks.favorited();
    } catch (e) {
      try {
        libFavs = libs[0].tracks.loved();
      } catch (e2) {
        libFavs = [];
      }
    }
    for (let i = 0; i < libFavs.length; i++) {
      if (libFavs[i]) favoriteSongsCount++;
    }
  } else {
    const seen = new Set();
    for (const pl of playlists) {
      for (const t of pl.tracks) {
        if (t.favorited && !seen.has(t.persistent_id)) {
          seen.add(t.persistent_id);
          favoriteSongsCount++;
        }
      }
    }
  }

  return JSON.stringify({
    favorite_songs_count: favoriteSongsCount,
    playlists: playlists
  });
})();
"""


def probe_music_automation(timeout_s: float = 8.0) -> dict[str, Any]:
    """Read-only probe for Music.app AppleEvent Automation permission.

    Never attempts to auto-click macOS TCC security dialogs; returns actionable guidance on denial/timeout.
    """
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", JXA_PREFLIGHT_SCRIPT],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except FileNotFoundError:
        return {
            "ok": False,
            "error": "osascript_not_found",
            "hint": "This tool requires macOS with /usr/bin/osascript and Apple Music (Music.app).",
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": "automation_timeout_or_prompt_waiting",
            "hint": (
                "Music.app Automation call timed out. Check if a macOS permission dialog is awaiting approval, "
                "or grant Automation -> Music in System Settings -> Privacy & Security -> Automation, "
                "and press Escape in Music.app if a popup menu is open."
            ),
        }

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        return {
            "ok": False,
            "error": err,
            "hint": (
                "Grant Automation permission for your terminal/agent host to control Music.app in "
                "System Settings -> Privacy & Security -> Automation."
            ),
        }
    info = json.loads(proc.stdout.strip())
    return {"ok": True, "music_info": info}


def capture_apple_music_snapshot(
    out_path: Path | None = None,
    *,
    run_preflight: bool = True,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Capture live Music.app playlists, tracks, and favorited counts via JXA osascript."""
    if run_preflight:
        probe = probe_music_automation(timeout_s=8.0)
        if not probe.get("ok"):
            raise RuntimeError(f"Music.app Automation preflight failed: {probe.get('error')} — {probe.get('hint')}")

    proc = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", JXA_SNAPSHOT_SCRIPT],
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"JXA snapshot failed (rc={proc.returncode}): {proc.stderr.strip()}")

    payload = json.loads(proc.stdout.strip())
    playlists = payload.get("playlists") or []
    fav_pl_count = sum(int(pl.get("track_count") or 0) for pl in playlists if is_favorite_playlist(pl))
    snapshot = {
        "captured_at": utc_now_iso(),
        "favorite_songs_count": int(payload.get("favorite_songs_count") or 0),
        "favorite_playlist_count": fav_pl_count,
        "playlists": playlists,
    }
    if out_path is not None:
        atomic_write_json(out_path, snapshot)
    return snapshot


def export_snapshot_csv(snapshot: dict[str, Any], out_path: Path) -> None:
    """Export an Apple Music snapshot into a portable CSV playlist table."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    fieldnames = [
        "playlist_name",
        "playlist_persistent_id",
        "special_kind",
        "track_name",
        "artist",
        "album",
        "duration_sec",
        "favorited",
        "track_persistent_id",
    ]
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for pl in snapshot.get("playlists", []):
            for tr in pl.get("tracks", []):
                writer.writerow(
                    {
                        "playlist_name": pl.get("name", ""),
                        "playlist_persistent_id": pl.get("persistent_id", ""),
                        "special_kind": pl.get("special_kind", "none"),
                        "track_name": tr.get("name", ""),
                        "artist": tr.get("artist", ""),
                        "album": tr.get("album", ""),
                        "duration_sec": round(float(tr.get("duration") or 0.0), 2),
                        "favorited": bool(tr.get("favorited")),
                        "track_persistent_id": tr.get("persistent_id", ""),
                    }
                )
    os.replace(tmp, out_path)
