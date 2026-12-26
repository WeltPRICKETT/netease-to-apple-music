"""Hybrid AppleScript (JXA) + dual-backend UI automation execution engine."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from .apple_snapshot import probe_music_automation
from .matching import (
    append_jsonl,
    atomic_write_json,
    find_track_in_list,
    is_favorite_playlist,
    is_protected_playlist_name,
    normalize_music_text,
    utc_now_iso,
)
from .ui_driver import NativeAXMusicDriver, create_music_driver


def run_jxa(script: str, timeout: float = 30.0) -> Any:
    proc = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"JXA error rc={proc.returncode}: {proc.stderr.strip()}")
    out = proc.stdout.strip()
    return json.loads(out) if out else None


def run_applescript(script: str, timeout: float = 15.0) -> str:
    proc = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"AppleScript error rc={proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _escape_applescript_str(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def fetch_live_playlists() -> list[dict[str, Any]]:
    script = r"""
(() => {
  const Music = Application("Music");
  const pls = Music.userPlaylists();
  const out = [];
  for (let i = 0; i < pls.length; i++) {
    const p = pls[i];
    const n = p.tracks.length;
    const tracks = [];
    if (n > 0) {
      const names = p.tracks.name();
      const artists = p.tracks.artist();
      const durations = p.tracks.duration();
      const dbids = p.tracks.databaseID();
      const pids = p.tracks.persistentID();
      for (let j = 0; j < n; j++) {
        tracks.push({
          name: String(names[j] || ""),
          artist: String(artists[j] || ""),
          duration: Number(durations[j] || 0),
          database_id: Number(dbids[j] || 0),
          persistent_id: String(pids[j] || "")
        });
      }
    }
    out.push({
      name: String(p.name() || ""),
      persistent_id: String(p.persistentID() || ""),
      special_kind: String(p.specialKind() || "none"),
      track_count: n,
      tracks: tracks
    });
  }
  return JSON.stringify(out);
})();
"""
    return run_jxa(script, timeout=45.0)


def fetch_library_track_index() -> list[dict[str, Any]]:
    script = r"""
(() => {
  const Music = Application("Music");
  const libs = Music.libraryPlaylists();
  if (!libs || libs.length === 0) return JSON.stringify([]);
  const lib = libs[0];
  const n = lib.tracks.length;
  const out = [];
  if (n > 0) {
    const names = lib.tracks.name();
    const artists = lib.tracks.artist();
    const durations = lib.tracks.duration();
    const dbids = lib.tracks.databaseID();
    const pids = lib.tracks.persistentID();
    for (let i = 0; i < n; i++) {
      out.push({
        name: String(names[i] || ""),
        artist: String(artists[i] || ""),
        duration: Number(durations[i] || 0),
        database_id: Number(dbids[i] || 0),
        persistent_id: String(pids[i] || "")
      });
    }
  }
  return JSON.stringify(out);
})();
"""
    return run_jxa(script, timeout=30.0)


def create_playlist_applescript(name: str) -> str:
    escaped = _escape_applescript_str(name)
    script = f'''
tell application "Music"
    set newPl to make new user playlist with properties {{name:"{escaped}"}}
    return persistent ID of newPl
end tell
'''
    return run_applescript(script, timeout=15.0)


def duplicate_track_to_playlist(
    track_dbid: int,
    target_playlist_pid: str,
    *,
    source_playlist_pid: str | None = None,
    protected_pids: set[str] | None = None,
) -> None:
    if protected_pids and target_playlist_pid in protected_pids:
        raise RuntimeError(f"SAFETY REFUSAL: Cannot modify protected playlist {target_playlist_pid}")
    dst_esc = _escape_applescript_str(target_playlist_pid)
    if source_playlist_pid:
        src_esc = _escape_applescript_str(source_playlist_pid)
        src_expr = f'first track of (first user playlist whose persistent ID is "{src_esc}") whose database ID is {int(track_dbid)}'
    else:
        src_expr = f"first track of library playlist 1 whose database ID is {int(track_dbid)}"
    script = f'''
tell application "Music"
    set srcTrack to {src_expr}
    set dstPl to first user playlist whose persistent ID is "{dst_esc}"
    duplicate srcTrack to dstPl
end tell
'''
    run_applescript(script, timeout=15.0)


def resolve_or_create_playlists(
    plan: dict[str, Any],
    baseline_path: Path,
    *,
    extra_protected: set[str] | None = None,
) -> tuple[dict[str, dict[str, str]], set[str]]:
    """Resolve target playlists by persistent_id, creating missing ones safely (never Favorites or protected)."""
    protected_names = set(extra_protected or set()) | set(plan.get("protected_playlists") or [])
    protected_pids: set[str] = set()

    if baseline_path.is_file():
        base = json.loads(baseline_path.read_text(encoding="utf-8"))
        for pl in base.get("playlists", []):
            if is_favorite_playlist(pl) or is_protected_playlist_name(str(pl.get("name") or ""), protected_names):
                protected_pids.add(str(pl["persistent_id"]))

    live = fetch_live_playlists()
    by_exact: dict[str, dict[str, Any]] = {}
    by_norm: dict[str, dict[str, Any]] = {}
    for pl in live:
        if is_favorite_playlist(pl) or is_protected_playlist_name(str(pl.get("name") or ""), protected_names):
            protected_pids.add(str(pl["persistent_id"]))
            continue
        by_exact.setdefault(pl["name"], pl)
        by_norm.setdefault(normalize_music_text(pl["name"]), pl)

    resolved: dict[str, dict[str, str]] = {}
    for plan_pl in plan.get("playlists", []):
        target_name = plan_pl["target_name"]
        alias = plan_pl.get("request_alias") or target_name
        if is_protected_playlist_name(target_name, protected_names):
            raise RuntimeError(f"SAFETY REFUSAL: Target playlist {target_name!r} is protected")

        existing = (
            by_exact.get(target_name)
            or by_exact.get(alias)
            or by_norm.get(normalize_music_text(target_name))
            or by_norm.get(normalize_music_text(alias))
        )
        if existing:
            pid = str(existing["persistent_id"])
            live_name = str(existing["name"])
            created = False
        else:
            pid = create_playlist_applescript(target_name)
            live_name = target_name
            created = True
            new_entry = {"name": target_name, "persistent_id": pid, "special_kind": "none", "track_count": 0, "tracks": []}
            by_exact[target_name] = new_entry
            by_norm[normalize_music_text(target_name)] = new_entry

        resolved[target_name] = {
            "persistent_id": pid,
            "live_name": live_name,
            "target_name": target_name,
            "role": plan_pl["role"],
            "created": str(created).lower(),
        }
    return resolved, protected_pids


def load_checkpoint(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    if not path.is_file():
        return latest
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = (str(rec["target_playlist_persistent_id"]), str(rec["netease_id"]))
        latest[key] = rec
    return latest


def load_failures(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def rewrite_failures(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class AppleMusicExecutor:
    """Executes a migration_plan.json against local macOS Music.app with checkpointing & live verification."""

    def __init__(
        self,
        workdir: Path,
        *,
        backend: str = "auto",
        storefront: str | None = None,
        verify_every: int = 25,
        verbose: bool = True,
        protected_playlists: list[str] | None = None,
        driver: NativeAXMusicDriver | None = None,
    ) -> None:
        self.workdir = workdir.resolve()
        self.plan_path = self.workdir / "data/migration_plan.json"
        self.baseline_path = self.workdir / "snapshots/baseline_apple_music.json"
        self.checkpoint_path = self.workdir / "data/execution_checkpoint.jsonl"
        self.failures_path = self.workdir / "data/execution_failures.jsonl"
        self.playlist_map_path = self.workdir / "data/playlist_map.json"
        self.plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
        self.storefront = storefront or str(self.plan.get("storefront") or "cn")
        self.verify_every = max(1, int(verify_every))
        self.verbose = verbose
        self.protected_names = set(protected_playlists or []) | set(self.plan.get("protected_playlists") or [])
        self.driver = driver or create_music_driver(
            backend,
            storefront=self.storefront,
            verbose=verbose,
            protected_playlists=self.protected_names,
        )
        self.playlist_map: dict[str, dict[str, str]] = {}
        self.protected_pids: set[str] = set()
        self.live_playlists_by_pid: dict[str, dict[str, Any]] = {}
        self.library_tracks: list[dict[str, Any]] = []
        self.checkpoint: dict[tuple[str, str], dict[str, Any]] = {}
        self.duplicate_works_for_cloud: bool = True

    def log(self, msg: str) -> None:
        if self.verbose:
            print(f"[{utc_now_iso()}] {msg}", flush=True)

    def startup(self) -> None:
        probe = probe_music_automation(timeout_s=8.0)
        if not probe.get("ok"):
            raise RuntimeError(f"Music.app Automation preflight failed: {probe.get('error')} — {probe.get('hint')}")
        self.log(f"Automation preflight ok (backend={self.driver.backend_name}): {probe.get('music_info')}")
        self.driver.ensure_window()
        self.playlist_map, self.protected_pids = resolve_or_create_playlists(
            self.plan, self.baseline_path, extra_protected=self.protected_names
        )
        atomic_write_json(self.playlist_map_path, self.playlist_map)
        self.refresh_live_state()
        self.checkpoint = load_checkpoint(self.checkpoint_path)
        self.log(
            f"Resolved {len(self.playlist_map)} target playlists; loaded {len(self.checkpoint)} checkpoint keys; "
            f"library tracks={len(self.library_tracks)}"
        )

    def refresh_live_state(self) -> None:
        live = fetch_live_playlists()
        self.live_playlists_by_pid = {pl["persistent_id"]: pl for pl in live}
        self.library_tracks = fetch_library_track_index()

    def is_live_in_playlist(self, playlist_pid: str, track: dict[str, Any]) -> bool:
        pl = self.live_playlists_by_pid.get(playlist_pid)
        if not pl:
            return False
        return (
            find_track_in_list(
                pl.get("tracks", []),
                track["apple_title"],
                track["apple_artist"],
                track.get("apple_duration_ms"),
            )
            is not None
        )

    def find_in_live_any(self, track: dict[str, Any]) -> tuple[str | None, int] | None:
        hit = find_track_in_list(
            self.library_tracks,
            track["apple_title"],
            track["apple_artist"],
            track.get("apple_duration_ms"),
        )
        if hit and hit.get("database_id"):
            return (None, int(hit["database_id"]))
        for pid, pl in self.live_playlists_by_pid.items():
            hit = find_track_in_list(
                pl.get("tracks", []),
                track["apple_title"],
                track["apple_artist"],
                track.get("apple_duration_ms"),
            )
            if hit and hit.get("database_id"):
                return (pid, int(hit["database_id"]))
        return None

    def record_checkpoint(
        self,
        playlist_pid: str,
        playlist_name: str,
        track: dict[str, Any],
        status: str,
        method: str,
        *,
        verified: bool = False,
    ) -> None:
        rec = {
            "target_playlist_persistent_id": playlist_pid,
            "target_playlist_name": playlist_name,
            "netease_id": str(track["netease_id"]),
            "apple_catalog_id": str(track["apple_catalog_id"]),
            "apple_album_id": str(track.get("apple_album_id") or ""),
            "apple_title": track["apple_title"],
            "apple_artist": track["apple_artist"],
            "status": status,
            "method": method,
            "verified": verified,
            "timestamp": utc_now_iso(),
        }
        append_jsonl(self.checkpoint_path, rec)
        self.checkpoint[(playlist_pid, str(track["netease_id"]))] = rec

    def record_failure(
        self,
        playlist_pid: str,
        playlist_name: str,
        track: dict[str, Any],
        error: str,
        attempts: int,
    ) -> None:
        rec = {
            "target_playlist_persistent_id": playlist_pid,
            "target_playlist_name": playlist_name,
            "netease_id": str(track["netease_id"]),
            "apple_catalog_id": str(track["apple_catalog_id"]),
            "apple_album_id": str(track.get("apple_album_id") or ""),
            "apple_title": track["apple_title"],
            "apple_artist": track["apple_artist"],
            "apple_url": track.get("apple_url"),
            "error": error,
            "attempts": attempts,
            "timestamp": utc_now_iso(),
        }
        append_jsonl(self.failures_path, rec)

    def try_duplicate_if_in_library(self, playlist_pid: str, track: dict[str, Any]) -> bool:
        if not self.duplicate_works_for_cloud or self.is_live_in_playlist(playlist_pid, track):
            return False
        found = self.find_in_live_any(track)
        if not found:
            return False
        src_pid, dbid = found
        try:
            duplicate_track_to_playlist(
                dbid,
                playlist_pid,
                source_playlist_pid=src_pid,
                protected_pids=self.protected_pids,
            )
            return True
        except Exception as exc:
            self.log(f"osascript duplicate failed for {track['apple_title']!r}: {exc}")
            return False

    def run_smoke_test(self) -> dict[str, Any]:
        """Dynamically pick 1 planned track and verify open -> UI add -> live osascript confirmation."""
        self.startup()
        by_cat: dict[str, list[tuple[str, str, dict[str, Any]]]] = defaultdict(list)
        for pl in self.plan.get("playlists", []):
            tname = pl["target_name"]
            pid = self.playlist_map[tname]["persistent_id"]
            for t in pl.get("tracks", []):
                by_cat[str(t["apple_catalog_id"])].append((pid, tname, t))
        if not by_cat:
            raise RuntimeError("Migration plan has 0 planned tracks to smoke-test.")

        # Prefer a track appearing in >= 2 playlists so we also validate fast duplicate path
        chosen_cat = max(by_cat.keys(), key=lambda k: len(by_cat[k]))
        entries = by_cat[chosen_cat]
        p1_pid, p1_name, t1 = entries[0]
        p1_live = self.playlist_map[p1_name]["live_name"]

        t0 = time.monotonic()
        _, row = self.driver.open_album_or_song(
            t1["apple_url"],
            t1.get("apple_album_id"),
            t1["apple_catalog_id"],
            t1["apple_title"],
            t1.get("apple_duration_ms"),
        )
        if row is None:
            raise RuntimeError(f"Smoke test failed: could not locate track row for {t1['apple_title']!r}")
        open_s = round(time.monotonic() - t0, 2)

        status1 = self.driver.add_open_track_to_playlist(
            t1["apple_title"], t1.get("apple_duration_ms"), p1_live, initial_row=row
        )
        visible_s: float | None = None
        poll_start = time.monotonic()
        while time.monotonic() - poll_start < 12.0:
            self.refresh_live_state()
            if self.is_live_in_playlist(p1_pid, t1):
                visible_s = round(time.monotonic() - poll_start, 2)
                break
            time.sleep(0.5)
        if visible_s is None:
            raise RuntimeError("Smoke test failed: track did not materialize in Music.app playlist within 12s")
        self.record_checkpoint(p1_pid, p1_name, t1, status1, f"{self.driver.backend_name}_smoke", verified=True)

        dup_verified = None
        if len(entries) >= 2:
            p2_pid, p2_name, t2 = entries[1]
            if not self.is_live_in_playlist(p2_pid, t2):
                dup_ok = self.try_duplicate_if_in_library(p2_pid, t2)
                time.sleep(1.0)
                self.refresh_live_state()
                dup_verified = dup_ok and self.is_live_in_playlist(p2_pid, t2)
                if dup_verified:
                    self.record_checkpoint(p2_pid, p2_name, t2, "added", "osascript_duplicate_smoke", verified=True)

        return {
            "ok": True,
            "backend": self.driver.backend_name,
            "track": f"{t1['apple_title']} — {t1['apple_artist']}",
            "catalog_id": chosen_cat,
            "open_seconds": open_s,
            "sync_visible_seconds": visible_s,
            "duplicate_fastpath_verified": dup_verified,
        }

    def _build_grouped_work(self, resume: bool = False) -> list[dict[str, Any]]:
        by_catalog: dict[str, list[tuple[str, str, dict[str, Any]]]] = defaultdict(list)
        skipped_done = 0

        for pl in self.plan.get("playlists", []):
            tname = pl["target_name"]
            pid = self.playlist_map[tname]["persistent_id"]
            for t in pl.get("tracks", []):
                nid = str(t["netease_id"])
                cp = self.checkpoint.get((pid, nid))
                if self.is_live_in_playlist(pid, t):
                    if not cp or cp.get("status") == "failed" or not cp.get("verified"):
                        self.record_checkpoint(pid, tname, t, "already_present", "live_cache", verified=True)
                    skipped_done += 1
                    continue
                if resume and cp and cp.get("status") in ("added", "already_present") and cp.get("verified") is True:
                    # Live check above already returned False; do not trust stale verified flag — re-queue safely
                    pass
                by_catalog[str(t["apple_catalog_id"])].append((pid, tname, t))

        groups = []
        for cat_id, targets in by_catalog.items():
            sample = targets[0][2]
            groups.append(
                {
                    "apple_catalog_id": cat_id,
                    "apple_album_id": str(sample.get("apple_album_id") or ""),
                    "sample_track": sample,
                    "targets": targets,
                }
            )
        groups.sort(key=lambda g: (g["apple_album_id"], g["apple_catalog_id"]))
        self.log(
            f"Work queue: {len(groups)} unique catalog tracks ({sum(len(g['targets']) for g in groups)} adds), "
            f"already_live={skipped_done}"
        )
        return groups

    def _verify_batch(self, pending_verifications: list[tuple[str, str, dict[str, Any]]]) -> list[tuple[str, str, dict[str, Any]]]:
        if not pending_verifications:
            return []
        self.refresh_live_state()
        missing = [(pid, tn, tr) for pid, tn, tr in pending_verifications if not self.is_live_in_playlist(pid, tr)]
        if missing:
            time.sleep(2.5)
            self.refresh_live_state()
            missing = [(pid, tn, tr) for pid, tn, tr in missing if not self.is_live_in_playlist(pid, tr)]
        missing_keys = {(pid, str(tr["netease_id"])) for pid, _, tr in missing}
        for pid, tname, track in pending_verifications:
            if (pid, str(track["netease_id"])) not in missing_keys:
                self.record_checkpoint(pid, tname, track, "added", "batch_verified", verified=True)
        verified_count = len(pending_verifications) - len(missing)
        self.log(f"Batch verification: {verified_count}/{len(pending_verifications)} confirmed live (missing={len(missing)})")
        return missing

    def run_batch(self, batch_size: int = 0, resume: bool = False) -> dict[str, Any]:
        self.startup()
        groups = self._build_grouped_work(resume=resume)
        if batch_size > 0:
            groups = groups[:batch_size]

        counts = {"backend": self.driver.backend_name, "added": 0, "already_present": 0, "failed": 0, "verified_missing": 0}
        pending_verifications: list[tuple[str, str, dict[str, Any]]] = []

        for idx, grp in enumerate(groups, start=1):
            sample = grp["sample_track"]
            targets = grp["targets"]
            album_id = grp["apple_album_id"]
            cat_id = grp["apple_catalog_id"]
            title = sample["apple_title"]
            dur_ms = sample.get("apple_duration_ms")
            url = sample["apple_url"]

            remaining_targets: list[tuple[str, str, dict[str, Any]]] = []
            for pid, tname, track in targets:
                if self.is_live_in_playlist(pid, track):
                    self.record_checkpoint(pid, tname, track, "already_present", "live_cache", verified=True)
                    counts["already_present"] += 1
                elif self.try_duplicate_if_in_library(pid, track):
                    self.record_checkpoint(pid, tname, track, "added", "osascript_duplicate")
                    counts["added"] += 1
                    pending_verifications.append((pid, tname, track))
                else:
                    remaining_targets.append((pid, tname, track))

            if remaining_targets:
                try:
                    page_state, row = self.driver.open_album_or_song(url, album_id, cat_id, title, dur_ms)
                    if row is None:
                        raise RuntimeError(f"Track {title!r} not found in Music.app trackTable for {url}")
                    for t_idx, (pid, tname, track) in enumerate(remaining_targets):
                        live_name = self.playlist_map[tname]["live_name"]
                        try:
                            status = self.driver.add_open_track_to_playlist(
                                title,
                                dur_ms,
                                live_name,
                                initial_state=page_state if t_idx == 0 else None,
                                initial_row=row if t_idx == 0 else None,
                            )
                            self.record_checkpoint(pid, tname, track, status, f"{self.driver.backend_name}_ui")
                            counts[status] += 1
                            pending_verifications.append((pid, tname, track))
                        except Exception as exc:
                            self.log(f"ERROR adding {title!r} -> {tname!r}: {exc}")
                            self.record_checkpoint(pid, tname, track, "failed", f"{self.driver.backend_name}_ui")
                            self.record_failure(pid, tname, track, str(exc), attempts=3)
                            counts["failed"] += 1
                except Exception as exc:
                    for pid, tname, track in remaining_targets:
                        self.log(f"ERROR opening/adding {title!r} -> {tname!r}: {exc}")
                        self.record_checkpoint(pid, tname, track, "failed", f"{self.driver.backend_name}_ui")
                        self.record_failure(pid, tname, track, str(exc), attempts=3)
                        counts["failed"] += 1

            if idx % self.verify_every == 0 or idx == len(groups):
                missing = self._verify_batch(pending_verifications)
                for pid, tname, track in missing:
                    counts["verified_missing"] += 1
                    self.record_failure(pid, tname, track, "missing_on_deferred_verify", attempts=1)
                    self.record_checkpoint(pid, tname, track, "failed", "deferred_verify")
                pending_verifications.clear()

        return counts

    def run_repair(self) -> dict[str, Any]:
        self.startup()
        failure_reasons: dict[tuple[str, str], str] = {
            (str(f["target_playlist_persistent_id"]), str(f["netease_id"])): str(f.get("error") or "")
            for f in load_failures(self.failures_path)
        }

        all_missing: list[tuple[str, str, dict[str, Any]]] = []
        for pl in self.plan.get("playlists", []):
            tname = pl["target_name"]
            pid = self.playlist_map[tname]["persistent_id"]
            for t in pl.get("tracks", []):
                if not self.is_live_in_playlist(pid, t):
                    all_missing.append((pid, tname, t))
                else:
                    cp = self.checkpoint.get((pid, str(t["netease_id"])))
                    if not cp or cp.get("status") == "failed":
                        self.record_checkpoint(pid, tname, t, "already_present", "repair_live_check", verified=True)

        self.log(f"Repair pass: {len(all_missing)} missing entries found in live Music.app check")
        if not all_missing:
            rewrite_failures(self.failures_path, [])
            return {"backend": self.driver.backend_name, "repaired": 0, "already_present": 0, "failed_after_repair": 0}

        counts = {"backend": self.driver.backend_name, "repaired": 0, "already_present": 0, "failed_after_repair": 0}
        missing_by_cat: dict[str, list[tuple[str, str, dict[str, Any]]]] = defaultdict(list)

        for pid, tname, track in all_missing:
            if self.try_duplicate_if_in_library(pid, track):
                self.record_checkpoint(pid, tname, track, "added", "repair_osascript_duplicate")
                counts["repaired"] += 1
            else:
                missing_by_cat[str(track["apple_catalog_id"])].append((pid, tname, track))

        remaining_failures: list[dict[str, Any]] = []
        groups = sorted(missing_by_cat.items(), key=lambda kv: (str(kv[1][0][2].get("apple_album_id") or ""), kv[0]))

        for idx, (cat_id, targets) in enumerate(groups, start=1):
            sample = targets[0][2]
            album_id = str(sample.get("apple_album_id") or "")
            title = sample["apple_title"]
            dur_ms = sample.get("apple_duration_ms")
            url = sample["apple_url"]

            ui_targets: list[tuple[str, str, dict[str, Any]]] = []
            for pid, tname, track in targets:
                if self.is_live_in_playlist(pid, track):
                    self.record_checkpoint(pid, tname, track, "already_present", "repair_live_cache", verified=True)
                    counts["already_present"] += 1
                elif self.try_duplicate_if_in_library(pid, track):
                    self.record_checkpoint(pid, tname, track, "added", "repair_osascript_duplicate")
                    counts["repaired"] += 1
                else:
                    ui_targets.append((pid, tname, track))

            if not ui_targets:
                continue

            try:
                page_state, row = self.driver.open_album_or_song(url, album_id, cat_id, title, dur_ms, force_reopen=False)
                if row is None:
                    page_state, row = self.driver.open_album_or_song(url, album_id, cat_id, title, dur_ms, force_reopen=True)
                if row is None:
                    raise RuntimeError(f"Repair: track {title!r} not found in trackTable for {url}")
                for t_idx, (pid, tname, track) in enumerate(ui_targets):
                    live_name = self.playlist_map[tname]["live_name"]
                    try:
                        status = self.driver.add_open_track_to_playlist(
                            title,
                            dur_ms,
                            live_name,
                            allow_foreground_fallback=True,
                            retries=3,
                            initial_state=page_state if t_idx == 0 else None,
                            initial_row=row if t_idx == 0 else None,
                        )
                        self.record_checkpoint(pid, tname, track, status, f"repair_{self.driver.backend_name}_ui")
                        counts["already_present" if status == "already_present" else "repaired"] += 1
                    except Exception as exc:
                        err_msg = str(exc)
                        failure_reasons[(pid, str(track["netease_id"]))] = err_msg
                        counts["failed_after_repair"] += 1
                        self.record_checkpoint(pid, tname, track, "failed", f"repair_{self.driver.backend_name}_ui")
                        remaining_failures.append(
                            {
                                "target_playlist_persistent_id": pid,
                                "target_playlist_name": tname,
                                "netease_id": str(track["netease_id"]),
                                "apple_catalog_id": str(track["apple_catalog_id"]),
                                "apple_album_id": album_id,
                                "apple_title": title,
                                "apple_artist": track["apple_artist"],
                                "apple_url": url,
                                "error": err_msg,
                                "attempts": 3,
                                "timestamp": utc_now_iso(),
                            }
                        )
            except Exception as exc:
                err_msg = str(exc)
                for pid, tname, track in ui_targets:
                    failure_reasons[(pid, str(track["netease_id"]))] = err_msg
                    counts["failed_after_repair"] += 1
                    self.record_checkpoint(pid, tname, track, "failed", f"repair_{self.driver.backend_name}_ui")
                    remaining_failures.append(
                        {
                            "target_playlist_persistent_id": pid,
                            "target_playlist_name": tname,
                            "netease_id": str(track["netease_id"]),
                            "apple_catalog_id": str(track["apple_catalog_id"]),
                            "apple_album_id": album_id,
                            "apple_title": title,
                            "apple_artist": track["apple_artist"],
                            "apple_url": url,
                            "error": err_msg,
                            "attempts": 3,
                            "timestamp": utc_now_iso(),
                        }
                    )

            if idx % 20 == 0:
                self.refresh_live_state()

        time.sleep(3.0)
        self.refresh_live_state()
        late_dups = 0
        for pl in self.plan.get("playlists", []):
            tname = pl["target_name"]
            pid = self.playlist_map[tname]["persistent_id"]
            for t in pl.get("tracks", []):
                if not self.is_live_in_playlist(pid, t) and self.try_duplicate_if_in_library(pid, t):
                    self.record_checkpoint(pid, tname, t, "added", "repair_final_duplicate")
                    counts["repaired"] += 1
                    late_dups += 1
        if late_dups:
            time.sleep(2.5)
            self.refresh_live_state()

        final_failures: list[dict[str, Any]] = []
        seen_failed: set[tuple[str, str]] = set()
        for f in remaining_failures:
            key = (f["target_playlist_persistent_id"], f["netease_id"])
            pl = self.live_playlists_by_pid.get(f["target_playlist_persistent_id"], {})
            if find_track_in_list(pl.get("tracks", []), f["apple_title"], f["apple_artist"], None):
                continue
            if key not in seen_failed:
                seen_failed.add(key)
                final_failures.append(f)

        for pl in self.plan.get("playlists", []):
            tname = pl["target_name"]
            pid = self.playlist_map[tname]["persistent_id"]
            for t in pl.get("tracks", []):
                nid = str(t["netease_id"])
                if not self.is_live_in_playlist(pid, t) and (pid, nid) not in seen_failed:
                    seen_failed.add((pid, nid))
                    err = failure_reasons.get((pid, nid), "not_present_in_live_playlist_after_repair")
                    final_failures.append(
                        {
                            "target_playlist_persistent_id": pid,
                            "target_playlist_name": tname,
                            "netease_id": nid,
                            "apple_catalog_id": str(t["apple_catalog_id"]),
                            "apple_album_id": str(t.get("apple_album_id") or ""),
                            "apple_title": t["apple_title"],
                            "apple_artist": t["apple_artist"],
                            "apple_url": t.get("apple_url"),
                            "error": err,
                            "attempts": 1,
                            "timestamp": utc_now_iso(),
                        }
                    )

        counts["failed_after_repair"] = len(final_failures)
        rewrite_failures(self.failures_path, final_failures)
        return counts
