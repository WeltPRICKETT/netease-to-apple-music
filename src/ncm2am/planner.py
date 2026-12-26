"""Build deduplicated, duration-consistent R1 (user playlists) + R2 (liked songs) migration plans."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .matching import (
    FAVORITE_PLAYLIST_NAMES,
    atomic_write_json,
    is_protected_playlist_name,
    normalize_playlist_name,
    track_dedup_key,
    utc_now_iso,
)

R2_CANTO_ARTISTS = {
    "张国荣", "張國榮", "leslie cheung", "梅艳芳", "梅艷芳", "anita mui",
    "陈慧娴", "陳慧嫻", "priscilla chan", "叶蒨文", "葉蒨文", "叶倩文", "sally yeh",
    "陈奕迅", "陳奕迅", "eason chan", "王菲", "faye wong", "张学友", "張學友",
    "黎明", "郭富城", "刘德华", "劉德華", "容祖儿", "容祖兒", "谢安琪", "吴雨霏",
    "黄凯芹", "李克勤", "谭咏麟", "徐小凤", "林忆莲", "林子祥", "许冠杰", "杨千嬅",
    "twins", "古巨基", "郑中基", "郑秀文", "卢巧音", "陈百强", "关淑怡", "草蜢",
    "beyond", "达明一派", "周慧敏", "甄妮", "罗文", "卢冠廷", "张敬轩", "gin lee",
}

R2_OST_ARTISTS = {
    "hoyo-mix", "hoyomix", "陈致逸", "yu-peng chen", "sān-z", "san-z",
    "梶浦由记", "梶浦由記", "yuki kajiura", "泽野弘之", "澤野弘之", "hiroyuki sawano",
    "久石让", "久石譲", "joe hisaishi", "神前暁", "神前晓", "satoru kosaki",
    "evan call", "深澤秀行", "深泽秀行", "髙見優", "高见优", "沢田完", "泽田完",
    "黒石ひとみ", "黑石瞳", "三輪学", "三轮学", "松本文紀", "松本文纪",
    "monster siren", "塞壬唱片", "hans zimmer", "john williams", "ramin djawadi",
    "ludwig goransson", "thomas bergersen", "two steps from hell", "kevin penkin",
    "yoko shimomura", "nobuo uematsu", "keiichi okabe", "yasunori mitsuda",
    "川井憲次", "川井宪次", "菅野よう子", "菅野洋子", "yoko kanno", "鷺巣詩郎",
    "tan dun", "谭盾", "howard shore", "alexandre desplat", "yann tiersen",
}

R2_CLASSICAL_INSTR_ARTISTS = {
    "herbert von karajan", "卡拉扬", "赫伯特·冯·卡拉扬", "berliner philharmoniker",
    "柏林爱乐乐团", "wiener philharmoniker", "维也纳爱乐乐团", "london symphony orchestra",
    "伦敦交响乐团", "max richter", "secret garden", "神秘园", "lindsey stirling",
    "小瀬村晶", "akira kosemura", "haruka nakamura", "ludovico einaudi", "yiruma",
    "olafur arnalds", "nils frahm", "ryuichi sakamoto", "坂本龙一", "lang lang", "郎朗",
    "yo-yo ma", "马友友", "anne-sophie mutter", "hilary hahn", "seiji ozawa", "小泽征尔",
    "claudio abbado", "martha argerich", "glenn gould", "vladimir horowitz",
    "krystian zimerman", "andrea bocelli", "sarah brightman", "bandari", "班得瑞",
}

R2_FRENCH_ARTISTS = {
    "joyce jonathan", "les frangines", "l'impératrice", "laurie darmon",
    "pomme", "angèle", "angele", "stromae", "indila", "zaz", "louane",
    "clara luciani", "juliette armanet", "vendredi sur mer", "videoclub",
    "carla bruni", "françoise hardy", "francoise hardy", "serge gainsbourg",
    "edith piaf", "édith piaf", "charles aznavour", "jacques brel", "mylène farmer",
    "vanessa paradis", "céline dion", "celine dion", "lara fabian", "garou",
    "jean-jacques goldman", "alizée", "christine and the queens", "polo & pan",
}

FRENCH_STOPWORDS = {
    "je", "tu", "il", "elle", "nous", "vous", "ils", "elles", "mon", "ma", "mes",
    "ton", "ta", "tes", "son", "sa", "ses", "le", "la", "les", "un", "une", "des",
    "du", "de", "dans", "pour", "avec", "sans", "sur", "sous", "chez", "vers",
    "tout", "tous", "rien", "jamais", "toujours", "demain", "encore", "besoin",
    "voyage", "gens", "courir", "coeur", "cœur", "amour", "nuit", "jour", "temps",
    "monde", "vie", "plus", "moi", "toi", "qui", "que", "quoi", "comme", "mais",
    "pas", "est", "sont", "suis", "fait", "faire", "veux", "peux",
}

FRENCH_DIACRITICS = set("éèêëàâäîïôöùûüçœæ")


def has_kana(text: str) -> bool:
    return any(0x3040 <= ord(c) <= 0x30FF or 0x31F0 <= ord(c) <= 0x31FF for c in text)


def has_hangul(text: str) -> bool:
    return any(0xAC00 <= ord(c) <= 0xD7AF or 0x1100 <= ord(c) <= 0x11FF for c in text)


def has_cjk(text: str) -> bool:
    return any(0x4E00 <= ord(c) <= 0x9FFF or 0x3400 <= ord(c) <= 0x4DBF for c in text)


def is_french_text(text: str) -> bool:
    low = text.lower()
    if any(ch in FRENCH_DIACRITICS for ch in low):
        return True
    tokens = set(re.findall(r"[a-zàâäéèêëîïôöùûüçœ']+", low))
    hits = tokens & FRENCH_STOPWORDS
    return len(hits) >= 2 or (len(hits) >= 1 and ("'" in low or "’" in low))


def classify_r2_genre(
    match_rec: dict[str, Any],
    ne_track: dict[str, Any],
    *,
    prefix: str = "我喜欢的｜",
) -> str:
    """Assign a matched Liked track to one primary balanced theme/genre playlist."""
    genres_raw = match_rec.get("apple_genre_names") or []
    primary_genre = genres_raw[0].lower() if genres_raw else ""
    genres = {g.lower() for g in genres_raw}
    genre_str = " ".join(genres)

    ap_title = str(match_rec.get("apple_title") or "")
    ap_artist = str(match_rec.get("apple_artist") or "")
    ap_album = str(match_rec.get("apple_album") or "")
    ne_title = str(ne_track.get("title") or "")
    ne_artists = [str(a) for a in (ne_track.get("artists") or [])]
    ne_album = str(ne_track.get("album") or "")
    alia_str = " ".join(ne_track.get("aliases") or [])

    all_text = f"{ap_title} {ap_artist} {ap_album} {ne_title} {' '.join(ne_artists)} {ne_album}"
    low_artists = {a.lower().strip() for a in ne_artists} | {ap_artist.lower().strip()}
    ap_artist_low = ap_artist.lower()

    def artist_in(bag: set[str]) -> bool:
        for a in low_artists:
            if a in bag:
                return True
        for b in bag:
            if len(b) >= 4 and (b in ap_artist_low or any(b in na.lower() for na in ne_artists)):
                return True
        return False

    if (
        any(k in genre_str for k in ("古典", "classical", "器乐", "轻音乐", "easy listening", "new age", "新世纪"))
        or artist_in(R2_CLASSICAL_INSTR_ARTISTS)
        or any(k in all_text.lower() for k in ("op.", "bwv", "symphony", "concerto", "sonata", "nocturne", "钢琴曲", "纯音乐", "instrumental"))
    ):
        if not artist_in(R2_OST_ARTISTS):
            return f"{prefix}古典与纯音乐 Classical & Instrumental"

    if (
        any(k in genre_str for k in ("原声", "soundtrack", "影视", "音乐剧", "stage & screen"))
        or artist_in(R2_OST_ARTISTS)
        or any(
            k in f"{ap_album} {ne_album} {alia_str} {ne_title}".lower()
            for k in (
                "original soundtrack", "ost", "原声", "原神", "崩坏", "绝区零", "明日方舟",
                "游戏", "电影《", "tv动画", "动画", "剧场版", "musical", "歌剧", "opéra",
                "テーマ", "ed1", "ed2", "op1", "op2",
            )
        )
    ):
        if "动画" in genre_str and not any(k in f"{ap_album} {ne_album}".lower() for k in ("soundtrack", "原声", "ost", "score")):
            return f"{prefix}日语流行与ACG J-Pop & Anime"
        return f"{prefix}影视游戏原声 OST & Score"

    if (
        any(k in genre_str for k in ("法国", "french", "chanson", "香颂"))
        or artist_in(R2_FRENCH_ARTISTS)
        or is_french_text(f"{ne_title} {ap_title} {ne_album} {ap_album}")
    ):
        return f"{prefix}法语香颂与欧陆 Chanson & European"

    if any(k in primary_genre for k in ("爵士", "jazz", "蓝调", "blues")) or (
        any(k in genre_str for k in ("爵士", "jazz", "蓝调", "blues")) and "流行" not in primary_genre and "pop" not in primary_genre
    ):
        return f"{prefix}爵士与蓝调 Jazz & Blues"

    if any(k in primary_genre for k in ("电子", "electronic", "dance", "舞曲", "house", "techno", "trance")) or (
        any(k in genre_str for k in ("电子", "electronic", "dance", "舞曲", "house", "techno", "trance"))
        and "流行" not in primary_genre and "pop" not in primary_genre
    ):
        return f"{prefix}电子 Electronic"

    if any(k in primary_genre for k in ("嘻哈", "说唱", "hip-hop", "hip hop", "rap", "r&b", "灵魂乐", "soul", "funk")):
        return f"{prefix}说唱与R&B Hip-Hop & R&B"

    if "k-pop" in genre_str or "韩语" in genre_str or has_hangul(all_text):
        return f"{prefix}韩语流行 K-Pop"

    if (
        any(k in genre_str for k in ("j-pop", "日本", "动画", "anime", "歌谣曲", "演歌"))
        or has_kana(all_text)
    ):
        return f"{prefix}日语流行与ACG J-Pop & Anime"

    if "粤语" in genre_str or "cantopop" in genre_str or artist_in(R2_CANTO_ARTISTS):
        return f"{prefix}粤语流行 Cantopop"

    if any(k in genre_str for k in ("欧洲", "拉丁", "latin", "巴西")):
        return f"{prefix}法语香颂与欧陆 Chanson & European"

    if (
        any(k in genre_str for k in ("国语流行", "华语", "中国", "mandopop"))
        or (has_cjk(f"{ne_title} {ap_title} {' '.join(ne_artists)}") and not has_kana(all_text) and not has_hangul(all_text))
    ):
        return f"{prefix}华语流行 Mandopop"

    if any(k in genre_str for k in ("摇滚", "rock", "民谣", "folk", "punk", "metal", "金属", "乡村", "country", "singer/songwriter", "唱作人")):
        return f"{prefix}摇滚与民谣 Rock & Folk"

    return f"{prefix}欧美流行与独立 Western Pop & Indie"


def build_migration_plan(
    snapshot_path: Path,
    baseline_path: Path,
    matches_path: Path,
    out_path: Path,
    *,
    liked_mode: str = "genre-split",
    liked_playlist_name: str = "网易云我喜欢的音乐",
    liked_genre_prefix: str = "我喜欢的｜",
    protected_playlists: list[str] | None = None,
) -> dict[str, Any]:
    """Build a 100%-accounted, duration-consistent migration plan.

    liked_mode:
      - "genre-split": split Liked Songs into balanced theme/genre playlists (never Apple Music Favorites)
      - "single": route all matched Liked Songs into `liked_playlist_name` (never Apple Music Favorites)
      - "skip": skip Liked Songs playlist even if present in snapshot
    """
    if liked_mode not in {"genre-split", "single", "skip"}:
        raise ValueError(f"Unsupported liked_mode={liked_mode!r}; choose genre-split, single, or skip")

    extra_protected = {p.strip() for p in (protected_playlists or []) if p.strip()}
    if liked_mode == "single" and is_protected_playlist_name(liked_playlist_name, extra_protected):
        raise ValueError(f"liked_playlist_name {liked_playlist_name!r} targets a protected/Favorite playlist")

    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {"playlists": []}
    catalog = json.loads(matches_path.read_text(encoding="utf-8"))
    matches_by_id: dict[str, dict[str, Any]] = catalog["matches"]

    baseline_by_norm: dict[str, dict[str, Any]] = {}
    for bpl in baseline.get("playlists", []):
        norm = normalize_playlist_name(bpl.get("name", ""))
        if norm and norm not in baseline_by_norm:
            baseline_by_norm[norm] = bpl

    def baseline_keys_for(bpl: dict[str, Any] | None) -> set[tuple[str, str, int | None]]:
        if not bpl:
            return set()
        out: set[tuple[str, str, int | None]] = set()
        for t in bpl.get("tracks", []):
            dur_s = t.get("duration")
            dur_ms = int(float(dur_s) * 1000) if isinstance(dur_s, (int, float)) and dur_s > 0 else None
            out.add(track_dedup_key(str(t.get("name") or ""), str(t.get("artist") or ""), dur_ms))
        return out

    planned_playlists: list[dict[str, Any]] = []
    unmatched_entries: list[dict[str, Any]] = []
    skipped_liked_entries = 0

    # --- R1: User-created playlists (non-liked) ---
    for pl in snapshot.get("playlists", []):
        if pl.get("is_liked"):
            continue
        cname = str(pl["canonical_name"])
        alias = str(pl.get("request_alias") or cname)
        target_name = cname
        if is_protected_playlist_name(target_name, extra_protected):
            target_name = f"NetEase - {cname}"

        matched_bpl = baseline_by_norm.get(normalize_playlist_name(target_name)) or baseline_by_norm.get(
            normalize_playlist_name(alias)
        )
        seen_cids: set[str] = set()
        seen_keys: set[tuple[str, str, int | None]] = baseline_keys_for(matched_bpl)
        tracks_to_add: list[dict[str, Any]] = []
        deduped_entries: list[dict[str, Any]] = []

        for t in pl.get("tracks", []):
            nid = str(t["netease_id"])
            m = matches_by_id.get(nid)
            if not m or m.get("match_status") == "unmatched":
                unmatched_entries.append(
                    {
                        "role": "r1",
                        "source_playlist_id": str(pl["playlist_id"]),
                        "source_playlist_name": cname,
                        "source_request_alias": alias,
                        "netease_id": nid,
                        "title": t["title"],
                        "artists": t["artists"],
                        "album": t["album"],
                        "unmatched_reason": (m or {}).get("unmatched_reason") or "missing_from_catalog_matches",
                        "top_rejected_candidate": (m or {}).get("top_rejected_candidate"),
                    }
                )
                continue

            cid = str(m["apple_catalog_id"])
            key = track_dedup_key(m["apple_title"], m["apple_artist"], m.get("apple_duration_ms"))
            if cid in seen_cids or key in seen_keys:
                deduped_entries.append(
                    {
                        "netease_id": nid,
                        "apple_catalog_id": cid,
                        "apple_title": m["apple_title"],
                        "apple_artist": m["apple_artist"],
                        "apple_duration_ms": m.get("apple_duration_ms"),
                        "dedup_reason": "already_in_baseline_or_same_edition_duplicate",
                    }
                )
                continue

            seen_cids.add(cid)
            seen_keys.add(key)
            tracks_to_add.append(
                {
                    "netease_id": nid,
                    "netease_title": t["title"],
                    "netease_artists": t["artists"],
                    "match_status": m["match_status"],
                    "apple_catalog_id": cid,
                    "apple_album_id": m["apple_album_id"],
                    "apple_title": m["apple_title"],
                    "apple_artist": m["apple_artist"],
                    "apple_album": m["apple_album"],
                    "apple_duration_ms": m["apple_duration_ms"],
                    "apple_genre_names": m["apple_genre_names"],
                    "apple_url": m["apple_url"],
                    "fallback_reason": m.get("fallback_reason"),
                }
            )

        planned_playlists.append(
            {
                "role": "r1",
                "target_name": target_name,
                "request_alias": alias,
                "source_playlist_id": str(pl["playlist_id"]),
                "existing_playlist_persistent_id": matched_bpl["persistent_id"] if matched_bpl else None,
                "baseline_track_count": matched_bpl["track_count"] if matched_bpl else 0,
                "planned_track_count": len(tracks_to_add),
                "deduped_count": len(deduped_entries),
                "tracks": tracks_to_add,
                "deduped_entries": deduped_entries,
            }
        )

    # --- R2: Liked Songs (NEVER routed to Apple Music Favorite Songs) ---
    liked_pl = next((p for p in snapshot.get("playlists", []) if p.get("is_liked")), None)
    r2_bucket_counts: dict[str, int] = {}

    if liked_pl is not None:
        if liked_mode == "skip":
            skipped_liked_entries = len(liked_pl.get("tracks", []))
        else:
            r2_buckets_raw: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
            for t in liked_pl.get("tracks", []):
                nid = str(t["netease_id"])
                m = matches_by_id.get(nid)
                if not m or m.get("match_status") == "unmatched":
                    unmatched_entries.append(
                        {
                            "role": "r2",
                            "source_playlist_id": str(liked_pl["playlist_id"]),
                            "source_playlist_name": liked_pl["canonical_name"],
                            "source_request_alias": liked_pl.get("request_alias", liked_pl["canonical_name"]),
                            "netease_id": nid,
                            "title": t["title"],
                            "artists": t["artists"],
                            "album": t["album"],
                            "unmatched_reason": (m or {}).get("unmatched_reason") or "missing_from_catalog_matches",
                            "top_rejected_candidate": (m or {}).get("top_rejected_candidate"),
                        }
                    )
                    continue

                if liked_mode == "single":
                    bucket_name = liked_playlist_name
                else:
                    bucket_name = classify_r2_genre(m, t, prefix=liked_genre_prefix)

                if normalize_playlist_name(bucket_name) in FAVORITE_PLAYLIST_NAMES:
                    raise AssertionError(f"SAFETY REFUSAL: Forbidden R2 target {bucket_name!r}")
                r2_buckets_raw.setdefault(bucket_name, []).append((t, m))

            if liked_mode == "genre-split":
                tiny_merges = {
                    f"{liked_genre_prefix}爵士与蓝调 Jazz & Blues": f"{liked_genre_prefix}欧美流行与独立 Western Pop & Indie",
                    f"{liked_genre_prefix}说唱与R&B Hip-Hop & R&B": f"{liked_genre_prefix}欧美流行与独立 Western Pop & Indie",
                    f"{liked_genre_prefix}电子 Electronic": f"{liked_genre_prefix}欧美流行与独立 Western Pop & Indie",
                    f"{liked_genre_prefix}韩语流行 K-Pop": f"{liked_genre_prefix}日语流行与ACG J-Pop & Anime",
                }
                for bname in list(r2_buckets_raw.keys()):
                    if len(r2_buckets_raw[bname]) < 8 and bname in tiny_merges:
                        target = tiny_merges[bname]
                        r2_buckets_raw.setdefault(target, []).extend(r2_buckets_raw.pop(bname))

            for bucket_name, pairs in sorted(r2_buckets_raw.items(), key=lambda kv: -len(kv[1])):
                matched_bpl = baseline_by_norm.get(normalize_playlist_name(bucket_name))
                seen_cids = set()
                seen_keys = baseline_keys_for(matched_bpl)
                tracks_to_add = []
                deduped_entries = []

                for t, m in pairs:
                    nid = str(t["netease_id"])
                    cid = str(m["apple_catalog_id"])
                    key = track_dedup_key(m["apple_title"], m["apple_artist"], m.get("apple_duration_ms"))
                    if cid in seen_cids or key in seen_keys:
                        deduped_entries.append(
                            {
                                "netease_id": nid,
                                "apple_catalog_id": cid,
                                "apple_title": m["apple_title"],
                                "apple_artist": m["apple_artist"],
                                "apple_duration_ms": m.get("apple_duration_ms"),
                                "dedup_reason": "already_in_baseline_or_same_edition_duplicate",
                            }
                        )
                        continue
                    seen_cids.add(cid)
                    seen_keys.add(key)
                    tracks_to_add.append(
                        {
                            "netease_id": nid,
                            "netease_title": t["title"],
                            "netease_artists": t["artists"],
                            "match_status": m["match_status"],
                            "apple_catalog_id": cid,
                            "apple_album_id": m["apple_album_id"],
                            "apple_title": m["apple_title"],
                            "apple_artist": m["apple_artist"],
                            "apple_album": m["apple_album"],
                            "apple_duration_ms": m["apple_duration_ms"],
                            "apple_genre_names": m["apple_genre_names"],
                            "apple_url": m["apple_url"],
                            "fallback_reason": m.get("fallback_reason"),
                        }
                    )

                r2_bucket_counts[bucket_name] = len(tracks_to_add)
                planned_playlists.append(
                    {
                        "role": "r2",
                        "target_name": bucket_name,
                        "request_alias": bucket_name,
                        "source_playlist_id": str(liked_pl["playlist_id"]),
                        "existing_playlist_persistent_id": matched_bpl["persistent_id"] if matched_bpl else None,
                        "baseline_track_count": matched_bpl["track_count"] if matched_bpl else 0,
                        "planned_track_count": len(tracks_to_add),
                        "deduped_count": len(deduped_entries),
                        "tracks": tracks_to_add,
                        "deduped_entries": deduped_entries,
                    }
                )

    r1_pls = [p for p in planned_playlists if p["role"] == "r1"]
    r2_pls = [p for p in planned_playlists if p["role"] == "r2"]

    total_entries = sum(len(p.get("tracks", [])) for p in snapshot.get("playlists", []))
    r1_planned = sum(p["planned_track_count"] for p in r1_pls)
    r2_planned = sum(p["planned_track_count"] for p in r2_pls)
    r1_deduped = sum(p["deduped_count"] for p in r1_pls)
    r2_deduped = sum(p["deduped_count"] for p in r2_pls)
    accounted = r1_planned + r2_planned + r1_deduped + r2_deduped + len(unmatched_entries) + skipped_liked_entries
    assert accounted == total_entries, f"Accounting mismatch: {accounted} != {total_entries}"

    plan = {
        "generated_at": utc_now_iso(),
        "storefront": catalog.get("storefront", "cn"),
        "liked_mode": liked_mode,
        "protected_playlists": sorted(extra_protected),
        "summary": {
            "total_netease_entries": total_entries,
            "unique_netease_tracks": len(matches_by_id),
            "r1_playlist_count": len(r1_pls),
            "r2_playlist_count": len(r2_pls),
            "r1_planned_adds": r1_planned,
            "r2_planned_adds": r2_planned,
            "total_planned_adds": r1_planned + r2_planned,
            "r1_deduped_count": r1_deduped,
            "r2_deduped_count": r2_deduped,
            "unmatched_entries_count": len(unmatched_entries),
            "skipped_liked_entries": skipped_liked_entries,
            "accounted_entries": accounted,
            "r2_bucket_counts": r2_bucket_counts,
        },
        "playlists": planned_playlists,
        "unmatched_entries": unmatched_entries,
    }
    atomic_write_json(out_path, plan)
    return plan
