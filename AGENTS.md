# AGENTS.md — netease-to-apple-music (`ncm2am`)

## Project Purpose & Source of Truth
- **Goal**: Low-token, deterministic macOS CLI & Stdio MCP server for migrating NetEase Cloud Music playlists and Liked Songs into Apple Music (`Music.app`) without screenshot-loop computer use.
- **Supported Hosts**: Designed for both **Antigravity (AGY)** and **Codex (CLI / Desktop)** (plus Cursor / Claude Code) on any macOS machine (`macOS 13+`, `Python >= 3.10`, zero third-party dependencies).
- **Code Root**: `src/ncm2am/`
- **CLI Entrypoint**: `bin/ncm2am` (symlinked to `~/.local/bin/ncm2am` and `~/.local/bin/netease-to-apple-music` via `python3 scripts/install.py`)
- **Cross-Agent Skill**: `skills/netease-to-apple-music/SKILL.md` + `skills/netease-to-apple-music/agents/openai.yaml`
- **Specification**: `SPEC.md`

## Hard Safety & Engineering Boundaries
1. **Zero Personal Data in Repo**: Never commit personal NetEase UIDs, playlist IDs, personal playlist names, Apple Music persistent IDs, `MUSIC_U` cookies, local `/Users/<name>/...` paths, or runtime `data/` / `snapshots/` / `reports/` artifacts.
2. **NetEase Strictly Read-Only**: Only read `Cookies.binarycookies` / `sqlite_storage.sqlite3` (`mode=ro`) and invoke read-only GET APIs. Never write to NetEase.
3. **Never Touch Apple Music Favorites**: Never add tracks to `Favorite Songs` / `喜爱歌曲` / `喜愛歌曲`, and never delete or overwrite pre-existing Apple Music playlists or tracks.
4. **Never Bypass macOS TCC Prompts**: Never auto-click macOS Automation/Accessibility permission dialogs; always diagnose and surface actionable System Settings instructions via `ncm2am doctor`.
5. **Zero External Python Dependencies**: Keep `src/ncm2am/` strictly Python 3.10+ standard library so Antigravity and Codex can run both CLI and Stdio MCP without virtual-environment breakage.
6. **Dual macOS UI Backend & Multi-Locale**: Preserve both `native` (built-in JXA + System Events AX) and optional `cua` (`cua-driver` auto-discovered via `PATH`) backends, supporting English, Simplified Chinese, and Traditional Chinese `Music.app` labels.

## Verification Commands
```bash
python3 -W error -m unittest discover -s tests -v
./bin/ncm2am doctor --offline
```
