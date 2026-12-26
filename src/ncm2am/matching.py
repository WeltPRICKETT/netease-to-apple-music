"""Shared text normalization, duration parsing, and track equivalence helpers."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FAVORITE_PLAYLIST_NAMES: frozenset[str] = frozenset(
    {
        "喜爱歌曲",
        "喜愛歌曲",
        "favorite songs",
        "favorites",
        "favourites",
        "loved",
    }
)

SYSTEM_PROTECTED_PLAYLIST_NAMES: frozenset[str] = frozenset(
    {
        "音乐",
        "音樂",
        "music",
        "资料库",
        "資料庫",
        "library",
        *FAVORITE_PLAYLIST_NAMES,
    }
)

VALID_MATCH_STATUSES: frozenset[str] = frozenset(
    {
        "exact_original",
        "live_remix_fallback",
        "alt_version_fallback",
        "unmatched",
    }
)

FALLBACK_STATUSES: frozenset[str] = frozenset(
    {
        "live_remix_fallback",
        "alt_version_fallback",
    }
)

PLACEHOLDER_REASONS: frozenset[str] = frozenset(
    {"", "none", "null", "n/a", "na", "unknown", "tbd"}
)

SECRET_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bMUSIC_U\b"),
    re.compile(r"\b__csrf\b"),
    re.compile(r"(?i)\bset-cookie\b"),
    re.compile(r"(?i)cookie\s*:\s*[^\s\"']{12,}"),
)


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp ending in Z."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write pretty-printed UTF-8 JSON to disk."""
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    """Append a single crash-safe fsynced JSONL record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def normalize_playlist_name(name: str) -> str:
    """Normalize playlist names across full-width/ellipsis/tilde variants."""
    text = unicodedata.normalize("NFKC", name or "")
    text = text.replace("……", "...").replace("......", "...").replace("…", "...")
    text = text.replace("～", "~")
    return " ".join(text.strip().casefold().split())


def normalize_music_text(text: str) -> str:
    """Normalize track/artist/album text for cross-app comparisons."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.replace("\ufffc", " ")
    s = s.replace("’", "'").replace("‘", "'").replace("`", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = s.replace("‐", "-").replace("–", "-").replace("—", "-").replace("−", "-")
    s = s.replace("……", "...").replace("…", "...").replace("～", "~").replace("：", ":")
    return re.sub(r"\s+", " ", s).strip().casefold()


def normalize_sig_text(text: str) -> str:
    """Strip punctuation separators for loose signature comparisons."""
    s = normalize_music_text(text)
    s = re.sub(r"[&＆/,·•・\-—_~～:：;；!！?？.'\"`「」『』《》【】\[\]()（）]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def strip_punct(text: str) -> str:
    """Keep only word/CJK/Kana/Hangul characters."""
    s = normalize_music_text(text)
    return re.sub(r"[^\w\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", "", s)


def split_artist_tokens(artist: str) -> list[str]:
    return [t for t in re.split(r"[\s,&＆/·•・]+", normalize_music_text(artist)) if len(t) >= 2]


def duration_bucket_sec(duration_ms: int | float | None, tolerance_s: float = 10.0) -> int | None:
    """Coarse duration bucket so editions >10s apart are NOT spuriously deduped."""
    if not duration_ms or duration_ms <= 0:
        return None
    sec = float(duration_ms) / 1000.0
    return int(round(sec / tolerance_s))


def track_dedup_key(
    title: str,
    artist: str,
    duration_ms: int | float | None = None,
) -> tuple[str, str, int | None]:
    """Duration-aware dedup signature preventing studio vs long-live edition collisions."""
    return (normalize_sig_text(title), normalize_sig_text(artist), duration_bucket_sec(duration_ms))


def parse_duration_str_ms(text: str) -> int | None:
    """Parse mm:ss or hh:mm:ss string into milliseconds."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", text or "")
    if not m:
        return None
    if m.group(3) is not None:
        h, mn, sec = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return ((h * 3600) + (mn * 60) + sec) * 1000
    mn, sec = int(m.group(1)), int(m.group(2))
    return ((mn * 60) + sec) * 1000


def is_favorite_playlist(pl: dict[str, Any]) -> bool:
    """Return True if an Apple Music playlist represents native Favorite Songs."""
    sk = str(pl.get("special_kind") or "").strip().casefold()
    if sk in {"loved", "favorite", "favorites"}:
        return True
    return normalize_playlist_name(str(pl.get("name") or "")) in FAVORITE_PLAYLIST_NAMES


def is_protected_playlist_name(name: str, extra_protected: set[str] | None = None) -> bool:
    norm = normalize_playlist_name(name)
    if norm in {normalize_playlist_name(x) for x in SYSTEM_PROTECTED_PLAYLIST_NAMES}:
        return True
    if extra_protected:
        return norm in {normalize_playlist_name(x) for x in extra_protected}
    return False


def extract_apple_track_fields(match_obj: dict[str, Any]) -> tuple[str, str, float | None]:
    title = (
        match_obj.get("apple_title")
        or match_obj.get("matched_title")
        or match_obj.get("apple_name")
        or match_obj.get("name")
        or ""
    )
    artist = (
        match_obj.get("apple_artist")
        or match_obj.get("matched_artist")
        or match_obj.get("artist_name")
        or match_obj.get("artist")
        or ""
    )
    dur_ms = match_obj.get("apple_duration_ms") or match_obj.get("duration_ms")
    dur_sec: float | None = None
    if isinstance(dur_ms, (int, float)) and dur_ms > 0:
        dur_sec = float(dur_ms) / 1000.0
    else:
        raw_dur = match_obj.get("duration") or match_obj.get("apple_duration_sec")
        if isinstance(raw_dur, (int, float)) and raw_dur > 0:
            dur_sec = float(raw_dur)
    return str(title), str(artist), dur_sec


def tracks_match_live(
    live_track: dict[str, Any],
    apple_title: str,
    apple_artist: str,
    apple_duration_ms: int | float | None,
    duration_tolerance_s: float = 12.0,
) -> bool:
    """Canonical live Music.app track matching used across planner, executor, and verifier."""
    ln = normalize_music_text(str(live_track.get("name") or ""))
    la = normalize_music_text(str(live_track.get("artist") or ""))
    tn = normalize_music_text(apple_title)
    ta = normalize_music_text(apple_artist)

    title_ok = (ln == tn) or (bool(strip_punct(ln)) and strip_punct(ln) == strip_punct(tn))
    if not title_ok:
        return False

    artist_ok = (
        la == ta
        or (bool(ta) and ta in la)
        or (bool(la) and la in ta)
        or (bool(strip_punct(la)) and strip_punct(la) == strip_punct(ta))
    )
    if not artist_ok:
        la_toks = set(split_artist_tokens(la))
        ta_toks = set(split_artist_tokens(ta))
        if not (la_toks & ta_toks):
            return False

    live_dur = live_track.get("duration")
    if (
        isinstance(apple_duration_ms, (int, float))
        and apple_duration_ms > 0
        and isinstance(live_dur, (int, float))
        and live_dur > 0
    ):
        dur_diff_s = abs(float(live_dur) - float(apple_duration_ms) / 1000.0)
        if dur_diff_s > duration_tolerance_s:
            return False
    return True


def find_track_in_list(
    tracks: list[dict[str, Any]],
    apple_title: str,
    apple_artist: str,
    apple_duration_ms: int | float | None,
    duration_tolerance_s: float = 12.0,
) -> dict[str, Any] | None:
    for lt in tracks:
        if tracks_match_live(lt, apple_title, apple_artist, apple_duration_ms, duration_tolerance_s=duration_tolerance_s):
            return lt
    return None


def scan_text_for_secrets(text: str) -> list[str]:
    """Return any secret/cookie leak pattern names matched in text."""
    hits: list[str] = []
    for pat in SECRET_LEAK_PATTERNS:
        if pat.search(text):
            hits.append(pat.pattern)
    return hits
