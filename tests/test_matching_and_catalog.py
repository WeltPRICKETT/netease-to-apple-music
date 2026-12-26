"""Unit tests for shared text/duration matching and Apple Music catalog scoring."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ncm2am.catalog_search import (
    build_queries,
    evaluate_candidate,
    normalize_storefront,
    prefilter_candidate,
)
from ncm2am.matching import (
    parse_duration_str_ms,
    track_dedup_key,
    tracks_match_live,
)


def _song(
    *,
    song_id: str = "1001",
    name: str = "Sample Song",
    artist: str = "Sample Artist",
    album: str = "Sample Album",
    duration_ms: int = 210000,
    genres: list[str] | None = None,
    streamable: bool | None = True,
    has_play_params: bool = True,
    url: str = "https://music.apple.com/us/album/sample/9001?i=1001",
    composer: str = "",
) -> dict:
    attrs = {
        "name": name,
        "artistName": artist,
        "albumName": album,
        "durationInMillis": duration_ms,
        "genreNames": genres or ["Pop"],
        "url": url,
    }
    if composer:
        attrs["composerName"] = composer
    if streamable is not None:
        attrs["isStreamable"] = streamable
    if has_play_params:
        attrs["playParams"] = {"id": song_id, "kind": "song"}
    return {"id": song_id, "attributes": attrs}


class TestMatchingAndCatalog(unittest.TestCase):
    def test_storefront_validation(self) -> None:
        self.assertEqual(normalize_storefront("US"), "us")
        self.assertEqual(normalize_storefront(" cn "), "cn")
        with self.assertRaises(ValueError):
            normalize_storefront("invalid")

    def test_duration_aware_dedup_prevents_studio_vs_extended_live_collision(self) -> None:
        studio_key = track_dedup_key("Classic Ballad (Live)", "Singer A", 240_000)
        long_live_key = track_dedup_key("Classic Ballad (Live)", "Singer A", 521_280)
        self.assertNotEqual(studio_key, long_live_key)

        near_dup_a = track_dedup_key("Classic Ballad", "Singer A", 240_000)
        near_dup_b = track_dedup_key("Classic Ballad", "Singer A", 241_500)
        self.assertEqual(near_dup_a, near_dup_b)

    def test_live_track_matching_enforces_duration_consistency(self) -> None:
        live = {"name": "Song Alpha", "artist": "Artist One", "duration": 210.0}
        self.assertTrue(tracks_match_live(live, "Song Alpha", "Artist One", 213_000))
        self.assertFalse(tracks_match_live(live, "Song Alpha", "Artist One", 300_000))

    def test_parse_duration_str_ms(self) -> None:
        self.assertEqual(parse_duration_str_ms("3:45"), 225_000)
        self.assertEqual(parse_duration_str_ms("1:02:05"), 3_725_000)
        self.assertIsNone(parse_duration_str_ms("not a time"))

    def test_prefilter_rejects_karaoke_and_snippets(self) -> None:
        ne = {"title": "Blue Sky", "artists": ["Vocalist"], "album": "Debut", "duration_ms": 220_000}
        ok, reason = prefilter_candidate(ne, _song(name="Blue Sky (Karaoke Version)", duration_ms=220_000))
        self.assertFalse(ok)
        self.assertIn("anti_karaoke_keyword", reason)

        ok2, reason2 = prefilter_candidate(ne, _song(name="Blue Sky", duration_ms=30_000))
        self.assertFalse(ok2)
        self.assertIn("snippet_duration", reason2)

    def test_evaluate_candidate_three_tiers_and_homonym_guard(self) -> None:
        ne = {
            "netease_id": "1",
            "title": "First Love",
            "artists": ["宇多田光"],
            "album": "First Love",
            "duration_ms": 257_000,
            "trans_names": [],
            "aliases": [],
        }
        # Alias-group artist match -> Tier 1 exact_original
        res_t1 = evaluate_candidate(
            ne,
            _song(name="First Love", artist="Hikaru Utada", album="First Love", duration_ms=257_500),
            "q1_title_artist",
            "First Love 宇多田光",
        )
        self.assertEqual(res_t1["tier"], "exact_original")

        # Same artist Live edition -> Tier 2 live_remix_fallback
        res_t2 = evaluate_candidate(
            ne,
            _song(name="First Love (Live)", artist="Hikaru Utada", album="Tour", duration_ms=270_000),
            "q1_title_artist",
            "First Love 宇多田光",
        )
        self.assertEqual(res_t2["tier"], "live_remix_fallback")
        self.assertTrue(res_t2.get("fallback_reason"))

        # Generic short title with unrelated Western artist -> rejected by Anti-Homonym Guard
        ne_short = {
            "netease_id": "2",
            "title": "Time",
            "artists": ["Indie Creator"],
            "album": "Time",
            "duration_ms": 200_000,
            "trans_names": [],
            "aliases": [],
        }
        res_homonym = evaluate_candidate(
            ne_short,
            _song(name="Time", artist="Unrelated Band", album="Time", duration_ms=201_000),
            "q4_title_only",
            "Time",
        )
        self.assertEqual(res_homonym["tier"], "rejected")
        self.assertIn("homonym_guard", res_homonym["reason"])

    def test_build_queries_strips_subtitles_and_keeps_translations(self) -> None:
        qs = build_queries(
            {
                "title": "Moonlight (Original Mix)",
                "artists": ["Composer A"],
                "trans_names": ["月光"],
                "aliases": ["TV动画《Demo》ED1"],
            }
        )
        terms = [t for _, t in qs]
        self.assertEqual(terms[0], "Moonlight (Original Mix) Composer A")
        self.assertIn("Moonlight Composer A", terms)
        self.assertIn("月光 Composer A", terms)
        self.assertIn("Moonlight", terms)


if __name__ == "__main__":
    unittest.main()
