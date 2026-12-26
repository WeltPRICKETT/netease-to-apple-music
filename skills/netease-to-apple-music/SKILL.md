---
name: netease-to-apple-music
description: >-
  Low-token macOS playlist migration from NetEase Cloud Music to Apple Music (Music.app) via the `ncm2am` CLI
  or `ncm2am` Stdio MCP server. Use whenever the user asks to migrate, transfer, sync, or copy NetEase Cloud Music
  (网易云音乐) playlists or Liked Songs (我喜欢的音乐) into Apple Music on macOS, export Apple Music playlists,
  or audit a migration report. Works seamlessly in Antigravity (AGY) and Codex without screenshot loops.
---

# NetEase Cloud Music → Apple Music (`ncm2am`) · Low-Token Agent Workflow

Use `ncm2am` (CLI or MCP) instead of manual screenshot-driven GUI clicking. Every phase returns compact JSON so Antigravity and Codex spend minimal tokens and preserve full crash-safe checkpoints.

---

## 1. Safety Non-Negotiables

1. **NetEase is strictly read-only**: `ncm2am` only reads local desktop cookies (`Cookies.binarycookies`) and calls read-only NetEase GET APIs. Never modify or delete NetEase playlists, and never print or persist `MUSIC_U` cookies.
2. **Never write to Apple Music `Favorite Songs` / `喜爱歌曲`**: NetEase Liked Songs (`我喜欢的音乐`) must route to normal playlists (`--liked-mode genre-split` or `--liked-mode single`), or be skipped (`--liked-mode skip`).
3. **Never delete or overwrite pre-existing Apple Music playlists or tracks**: Always take a baseline snapshot first and run `ncm2am verify` after migration.
4. **Never click macOS TCC security dialogs programmatically**: If `ncm2am doctor` reports missing Automation or Accessibility permission, tell the user the exact System Settings path and pause until granted.

---

## 2. Standard 5-Step Low-Token Flow (AGY & Codex)

Prefer the `ncm2am` MCP tools if loaded; otherwise invoke `~/.local/bin/ncm2am` (or `ncm2am` on `PATH`) directly.

### Step 1: Health check (1 tool call)
```bash
ncm2am doctor
```
- Confirm `ready_for_migration: true`.
- Note `recommended_backend`: `"cua"` (if `cua-driver` is installed) or `"native"` (built-in macOS JXA + Accessibility, zero extra apps required).
- If `apple_music_automation.ok` or `macos_accessibility.ok` is `false` (and `cua_driver.installed` is `false`), report the exact `hint` from the JSON output and ask the user to grant permission in **System Settings → Privacy & Security → Automation / Accessibility**.

### Step 2: Discover user playlists (1 tool call, zero screenshots)
```bash
ncm2am list-playlists --json
```
- Show the user a concise table of their created playlists (marking `LIKED` and `PRIVATE`) and confirm:
  1. Which playlists to migrate (or `--all-created`),
  2. How to handle Liked Songs (`genre-split` / `single` / `skip`),
  3. Which Apple Music storefront to search (`--storefront cn`, `us`, `jp`, `hk`, `tw`, etc.).

### Step 3: Dry-run extract + match + plan (zero Apple Music writes)
```bash
ncm2am migrate --dry-run \
  --workdir "$HOME/.local/share/ncm2am/run" \
  --storefront cn \
  --liked-mode genre-split \
  --playlist-id <ID1> --playlist-id <ID2> --include-liked
```
- Inspect `catalog_summary` (`exact_original`, `live_remix_fallback`, `alt_version_fallback`, `unmatched`) and `plan_summary` (`total_planned_adds`, `r2_bucket_counts`).
- Report the dry-run summary to the user before writing to Apple Music unless they already approved full execution.

### Step 4: Smoke test + Resumable execution + Repair
```bash
# Optional 1-track smoke test before large migrations:
ncm2am apply --workdir "$HOME/.local/share/ncm2am/run" --backend auto --smoke-test

# Full resumable execution (uses fast osascript duplicate + native/cua UI automation):
ncm2am apply --workdir "$HOME/.local/share/ncm2am/run" --backend auto --resume --verify-every 25

# Targeted repair pass for any tracks missed during Cloud Music Library sync:
ncm2am repair --workdir "$HOME/.local/share/ncm2am/run" --backend auto
```
- If the user asks to pause, stopping the process is safe at any moment — `data/execution_checkpoint.jsonl` and live `Music.app` checks make `--resume` idempotent.

### Step 5: Mandatory post-migration audit & report
```bash
ncm2am verify --workdir "$HOME/.local/share/ncm2am/run" --json
```
- Confirm `"passed": true`, `"unaccounted": 0`, and `"safety_violations": 0`.
- Surface paths to `reports/MIGRATION_REPORT.md`, `reports/UNMATCHED_AND_FALLBACKS.csv`, and `reports/UNMATCHED_AND_FALLBACKS.json`.

---

## 3. Troubleshooting Tips

- **English / Traditional Chinese macOS**: Fully supported automatically (`Music` / `音乐` / `音樂`, `More` / `更多`, `Add to Playlist` / `添加到播放列表` / `加入播放列表`).
- **No `cua-driver` installed**: `--backend auto` automatically falls back to `--backend native` (pure macOS `osascript` JXA + System Events Accessibility).
- **Non-CN Apple Music accounts**: Pass `--storefront us` (or `jp`, `hk`, `tw`, `gb`, etc.) to `match` / `migrate`.
- **NetEase cookie not found**: Ensure the NetEase Cloud Music macOS desktop app is signed in, or pass `--cookie-file <path>` / `NETEASE_MUSIC_U=<token>`.
