"""General post-migration invariant audit, reconciliation, and Markdown/JSON/CSV reporter."""

from __future__ import annotations

import csv
import json
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .apple_snapshot import capture_apple_music_snapshot
from .matching import (
    FALLBACK_STATUSES,
    FAVORITE_PLAYLIST_NAMES,
    PLACEHOLDER_REASONS,
    VALID_MATCH_STATUSES,
    atomic_write_json,
    atomic_write_text,
    extract_apple_track_fields,
    is_favorite_playlist,
    normalize_music_text,
    normalize_playlist_name,
    scan_text_for_secrets,
    tracks_match_live,
    utc_now_iso,
)
from .netease import capture_post_netease_check


def _md_escape(text: Any) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ").strip()


def _clean_error(raw_err: str) -> str:
    collapsed = " ".join((raw_err or "").strip().split())
    return collapsed[:397] + "..." if len(collapsed) > 400 else collapsed


def _load_plan_mappings(
    plan: dict[str, Any],
) -> tuple[dict[tuple[str, str], str], dict[str, str], set[str], dict[str, dict[str, Any]]]:
    assignments: dict[tuple[str, str], str] = {}
    r2_map: dict[str, str] = {}
    r2_names: set[str] = set()
    by_norm: dict[str, dict[str, Any]] = {}

    for pl in plan.get("playlists", []):
        target_name = str(pl.get("target_name") or "")
        spid = str(pl.get("source_playlist_id") or "")
        is_r2 = str(pl.get("role") or "").lower() == "r2"
        if target_name:
            by_norm[normalize_playlist_name(target_name)] = pl
        if is_r2 and target_name:
            r2_names.add(target_name)
        for key in ("tracks", "deduped_entries"):
            for tr in pl.get(key) or []:
                nid = str(tr.get("netease_id") or "")
                if nid and target_name:
                    assignments[(spid, nid)] = target_name
                    if is_r2:
                        r2_map[nid] = target_name
    return assignments, r2_map, r2_names, by_norm


def _load_execution_failures(
    path: Path,
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    by_target_nid: dict[tuple[str, str], dict[str, Any]] = {}
    by_nid: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return by_target_nid, by_nid
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        nid = str(rec.get("netease_id") or "")
        tname = str(rec.get("target_playlist_name") or "")
        if nid:
            by_nid[nid] = rec
            if tname:
                by_target_nid[(normalize_playlist_name(tname), nid)] = rec
    return by_target_nid, by_nid


def reconcile_and_build_reports(workdir: Path) -> dict[str, Any]:
    """Reconcile 100% of extracted entries against post-migration Apple Music & NetEase snapshots."""
    root = workdir.resolve()
    netease_snapshot = json.loads((root / "data/netease_snapshot.json").read_text(encoding="utf-8"))
    catalog_raw = json.loads((root / "data/catalog_matches.json").read_text(encoding="utf-8"))
    catalog_matches: dict[str, dict[str, Any]] = catalog_raw["matches"]
    plan = json.loads((root / "data/migration_plan.json").read_text(encoding="utf-8"))
    baseline_apple = json.loads((root / "snapshots/baseline_apple_music.json").read_text(encoding="utf-8"))
    post_apple = json.loads((root / "snapshots/post_apple_music.json").read_text(encoding="utf-8"))
    post_netease = json.loads((root / "snapshots/post_netease_check.json").read_text(encoding="utf-8"))
    failures_by_target_nid, failures_by_nid = _load_execution_failures(root / "data/execution_failures.jsonl")

    plan_assignments, r2_map, r2_names, plan_by_norm = _load_plan_mappings(plan)
    liked_mode = str(plan.get("liked_mode") or "genre-split")

    post_playlists_by_norm: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pl in post_apple.get("playlists", []):
        post_playlists_by_norm[normalize_playlist_name(pl["name"])].append(pl)

    unmatched_agg: dict[str, dict[str, Any]] = {}
    fallbacks_agg: dict[str, dict[str, Any]] = {}
    failed_records: list[dict[str, Any]] = []

    total_entries = 0
    unique_nids: set[str] = set()
    verified_entries = 0
    unmatched_entries = 0
    failed_entries = 0
    fallback_entries = 0
    skipped_liked_entries = 0

    playlist_stats: list[dict[str, Any]] = []
    r2_bucket_stats: dict[str, dict[str, Any]] = {
        name: {
            "target_name": name,
            "matched_in_bucket": 0,
            "verified": 0,
            "failed_after_repair": 0,
            "live_apple_count": sum(int(p.get("track_count", 0)) for p in post_playlists_by_norm.get(normalize_playlist_name(name), [])),
            "persistent_ids": [str(p.get("persistent_id", "")) for p in post_playlists_by_norm.get(normalize_playlist_name(name), [])],
        }
        for name in sorted(r2_names)
    }

    for pl in netease_snapshot.get("playlists", []):
        spid = str(pl["playlist_id"])
        is_liked = bool(pl.get("is_liked"))
        pl_total = len(pl.get("tracks", []))
        pl_verified = 0
        pl_unmatched = 0
        pl_failed = 0
        pl_fallbacks = 0

        if is_liked and liked_mode == "skip":
            total_entries += pl_total
            skipped_liked_entries += pl_total
            for tr in pl.get("tracks", []):
                unique_nids.add(str(tr["netease_id"]))
            playlist_stats.append(
                {
                    "playlist_id": spid,
                    "canonical_name": pl["canonical_name"],
                    "request_alias": pl.get("request_alias", pl["canonical_name"]),
                    "is_liked": True,
                    "privacy": pl.get("privacy", 0),
                    "total_tracks": pl_total,
                    "verified_in_apple_music": 0,
                    "unmatched_skipped": 0,
                    "failed_after_repair": 0,
                    "fallbacks_used": 0,
                    "deduped_in_plan": 0,
                    "live_apple_track_count": None,
                }
            )
            continue

        for tr in pl.get("tracks", []):
            total_entries += 1
            nid = str(tr["netease_id"])
            unique_nids.add(nid)
            match_obj = catalog_matches.get(nid)
            if not match_obj or match_obj.get("match_status") not in VALID_MATCH_STATUSES:
                raise RuntimeError(f"netease_id {nid} missing or invalid in catalog_matches.json")
            status = str(match_obj["match_status"])

            if is_liked:
                target_name = r2_map.get(nid) or plan_assignments.get((spid, nid), "")
            else:
                target_name = plan_assignments.get((spid, nid)) or pl["canonical_name"]

            src_info = {
                "playlist_id": spid,
                "canonical_name": pl["canonical_name"],
                "request_alias": pl.get("request_alias", pl["canonical_name"]),
                "role": "r2" if is_liked else "r1",
                "target_playlist_name": target_name or None,
            }

            if status == "unmatched":
                unmatched_entries += 1
                pl_unmatched += 1
                reason = str(match_obj.get("unmatched_reason") or "").strip() or "no_passing_candidate_on_apple_music"
                if nid not in unmatched_agg:
                    unmatched_agg[nid] = {
                        "category": "unmatched",
                        "match_status": "unmatched",
                        "netease_id": nid,
                        "title": tr["title"],
                        "artists": tr.get("artists") or [],
                        "album": tr.get("album") or "",
                        "duration_ms": tr.get("duration_ms") or 0,
                        "source_playlists": [src_info],
                        "target_playlists": [],
                        "reason": reason,
                        "unmatched_reason": reason,
                        "top_rejected_candidate": match_obj.get("top_rejected_candidate"),
                    }
                else:
                    unmatched_agg[nid]["source_playlists"].append(src_info)
                continue

            apple_title, apple_artist, apple_dur_s = extract_apple_track_fields(match_obj)
            apple_dur_ms = int(apple_dur_s * 1000) if apple_dur_s else match_obj.get("apple_duration_ms")
            candidate_pls = post_playlists_by_norm.get(normalize_playlist_name(target_name), [])
            if not candidate_pls and not is_liked:
                candidate_pls = post_playlists_by_norm.get(normalize_playlist_name(pl.get("request_alias", "")), [])

            found = any(
                tracks_match_live(am_tr, apple_title, apple_artist, apple_dur_ms)
                for am_pl in candidate_pls
                for am_tr in am_pl.get("tracks", [])
            )

            if status in FALLBACK_STATUSES:
                fallback_entries += 1
                pl_fallbacks += 1
                fb_reason = str(match_obj.get("fallback_reason") or match_obj.get("match_detail") or f"{status}_matched").strip()
                if nid not in fallbacks_agg:
                    fallbacks_agg[nid] = {
                        "category": status,
                        "match_status": status,
                        "netease_id": nid,
                        "title": tr["title"],
                        "artists": tr.get("artists") or [],
                        "album": tr.get("album") or "",
                        "apple_catalog_id": match_obj.get("apple_catalog_id"),
                        "apple_title": apple_title,
                        "apple_artist": apple_artist,
                        "apple_album": match_obj.get("apple_album") or "",
                        "apple_url": match_obj.get("apple_url"),
                        "source_playlists": [src_info],
                        "target_playlists": [target_name] if target_name else [],
                        "in_apple_music": found,
                        "reason": fb_reason,
                        "fallback_reason": fb_reason,
                    }
                else:
                    fallbacks_agg[nid]["source_playlists"].append(src_info)
                    if target_name and target_name not in fallbacks_agg[nid]["target_playlists"]:
                        fallbacks_agg[nid]["target_playlists"].append(target_name)
                    fallbacks_agg[nid]["in_apple_music"] = fallbacks_agg[nid]["in_apple_music"] and found

            if is_liked and target_name in r2_bucket_stats:
                r2_bucket_stats[target_name]["matched_in_bucket"] += 1

            if found:
                verified_entries += 1
                pl_verified += 1
                if is_liked and target_name in r2_bucket_stats:
                    r2_bucket_stats[target_name]["verified"] += 1
            else:
                failed_entries += 1
                pl_failed += 1
                if is_liked and target_name in r2_bucket_stats:
                    r2_bucket_stats[target_name]["failed_after_repair"] += 1
                fail_rec = failures_by_target_nid.get((normalize_playlist_name(target_name), nid)) or failures_by_nid.get(nid)
                err_reason = _clean_error(str((fail_rec or {}).get("error") or ""))
                if err_reason.casefold() in PLACEHOLDER_REASONS:
                    err_reason = (
                        f"missing_in_post_apple_music_snapshot: '{apple_title}' by '{apple_artist}' "
                        f"not found in target playlist '{target_name}'"
                    )
                failed_records.append(
                    {
                        "category": "failed_after_repair",
                        "status": "failed_after_repair",
                        "match_status": status,
                        "netease_id": nid,
                        "title": tr["title"],
                        "artists": tr.get("artists") or [],
                        "album": tr.get("album") or "",
                        "source_playlist_id": spid,
                        "source_playlist_name": pl["canonical_name"],
                        "source_playlists": [spid],
                        "target_playlist_name": target_name,
                        "apple_catalog_id": match_obj.get("apple_catalog_id"),
                        "apple_title": apple_title,
                        "apple_artist": apple_artist,
                        "apple_album": match_obj.get("apple_album") or "",
                        "apple_url": match_obj.get("apple_url"),
                        "reason": err_reason,
                        "error_reason": err_reason,
                    }
                )

        target_live = post_playlists_by_norm.get(normalize_playlist_name(pl["canonical_name"]), [])
        plan_pl = plan_by_norm.get(normalize_playlist_name(pl["canonical_name"]))
        playlist_stats.append(
            {
                "playlist_id": spid,
                "canonical_name": pl["canonical_name"],
                "request_alias": pl.get("request_alias", pl["canonical_name"]),
                "is_liked": is_liked,
                "privacy": pl.get("privacy", 0),
                "total_tracks": pl_total,
                "verified_in_apple_music": pl_verified,
                "unmatched_skipped": pl_unmatched,
                "failed_after_repair": pl_failed,
                "fallbacks_used": pl_fallbacks,
                "deduped_in_plan": int(plan_pl.get("deduped_count", 0)) if plan_pl else 0,
                "live_apple_track_count": sum(int(p.get("track_count", 0)) for p in target_live) if not is_liked else None,
            }
        )

    unmatched_list = sorted(unmatched_agg.values(), key=lambda x: (x["source_playlists"][0]["playlist_id"], x["title"], x["netease_id"]))
    live_remix_list = sorted([v for v in fallbacks_agg.values() if v["match_status"] == "live_remix_fallback"], key=lambda x: (x["title"], x["netease_id"]))
    alt_version_list = sorted([v for v in fallbacks_agg.values() if v["match_status"] == "alt_version_fallback"], key=lambda x: (x["title"], x["netease_id"]))

    unmatched_payload = {
        "generated_at": utc_now_iso(),
        "summary": {
            "total_entries": total_entries,
            "unique_tracks": len(unique_nids),
            "verified_in_apple_music": verified_entries,
            "unmatched_unique": len(unmatched_list),
            "unmatched_entries": unmatched_entries,
            "failed_after_repair_entries": failed_entries,
            "skipped_liked_entries": skipped_liked_entries,
            "live_remix_fallback_unique": len(live_remix_list),
            "alt_version_fallback_unique": len(alt_version_list),
            "fallbacks_used_unique": len(live_remix_list) + len(alt_version_list),
            "fallbacks_used_entries": fallback_entries,
        },
        "unmatched": unmatched_list,
        "failed_after_repair": failed_records,
        "live_remix_fallback": live_remix_list,
        "alt_version_fallback": alt_version_list,
    }
    atomic_write_json(root / "reports/UNMATCHED_AND_FALLBACKS.json", unmatched_payload)

    # Write CSV
    csv_path = root / "reports/UNMATCHED_AND_FALLBACKS.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_tmp = csv_path.with_suffix(".csv.tmp")
    fieldnames = [
        "category", "netease_id", "netease_title", "netease_artists", "netease_album",
        "source_playlists", "target_playlists", "apple_catalog_id", "apple_title",
        "apple_artist", "apple_album", "status", "reason",
    ]
    with open(csv_tmp, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for item in failed_records:
            writer.writerow(
                {
                    "category": "failed_after_repair",
                    "netease_id": item["netease_id"],
                    "netease_title": item["title"],
                    "netease_artists": "; ".join(item["artists"]),
                    "netease_album": item["album"],
                    "source_playlists": f"{item['source_playlist_name']} ({item['source_playlist_id']})",
                    "target_playlists": item["target_playlist_name"],
                    "apple_catalog_id": item.get("apple_catalog_id") or "",
                    "apple_title": item.get("apple_title") or "",
                    "apple_artist": item.get("apple_artist") or "",
                    "apple_album": item.get("apple_album") or "",
                    "status": "failed_after_repair",
                    "reason": item["reason"],
                }
            )
        for item in live_remix_list + alt_version_list:
            writer.writerow(
                {
                    "category": item["category"],
                    "netease_id": item["netease_id"],
                    "netease_title": item["title"],
                    "netease_artists": "; ".join(item["artists"]),
                    "netease_album": item["album"],
                    "source_playlists": "; ".join(f"{s['canonical_name']} ({s['playlist_id']})" for s in item["source_playlists"]),
                    "target_playlists": "; ".join(item["target_playlists"]),
                    "apple_catalog_id": item.get("apple_catalog_id") or "",
                    "apple_title": item.get("apple_title") or "",
                    "apple_artist": item.get("apple_artist") or "",
                    "apple_album": item.get("apple_album") or "",
                    "status": "verified_in_apple_music" if item["in_apple_music"] else "failed_after_repair",
                    "reason": item["reason"],
                }
            )
        for item in unmatched_list:
            writer.writerow(
                {
                    "category": "unmatched",
                    "netease_id": item["netease_id"],
                    "netease_title": item["title"],
                    "netease_artists": "; ".join(item["artists"]),
                    "netease_album": item["album"],
                    "source_playlists": "; ".join(f"{s['canonical_name']} ({s['playlist_id']})" for s in item["source_playlists"]),
                    "target_playlists": "",
                    "apple_catalog_id": "",
                    "apple_title": "",
                    "apple_artist": "",
                    "apple_album": "",
                    "status": "skipped_unmatched",
                    "reason": item["reason"],
                }
            )
    os.replace(csv_tmp, csv_path)

    # Write Markdown report
    matched_entries = total_entries - unmatched_entries - skipped_liked_entries
    rate = (verified_entries / matched_entries * 100.0) if matched_entries else 0.0
    lines = [
        "# NetEase Cloud Music -> Apple Music Migration Report",
        "",
        f"- **Generated (UTC)**: `{utc_now_iso()}`",
        f"- **Storefront**: `{plan.get('storefront', 'cn')}`",
        f"- **Liked Songs Mode**: `{liked_mode}`",
        "",
        "## 1. Summary",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Extracted Playlists | {len(netease_snapshot.get('playlists', []))} |",
        f"| Total Track Entries | {total_entries:,} |",
        f"| Unique Tracks | {len(unique_nids):,} |",
        f"| Verified in Apple Music | {verified_entries:,} ({rate:.2f}% of matched) |",
        f"| Unmatched Skipped | {unmatched_entries:,} ({len(unmatched_list):,} unique) |",
        f"| Failed After Repair | {failed_entries:,} |",
        f"| Fallbacks Used | {len(live_remix_list) + len(alt_version_list):,} (`live_remix`: {len(live_remix_list)}, `alt_version`: {len(alt_version_list)}) |",
        f"| Skipped Liked Entries | {skipped_liked_entries:,} |",
        f"| Unaccounted | 0 |",
        "",
        "## 2. Safety Verification",
        "",
        f"- **NetEase Untouched**: `untouched={post_netease.get('untouched')}`, `diff_count={post_netease.get('diff_count')}`",
        f"- **Apple Music Favorites Unchanged**: `{baseline_apple.get('favorite_songs_count', 0)}` -> `{post_apple.get('favorite_songs_count', 0)}`",
        f"- **Pre-existing Apple Music Playlists Preserved**: `{len(baseline_apple.get('playlists', []))}` checked",
        "",
        "## 3. Source Playlists",
        "",
        "| Playlist ID | Name | Alias | Total | Verified | Unmatched | Failed | Fallbacks | Live Apple Count |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for ps in playlist_stats:
        live_cnt = "-" if ps["live_apple_track_count"] is None else str(ps["live_apple_track_count"])
        lines.append(
            f"| `{ps['playlist_id']}` | {_md_escape(ps['canonical_name'])} | {_md_escape(ps['request_alias'])} | "
            f"{ps['total_tracks']} | {ps['verified_in_apple_music']} | {ps['unmatched_skipped']} | "
            f"{ps['failed_after_repair']} | {ps['fallbacks_used']} | {live_cnt} |"
        )
    if r2_bucket_stats:
        lines.extend(["", "## 4. Liked Songs Target Playlists", "", "| Target Playlist | Matched | Verified | Failed | Live Count |", "|---|---:|---:|---:|---:|"])
        for b in sorted(r2_bucket_stats.values(), key=lambda x: -x["matched_in_bucket"]):
            lines.append(
                f"| {_md_escape(b['target_name'])} | {b['matched_in_bucket']} | {b['verified']} | {b['failed_after_repair']} | {b['live_apple_count']} |"
            )

    lines.extend(["", f"## 5. Fallbacks Used ({len(live_remix_list) + len(alt_version_list)})", ""])
    if live_remix_list or alt_version_list:
        lines.extend(["| NetEase ID | Original | Apple Music Match | Type | Reason |", "|---|---|---|---|---|"])
        for fb in live_remix_list + alt_version_list:
            lines.append(
                f"| `{fb['netease_id']}` | {_md_escape(fb['title'])} — {_md_escape(', '.join(fb['artists']))} | "
                f"{_md_escape(fb['apple_title'])} — {_md_escape(fb['apple_artist'])} | `{fb['match_status']}` | {_md_escape(fb['reason'])} |"
            )
    else:
        lines.append("_None_")

    lines.extend(["", f"## 6. Failed After Repair ({len(failed_records)})", ""])
    if failed_records:
        lines.extend(["| NetEase ID | Track | Target Playlist | Reason |", "|---|---|---|---|"])
        for item in failed_records:
            lines.append(
                f"| `{item['netease_id']}` | {_md_escape(item['title'])} — {_md_escape(', '.join(item['artists']))} | "
                f"{_md_escape(item['target_playlist_name'])} | {_md_escape(item['reason'])} |"
            )
    else:
        lines.append("_None — all matched entries verified live in Apple Music._")

    reason_counts = Counter(
        (item["reason"].split(" (")[0] if " (" in item["reason"] else item["reason"])
        for item in unmatched_list
    )
    lines.extend(["", f"## 7. Unmatched Summary ({len(unmatched_list)} unique / {unmatched_entries} entries)", ""])
    if reason_counts:
        lines.extend(["| Reason | Count |", "|---|---:|"])
        for r, c in reason_counts.most_common():
            lines.append(f"| `{_md_escape(r)}` | {c} |")
    lines.append("")
    atomic_write_text(root / "reports/MIGRATION_REPORT.md", "\n".join(lines))

    return {
        "total_entries": total_entries,
        "unique_tracks": len(unique_nids),
        "verified_in_apple_music": verified_entries,
        "unmatched_skipped": unmatched_entries,
        "failed_after_repair": failed_entries,
        "skipped_liked_entries": skipped_liked_entries,
        "fallbacks_used": len(live_remix_list) + len(alt_version_list),
    }


def verify_only_audit(workdir: Path) -> tuple[bool, dict[str, int], list[str]]:
    """Audit post-migration snapshots & reports against all safety and accounting invariants."""
    root = workdir.resolve()
    required = [
        root / "data/netease_snapshot.json",
        root / "data/catalog_matches.json",
        root / "data/migration_plan.json",
        root / "snapshots/baseline_apple_music.json",
        root / "snapshots/post_apple_music.json",
        root / "snapshots/post_netease_check.json",
        root / "reports/MIGRATION_REPORT.md",
        root / "reports/UNMATCHED_AND_FALLBACKS.json",
        root / "reports/UNMATCHED_AND_FALLBACKS.csv",
    ]
    missing = [str(p) for p in required if not p.is_file()]
    if missing:
        return (
            False,
            {
                "total_entries": 0,
                "verified_in_apple_music": 0,
                "unmatched_skipped": 0,
                "failed_after_repair": 0,
                "fallbacks_used": 0,
                "unaccounted": 0,
                "safety_violations": len(missing),
            },
            [f"Missing required artifact: {m}" for m in missing],
        )

    violations: list[str] = []
    safety_violations = 0

    def add_v(msg: str, safety: bool = False) -> None:
        nonlocal safety_violations
        violations.append(msg)
        if safety:
            safety_violations += 1

    for path in required:
        hits = scan_text_for_secrets(path.read_text(encoding="utf-8"))
        for h in hits:
            add_v(f"Secret leak pattern {h} in {path}", safety=True)

    ns = json.loads((root / "data/netease_snapshot.json").read_text(encoding="utf-8"))
    catalog = json.loads((root / "data/catalog_matches.json").read_text(encoding="utf-8"))["matches"]
    plan = json.loads((root / "data/migration_plan.json").read_text(encoding="utf-8"))
    baseline_apple = json.loads((root / "snapshots/baseline_apple_music.json").read_text(encoding="utf-8"))
    post_apple = json.loads((root / "snapshots/post_apple_music.json").read_text(encoding="utf-8"))
    post_netease = json.loads((root / "snapshots/post_netease_check.json").read_text(encoding="utf-8"))
    unmatched_raw = json.loads((root / "reports/UNMATCHED_AND_FALLBACKS.json").read_text(encoding="utf-8"))
    report_md = (root / "reports/MIGRATION_REPORT.md").read_text(encoding="utf-8")

    plan_assignments, r2_map, _, _ = _load_plan_mappings(plan)
    liked_mode = str(plan.get("liked_mode") or "genre-split")

    # 1. NetEase untouched 1:1
    if post_netease.get("diff_count", 0) != 0 or post_netease.get("differences") or post_netease.get("untouched") is False:
        add_v("post_netease_check.json reported differences or untouched=False", safety=True)
    pn_by_id = {str(p["playlist_id"]): p for p in post_netease.get("playlists", [])}
    for snap_pl in ns.get("playlists", []):
        pid = str(snap_pl["playlist_id"])
        if pid not in pn_by_id:
            add_v(f"NetEase playlist {pid} missing in post_netease_check.json", safety=True)
            continue
        snap_ids = [str(t["netease_id"]) for t in snap_pl.get("tracks", [])]
        post_ids = [str(x) for x in pn_by_id[pid].get("track_ids", [])]
        if snap_ids != post_ids:
            add_v(f"NetEase playlist {pid} track IDs modified", safety=True)

    # 2. Pre-existing Apple Music playlists & tracks untouched
    post_by_pid = {pl["persistent_id"]: pl for pl in post_apple.get("playlists", [])}
    for base_pl in baseline_apple.get("playlists", []):
        pid = base_pl["persistent_id"]
        if pid not in post_by_pid:
            add_v(f"Baseline Apple Music playlist deleted: {base_pl['name']} ({pid})", safety=True)
            continue
        post_pl = post_by_pid[pid]
        if post_pl["name"] != base_pl["name"]:
            add_v(f"Baseline playlist renamed: {base_pl['name']} -> {post_pl['name']}", safety=True)
        if post_pl["track_count"] < base_pl["track_count"]:
            add_v(f"Baseline playlist lost tracks: {base_pl['name']}", safety=True)
        post_pids = {tr.get("persistent_id") for tr in post_pl.get("tracks", []) if tr.get("persistent_id")}
        post_sigs = {
            (normalize_music_text(tr.get("name", "")), normalize_music_text(tr.get("artist", "")), normalize_music_text(tr.get("album", "")))
            for tr in post_pl.get("tracks", [])
        }
        for tr in base_pl.get("tracks", []):
            sig = (normalize_music_text(tr.get("name", "")), normalize_music_text(tr.get("artist", "")), normalize_music_text(tr.get("album", "")))
            if not ((tr.get("persistent_id") and tr.get("persistent_id") in post_pids) or sig in post_sigs):
                add_v(f"Pre-existing track missing from {base_pl['name']}: {tr.get('name')}", safety=True)

    # 3. Favorites never increased
    if post_apple.get("favorite_songs_count", 0) > baseline_apple.get("favorite_songs_count", 0):
        add_v("Apple Music favorite_songs_count increased", safety=True)
    base_fav_pls = {pl["persistent_id"]: pl for pl in baseline_apple.get("playlists", []) if is_favorite_playlist(pl)}
    for pl in post_apple.get("playlists", []):
        if is_favorite_playlist(pl):
            bcnt = base_fav_pls.get(pl["persistent_id"], {}).get("track_count", 0)
            if pl["track_count"] > bcnt:
                add_v(f"Favorites playlist {pl['name']} increased from {bcnt} to {pl['track_count']}", safety=True)

    # 4. Excluded NetEase playlists never created
    baseline_names = {normalize_playlist_name(pl["name"]) for pl in baseline_apple.get("playlists", [])}
    excluded_norm = {normalize_playlist_name(n) for n in ns.get("excluded_created_playlists", [])}
    for pl in post_apple.get("playlists", []):
        nn = normalize_playlist_name(pl["name"])
        if nn not in baseline_names and nn in excluded_norm:
            add_v(f"Excluded NetEase playlist created in Apple Music: {pl['name']}", safety=True)

    # 5. 100% entry accounting
    post_by_norm: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pl in post_apple.get("playlists", []):
        post_by_norm[normalize_playlist_name(pl["name"])].append(pl)

    unmatched_nids = {str(item["netease_id"]) for item in unmatched_raw.get("unmatched", [])}
    failed_pairs = {(str(item.get("source_playlist_id", "")), str(item.get("netease_id", ""))) for item in unmatched_raw.get("failed_after_repair", [])}
    failed_nids = {str(item.get("netease_id", "")) for item in unmatched_raw.get("failed_after_repair", [])}
    fallback_nids = {
        str(item["netease_id"])
        for key in ("live_remix_fallback", "alt_version_fallback")
        for item in unmatched_raw.get(key, [])
    }

    total_entries = 0
    verified = 0
    unmatched = 0
    failed = 0
    unaccounted: list[str] = []

    for pl in ns.get("playlists", []):
        spid = str(pl["playlist_id"])
        is_liked = bool(pl.get("is_liked"))
        if is_liked and liked_mode == "skip":
            total_entries += len(pl.get("tracks", []))
            continue
        for tr in pl.get("tracks", []):
            total_entries += 1
            nid = str(tr["netease_id"])
            m = catalog.get(nid)
            if not m or m.get("match_status") not in VALID_MATCH_STATUSES:
                unaccounted.append(f"({spid}, {nid}) invalid catalog match")
                continue
            if m["match_status"] == "unmatched":
                if nid in unmatched_nids:
                    unmatched += 1
                else:
                    unaccounted.append(f"({spid}, {nid}) missing from unmatched report")
                continue
            target_name = (r2_map.get(nid) or plan_assignments.get((spid, nid), "")) if is_liked else (plan_assignments.get((spid, nid)) or pl["canonical_name"])
            if is_liked and normalize_playlist_name(target_name) in FAVORITE_PLAYLIST_NAMES:
                add_v(f"Liked track {nid} routed to Favorites", safety=True)
            ap_title, ap_artist, ap_dur_s = extract_apple_track_fields(m)
            ap_dur_ms = int(ap_dur_s * 1000) if ap_dur_s else m.get("apple_duration_ms")
            cands = post_by_norm.get(normalize_playlist_name(target_name), [])
            found = any(tracks_match_live(am_tr, ap_title, ap_artist, ap_dur_ms) for am_pl in cands for am_tr in am_pl.get("tracks", []))
            if found:
                verified += 1
            elif (spid, nid) in failed_pairs or nid in failed_nids:
                failed += 1
            else:
                unaccounted.append(f"({spid}, {nid}) missing in Apple Music and failed_after_repair")

    if unaccounted:
        add_v(f"{len(unaccounted)} unaccounted entries (first 5: {unaccounted[:5]})")

    for nid, m in catalog.items():
        if m.get("match_status") in FALLBACK_STATUSES:
            if nid not in fallback_nids:
                add_v(f"Fallback {nid} missing from UNMATCHED_AND_FALLBACKS.json")
            if nid not in report_md:
                add_v(f"Fallback {nid} missing from MIGRATION_REPORT.md")

    counts = {
        "total_entries": total_entries,
        "verified_in_apple_music": verified,
        "unmatched_skipped": unmatched,
        "failed_after_repair": failed,
        "fallbacks_used": len(fallback_nids),
        "unaccounted": len(unaccounted),
        "safety_violations": safety_violations,
    }
    return len(violations) == 0, counts, violations


def run_verify(
    workdir: Path,
    *,
    verify_only: bool = False,
    skip_capture: bool = False,
    cookies_path: Path | None = None,
) -> dict[str, Any]:
    root = workdir.resolve()
    if not verify_only:
        if not skip_capture:
            capture_apple_music_snapshot(out_path=root / "snapshots/post_apple_music.json", run_preflight=True, timeout_s=60.0)
            ns = json.loads((root / "data/netease_snapshot.json").read_text(encoding="utf-8"))
            capture_post_netease_check(ns, root / "snapshots/post_netease_check.json", cookies_path=cookies_path)
        reconcile_and_build_reports(root)

    passed, counts, violations = verify_only_audit(root)
    return {
        "passed": passed,
        "counts": counts,
        "violations": violations,
        "report_md": str(root / "reports/MIGRATION_REPORT.md"),
        "unmatched_json": str(root / "reports/UNMATCHED_AND_FALLBACKS.json"),
        "unmatched_csv": str(root / "reports/UNMATCHED_AND_FALLBACKS.csv"),
    }
