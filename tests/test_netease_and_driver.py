"""Unit tests for NetEase binarycookies parsing, playlist selection, and dual UI driver logic."""

from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ncm2am.netease import parse_binarycookies_bytes, select_target_playlists
from ncm2am.ui_driver import NativeAXMusicDriver, create_music_driver, to_music_url


def _make_synthetic_binarycookies(domain: str, name: str, value: str) -> bytes:
    """Build a minimal valid macOS binarycookies binary payload for unit testing."""
    path_bytes = b"/\x00"
    dom_bytes = domain.encode("utf-8") + b"\x00"
    name_bytes = name.encode("utf-8") + b"\x00"
    val_bytes = value.encode("utf-8") + b"\x00"

    header_len = 48
    url_off = header_len
    name_off = url_off + len(dom_bytes)
    path_off = name_off + len(name_bytes)
    val_off = path_off + len(path_bytes)
    body = dom_bytes + name_bytes + path_bytes + val_bytes
    csize = header_len + len(body)

    cookie_record = (
        struct.pack("<IIII", csize, 0, 0, 0)
        + struct.pack("<IIII", url_off, name_off, path_off, val_off)
        + b"\x00" * 16
        + body
    )
    # Page: 4-byte header + 4-byte num_cookies + 4-byte cookie offset + 4-byte end marker + cookie record
    cookie_offset = 16
    page = struct.pack("<IIII", 0x00000100, 1, cookie_offset, 0) + cookie_record
    return b"cook" + struct.pack(">II", 1, len(page)) + page


class TestNeteaseAndDriver(unittest.TestCase):
    def test_parse_binarycookies_extracts_163_cookie(self) -> None:
        raw = _make_synthetic_binarycookies(".music.163.com", "DEMO_TOKEN", "abc123")
        parsed = parse_binarycookies_bytes(raw)
        self.assertEqual(parsed, {"DEMO_TOKEN": "abc123"})

        with self.assertRaises(ValueError):
            parse_binarycookies_bytes(b"badheader")

    def test_select_target_playlists_filters_and_exclusions(self) -> None:
        playlists = [
            {"playlist_id": "1", "name": "Demo Liked", "is_liked": True, "is_created": True, "privacy": 0},
            {"playlist_id": "2", "name": "Jazz Mix", "is_liked": False, "is_created": True, "privacy": 0},
            {"playlist_id": "3", "name": "Secret List", "is_liked": False, "is_created": True, "privacy": 10},
            {"playlist_id": "4", "name": "Someone Else", "is_liked": False, "is_created": False, "privacy": 0},
        ]
        sel = select_target_playlists(playlists, all_created=True, include_liked=True, exclude_names=["Secret List"])
        self.assertEqual([p["playlist_id"] for p in sel], ["1", "2"])

        sel_by_name = select_target_playlists(playlists, playlist_names=["Jazz Mix"], include_liked=False)
        self.assertEqual([p["playlist_id"] for p in sel_by_name], ["2"])

        with self.assertRaises(ValueError):
            select_target_playlists(playlists, playlist_ids=["999"], include_liked=False)

    def test_to_music_url_multi_storefront(self) -> None:
        self.assertEqual(
            to_music_url("https://music.apple.com/us/album/demo/123?i=456", storefront="us"),
            "music://music.apple.com/us/album/demo/123?i=456",
        )
        self.assertEqual(
            to_music_url("", "123", "456", storefront="jp"),
            "music://music.apple.com/jp/album/123?i=456",
        )
        self.assertEqual(
            to_music_url("", None, "456", storefront="gb"),
            "music://music.apple.com/gb/song/456",
        )

    def test_driver_factory_and_protected_playlist_refusal(self) -> None:
        drv = create_music_driver("native", storefront="us", protected_playlists={"My Backup"})
        self.assertIsInstance(drv, NativeAXMusicDriver)
        self.assertEqual(drv.backend_name, "native")

        with self.assertRaises(RuntimeError):
            drv.add_open_track_to_playlist("Song", 200_000, "Favorite Songs")
        with self.assertRaises(RuntimeError):
            drv.add_open_track_to_playlist("Song", 200_000, "喜爱歌曲")
        with self.assertRaises(RuntimeError):
            drv.add_open_track_to_playlist("Song", 200_000, "My Backup")

    def test_classical_work_header_catalog_disambiguation(self) -> None:
        drv = NativeAXMusicDriver(storefront="us")
        row_529 = {"texts": ["II. Largo"], "duration_ms": 300_000, "track_num": 2, "work_header": "Trio Sonata in C Major, BWV 529"}
        row_530 = {"texts": ["II. Largo"], "duration_ms": 300_000, "track_num": 2, "work_header": "Trio Sonata in G Major, BWV 530"}
        sc_529 = drv._score_row_match(row_529, "Trio Sonata in C Major, BWV 529: II. Largo", 300_000)
        sc_530 = drv._score_row_match(row_530, "Trio Sonata in C Major, BWV 529: II. Largo", 300_000)
        self.assertGreater(sc_529, sc_530)


if __name__ == "__main__":
    unittest.main()
