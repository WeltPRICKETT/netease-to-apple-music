"""Contract tests for planning, reconciliation, report generation, and safety invariants."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ncm2am.matching import atomic_write_json
from ncm2am.planner import build_migration_plan
from ncm2am.verify_report import reconcile_and_build_reports, verify_only_audit


def _build_synthetic_workspace(root: Path) -> None:
    ns = {
        "extracted_at": "2026-01-01T00:00:00Z",
        "user_id": "999999",
        "source": "synthetic_test",
        "excluded_created_playlists": ["Private Archive"],
        "playlists": [
            {
                "playlist_id": "100",
                "canonical_name": "Road Trip",
                "request_alias": "Road Trip",
                "is_liked": False,
                "privacy": 0,
                "expected_track_count": 3,
                "extracted_track_count": 3,
                "tracks": [
                    {"position": 0, "netease_id": "t1", "title": "Song One", "trans_names": [], "aliases": [], "artists": ["Artist A"], "album": "Alb 1", "duration_ms": 200_000, "fee": 0, "no_copyright": False},
                    {"position": 1, "netease_id": "t2", "title": "Song Two", "trans_names": [], "aliases": [], "artists": ["Artist B"], "album": "Alb 2", "duration_ms": 210_000, "fee": 0, "no_copyright": False},
                    {"position": 2, "netease_id": "t3", "title": "Missing Track", "trans_names": [], "aliases": [], "artists": ["Nobody"], "album": "None", "duration_ms": 180_000, "fee": 0, "no_copyright": True},
                ],
            },
            {
                "playlist_id": "200",
                "canonical_name": "Demo Liked Songs",
                "request_alias": "我喜欢的音乐",
                "is_liked": True,
                "privacy": 0,
                "expected_track_count": 2,
                "extracted_track_count": 2,
                "tracks": [
                    {"position": 0, "netease_id": "t4", "title": "Nocturne Op. 9", "trans_names": [], "aliases": [], "artists": ["Chopin"], "album": "Nocturnes", "duration_ms": 250_000, "fee": 0, "no_copyright": False},
                    {"position": 1, "netease_id": "t5", "title": "Song One (Extended Live)", "trans_names": [], "aliases": [], "artists": ["Artist A"], "album": "Live Tour", "duration_ms": 480_000, "fee": 0, "no_copyright": False},
                ],
            },
        ],
    }
    baseline = {
        "captured_at": "2026-01-01T00:00:01Z",
        "favorite_songs_count": 5,
        "favorite_playlist_count": 5,
        "playlists": [
            {"name": "Favorite Songs", "persistent_id": "FAV001", "special_kind": "loved", "track_count": 5, "tracks": []},
            {
                "name": "Existing Playlist",
                "persistent_id": "EX001",
                "special_kind": "none",
                "track_count": 1,
                "tracks": [{"persistent_id": "TR001", "database_id": 1, "name": "Keep Me", "artist": "Original", "album": "Keep", "duration": 190.0, "favorited": False}],
            },
        ],
    }
    matches = {
        "generated_at": "2026-01-01T00:00:02Z",
        "storefront": "us",
        "total_unique_tracks": 5,
        "summary": {"exact_original": 3, "live_remix_fallback": 1, "alt_version_fallback": 0, "unmatched": 1},
        "matches": {
            "t1": {
                "netease_id": "t1",
                "match_status": "exact_original",
                "apple_catalog_id": "am1",
                "apple_album_id": "alb1",
                "apple_title": "Song One",
                "apple_artist": "Artist A",
                "apple_album": "Alb 1",
                "apple_duration_ms": 200_000,
                "apple_genre_names": ["Pop"],
                "apple_url": "https://music.apple.com/us/album/alb1?i=am1",
                "fallback_reason": None,
                "unmatched_reason": None,
            },
            "t2": {
                "netease_id": "t2",
                "match_status": "live_remix_fallback",
                "apple_catalog_id": "am2",
                "apple_album_id": "alb2",
                "apple_title": "Song Two (Live)",
                "apple_artist": "Artist B",
                "apple_album": "Tour",
                "apple_duration_ms": 215_000,
                "apple_genre_names": ["Rock"],
                "apple_url": "https://music.apple.com/us/album/alb2?i=am2",
                "fallback_reason": "no_studio_original_available; matched_live_or_remix_by_same_artist (Artist B)",
                "unmatched_reason": None,
            },
            "t3": {
                "netease_id": "t3",
                "match_status": "unmatched",
                "apple_catalog_id": None,
                "apple_album_id": None,
                "apple_title": None,
                "apple_artist": None,
                "apple_album": None,
                "apple_duration_ms": None,
                "apple_genre_names": [],
                "apple_url": None,
                "fallback_reason": None,
                "unmatched_reason": "no_catalog_results_for_any_query",
            },
            "t4": {
                "netease_id": "t4",
                "match_status": "exact_original",
                "apple_catalog_id": "am4",
                "apple_album_id": "alb4",
                "apple_title": "Nocturne Op. 9",
                "apple_artist": "Chopin",
                "apple_album": "Nocturnes",
                "apple_duration_ms": 250_000,
                "apple_genre_names": ["Classical"],
                "apple_url": "https://music.apple.com/us/album/alb4?i=am4",
                "fallback_reason": None,
                "unmatched_reason": None,
            },
            "t5": {
                "netease_id": "t5",
                "match_status": "exact_original",
                "apple_catalog_id": "am5",
                "apple_album_id": "alb5",
                "apple_title": "Song One (Extended Live)",
                "apple_artist": "Artist A",
                "apple_album": "Live Tour",
                "apple_duration_ms": 480_000,
                "apple_genre_names": ["Pop"],
                "apple_url": "https://music.apple.com/us/album/alb5?i=am5",
                "fallback_reason": None,
                "unmatched_reason": None,
            },
        },
    }
    atomic_write_json(root / "data/netease_snapshot.json", ns)
    atomic_write_json(root / "snapshots/baseline_apple_music.json", baseline)
    atomic_write_json(root / "data/catalog_matches.json", matches)


class TestPlannerAndVerify(unittest.TestCase):
    def test_planner_modes_and_favorite_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_synthetic_workspace(root)

            # Single mode refuses Favorite Songs target
            with self.assertRaises(ValueError):
                build_migration_plan(
                    root / "data/netease_snapshot.json",
                    root / "snapshots/baseline_apple_music.json",
                    root / "data/catalog_matches.json",
                    root / "data/migration_plan.json",
                    liked_mode="single",
                    liked_playlist_name="Favorite Songs",
                )

            # Skip mode accounts for skipped liked tracks cleanly
            skip_plan = build_migration_plan(
                root / "data/netease_snapshot.json",
                root / "snapshots/baseline_apple_music.json",
                root / "data/catalog_matches.json",
                root / "data/migration_plan.json",
                liked_mode="skip",
            )
            self.assertEqual(skip_plan["summary"]["skipped_liked_entries"], 2)
            self.assertEqual(skip_plan["summary"]["accounted_entries"], 5)

    def test_full_reconcile_and_safety_violations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_synthetic_workspace(root)
            plan = build_migration_plan(
                root / "data/netease_snapshot.json",
                root / "snapshots/baseline_apple_music.json",
                root / "data/catalog_matches.json",
                root / "data/migration_plan.json",
                liked_mode="single",
                liked_playlist_name="Imported Liked",
            )
            self.assertEqual(plan["summary"]["total_planned_adds"], 4)

            post_apple = {
                "captured_at": "2026-01-01T00:10:00Z",
                "favorite_songs_count": 5,
                "favorite_playlist_count": 5,
                "playlists": [
                    {"name": "Favorite Songs", "persistent_id": "FAV001", "special_kind": "loved", "track_count": 5, "tracks": []},
                    {
                        "name": "Existing Playlist",
                        "persistent_id": "EX001",
                        "special_kind": "none",
                        "track_count": 1,
                        "tracks": [{"persistent_id": "TR001", "database_id": 1, "name": "Keep Me", "artist": "Original", "album": "Keep", "duration": 190.0, "favorited": False}],
                    },
                    {
                        "name": "Road Trip",
                        "persistent_id": "NEW001",
                        "special_kind": "none",
                        "track_count": 2,
                        "tracks": [
                            {"persistent_id": "P1", "database_id": 11, "name": "Song One", "artist": "Artist A", "album": "Alb 1", "duration": 200.5, "favorited": False},
                            {"persistent_id": "P2", "database_id": 12, "name": "Song Two (Live)", "artist": "Artist B", "album": "Tour", "duration": 214.0, "favorited": False},
                        ],
                    },
                    {
                        "name": "Imported Liked",
                        "persistent_id": "NEW002",
                        "special_kind": "none",
                        "track_count": 2,
                        "tracks": [
                            {"persistent_id": "P4", "database_id": 14, "name": "Nocturne Op. 9", "artist": "Chopin", "album": "Nocturnes", "duration": 250.0, "favorited": False},
                            {"persistent_id": "P5", "database_id": 15, "name": "Song One (Extended Live)", "artist": "Artist A", "album": "Live Tour", "duration": 480.0, "favorited": False},
                        ],
                    },
                ],
            }
            post_netease = {
                "checked_at": "2026-01-01T00:10:05Z",
                "user_id": "999999",
                "untouched": True,
                "diff_count": 0,
                "differences": [],
                "playlists": [
                    {"playlist_id": "100", "canonical_name": "Road Trip", "track_ids": ["t1", "t2", "t3"]},
                    {"playlist_id": "200", "canonical_name": "Demo Liked Songs", "track_ids": ["t4", "t5"]},
                ],
            }
            atomic_write_json(root / "snapshots/post_apple_music.json", post_apple)
            atomic_write_json(root / "snapshots/post_netease_check.json", post_netease)

            summary = reconcile_and_build_reports(root)
            self.assertEqual(summary["verified_in_apple_music"], 4)
            self.assertEqual(summary["unmatched_skipped"], 1)
            self.assertEqual(summary["failed_after_repair"], 0)
            self.assertEqual(summary["fallbacks_used"], 1)

            passed, counts, violations = verify_only_audit(root)
            self.assertTrue(passed, f"Expected audit pass, got violations: {violations}")
            self.assertEqual(counts["unaccounted"], 0)
            self.assertEqual(counts["safety_violations"], 0)

            # Mutate Favorites count -> MUST fail with safety violation
            bad_post = json.loads((root / "snapshots/post_apple_music.json").read_text(encoding="utf-8"))
            bad_post["favorite_songs_count"] = 6
            atomic_write_json(root / "snapshots/post_apple_music.json", bad_post)
            passed2, counts2, violations2 = verify_only_audit(root)
            self.assertFalse(passed2)
            self.assertGreater(counts2["safety_violations"], 0)
            self.assertTrue(any("favorite_songs_count" in v for v in violations2))

            # Restore Favorites, inject excluded playlist -> MUST fail with safety violation
            bad_post["favorite_songs_count"] = 5
            bad_post["playlists"].append({"name": "Private Archive", "persistent_id": "EXCL1", "special_kind": "none", "track_count": 0, "tracks": []})
            atomic_write_json(root / "snapshots/post_apple_music.json", bad_post)
            passed3, counts3, violations3 = verify_only_audit(root)
            self.assertFalse(passed3)
            self.assertTrue(any("Excluded NetEase playlist" in v for v in violations3))


if __name__ == "__main__":
    unittest.main()
