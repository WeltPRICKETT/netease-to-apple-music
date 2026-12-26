# Technical & Safety Specification (`SPEC.md`)

`ncm2am` (`netease-to-apple-music`) is a deterministic, low-token macOS CLI and Stdio MCP server for migrating NetEase Cloud Music playlists and Liked Songs into Apple Music (`Music.app`).

---

## 1. Design Principles

1. **Code-First, Low-Token Computer Use**:
   - Extraction, Apple Music catalog matching, deduplication, planning, library-duplicate fast-pathing, checkpointing, and post-migration verification run in deterministic Python + AppleScript/JXA.
   - GUI automation is strictly bounded to the single operation Apple Music's AppleScript dictionary lacks: adding an Apple Music Catalog streaming song not yet in the user's library into a playlist (`open -g music://...` -> `More` -> `Add to Playlist` -> `<target>`).
   - Once a track enters the user's Cloud Music Library, any additional playlist memberships for the same track use instant `osascript duplicate` with zero GUI clicks.
2. **Cross-Agent Portability (Antigravity & Codex)**:
   - Zero third-party Python dependencies (`Python >= 3.10` stdlib only).
   - Compact JSON stdout for every subcommand + pure-stdlib Stdio MCP server (`ncm2am mcp`).
   - Dual macOS UI execution backend (`--backend auto|native|cua`):
     - `native`: built-in macOS `osascript` (JXA + System Events Accessibility). Zero external apps required.
     - `cua`: optional [`cua-driver`](https://github.com/trycua/cua) background automation, dynamically discovered via `CUA_DRIVER_PATH`, `PATH`, `~/.local/bin/cua-driver`, or `/Applications/CuaDriver.app`.
   - Multi-locale `Music.app` Accessibility labels: English, Simplified Chinese (`zh-Hans`), and Traditional Chinese (`zh-Hant`).

---

## 2. Pipeline Architecture

| Stage | CLI Command | Inputs | Outputs (`<workdir>/`) | Mutates |
|---|---|---|---|---|
| **M0** Preflight | `ncm2am doctor` | Local macOS env, cookies, TCC probes | JSON diagnostics | None |
| **M1** Discovery & Snapshot | `list-playlists`, `extract`, `snapshot` | NetEase `Cookies.binarycookies` (RO), `Music.app` JXA (RO) | `data/netease_snapshot.json`, `snapshots/baseline_apple_music.json` | None |
| **M2** Catalog Match & Plan | `match`, `plan` | `netease_snapshot.json`, `baseline_apple_music.json`, Apple Music catalog (`--storefront`) | `data/search_cache.jsonl`, `data/catalog_matches.json`, `data/migration_plan.json` | None |
| **M3** Hybrid Apply & Repair | `apply`, `repair` | `migration_plan.json`, live `Music.app` | `data/playlist_map.json`, `data/execution_checkpoint.jsonl`, `data/execution_failures.jsonl` | Target Apple Music playlists only |
| **M4** Verify & Report | `verify` | Live `Music.app` (RO), NetEase API (RO), M1–M3 artifacts | `snapshots/post_apple_music.json`, `snapshots/post_netease_check.json`, `reports/MIGRATION_REPORT.md`, `reports/UNMATCHED_AND_FALLBACKS.{json,csv}` | None |

---

## 3. Catalog Matching & Anti-Homonym Contract

### 3.1 Storefront & Resilient Retrieval
- Supports any 2-letter Apple Music storefront (`cn`, `us`, `jp`, `hk`, `tw`, `gb`, etc.) via `--storefront`.
- Uses wave-based Apple Music Web SSR search + batched `amp-api` hydration (`250` IDs/batch) with crash-safe append-only `search_cache.jsonl`, dynamic JWT refresh on HTTP 401, adaptive backoff on HTTP 429, and automatic fallback to direct `amp-api` catalog search if SSR markup changes.

### 3.2 Pre-Filter Quality Guards
Candidates are rejected before scoring if:
- `isStreamable == false` or `playParams.id` is missing,
- Source track duration `>= 60s` while candidate duration `< 45s` (preview/ringtone snippet),
- Candidate contains karaoke/tribute/ringtone markers (`伴奏`, `karaoke`, `カラオケ`, `in the style of`, `tribute to`, etc.) absent from the source track.

### 3.3 Three-Tier Classification
1. **`exact_original`**: Title & artist match (including bilingual/CJK simplified-traditional folding, alias tables, and localized artist rescue via album/composer/±1.5s duration match), consistent instrumental/live/cover flags, and sane duration ratio (`0.45x–2.2x`).
2. **`live_remix_fallback`**: Same composition live/acoustic/remix/demo/First Take version when no studio original exists; passes Anti-Homonym Guard.
3. **`alt_version_fallback`**: Same composition cover/alternate performer (e.g. classical recordings or unavailable studio original); passes Anti-Homonym Guard.
4. **`unmatched`**: No candidate passes tier thresholds or Anti-Homonym Guard; explicitly recorded with top rejected candidate and reason.

### 3.4 Anti-Homonym Guard
When a fallback candidate does not match the original artist directly, it MUST pass:
- Duration ratio within `0.75x–1.25x` (or composer match within `0.65x–1.45x`),
- Script/language family coherence (prevents CJK/Japanese/Korean tracks with English titles from matching unrelated Western tracks),
- Low-distinctiveness title protection (single-word / short / generic titles require non-self-titled album overlap, OST reference, or classical catalog evidence).

---

## 4. Deduplication Consistency

Planner deduplication keys use `(normalized_title, normalized_artist, duration_bucket_10s)` alongside `apple_catalog_id`.
- Identical catalog IDs or same-edition duplicates (within 10s duration bucket) are deduplicated cleanly.
- Distinct editions with >10s duration difference (e.g., studio cut vs extended live performance) are NOT falsely deduplicated, aligning planner dedup semantics with post-migration verification (`12s` live tolerance).

---

## 5. Non-Negotiable Safety Invariants (Verified by `ncm2am verify`)

1. **Zero Credential Leaks**: None of the snapshots, plans, checkpoints, or reports may contain `MUSIC_U`, `__csrf`, `Set-Cookie`, or `Cookie:` headers.
2. **NetEase Strictly Untouched**: `post_netease_check.json` must show `untouched == true`, `diff_count == 0`, and 1:1 identical playlist IDs, canonical names, and ordered `track_ids` vs `netease_snapshot.json`.
3. **Pre-Existing Apple Music Playlists Untouched**: Every playlist and track present in `baseline_apple_music.json` must remain present with unchanged name and non-decreasing track count in `post_apple_music.json`.
4. **Favorites Never Mutated**: `favorite_songs_count` and every native `Favorite Songs` / `喜爱歌曲` / `喜愛歌曲` playlist must never increase.
5. **No Excluded Playlists Created**: Unselected NetEase user-created playlists must never be created in Apple Music.
6. **100% Entry Accounting**:
   `verified_in_apple_music + unmatched_skipped + failed_after_repair + skipped_liked == total_entries`, with `unaccounted == 0`.
7. **Zero Silent Fallbacks**: Every `live_remix_fallback` and `alt_version_fallback` track must appear explicitly in `UNMATCHED_AND_FALLBACKS.json`, `UNMATCHED_AND_FALLBACKS.csv`, and `MIGRATION_REPORT.md`.
8. **No Programmatic TCC Bypass**: The tool must never auto-click macOS privacy/security dialogs.
