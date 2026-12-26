# NetEase Cloud Music → Apple Music (`ncm2am`)

面向 **macOS** 的低 Token 消耗歌单迁移 **CLI + Stdio MCP Server**，专为 **Antigravity (AGY)**、**Codex (CLI / Desktop)** 及终端用户设计，用确定性脚本 + 极简辅助功能自动化，将本机已登录的**网易云音乐**歌单与「我喜欢的音乐」安全迁移到 **Apple Music (`Music.app`)**。

> **为什么需要它？**  
> 直接让 AI Agent 用截图循环（screenshot-based computer use）逐首搜歌、点菜单添加上千首歌，既消耗海量 Token 又极易卡死或漏歌。`ncm2am` 将**提取、跨区曲库匹配、版本分级、去重规划、同库秒级复用、断点续跑与迁移后对账**全部下沉为确定性代码，仅对曲库中尚未入库的新歌执行最小化 UI 操作，**Token 消耗降低 95%+**，单次实测 2,048 条曲目对账闭环率 100%。

---

## 核心特性

- **零第三方 Python 依赖**：纯 Python 3.10+ 标准库实现，Antigravity / Codex 均无虚拟环境依赖损坏风险。
- **双端无缝驱动（Antigravity + Codex + Cursor）**：同时提供 **统一 CLI (`ncm2am`)**、**零依赖 Stdio MCP Server (`ncm2am mcp`)**、**共享 Agent Skill (`SKILL.md` + `agents/openai.yaml`)** 与 **一键安装脚本 (`scripts/install.py`)**。
- **双引擎 macOS UI 驱动 (`--backend auto|native|cua`)**：
  - `native`（零额外 App）：直接调用 macOS 内置 `osascript`（JXA + System Events Accessibility），任何 Mac 开箱即用；
  - `cua`（可选加速）：自动探测本机安装的 [`cua-driver`](https://github.com/trycua/cua)，提供不抢焦点的后台窗口驱动；
  - `auto`（默认）：有 `cua-driver` 自动优先用 `cua`，没有则无缝回退到 `native`。
- **多语言与多商店支持**：自动兼容 **English / 简体中文 / 繁體中文** macOS `Music.app` 界面，支持任意 Apple Music 商店区（`--storefront cn|us|jp|hk|tw|gb|...`）。
- **严格安全底线**：
  - 网易云音乐**全程只读**（自动识别当前登录账号 UID 与歌单，支持私密歌单，绝不修改原歌单，绝不落盘或打印 Cookie）；
  - 绝不向 Apple Music 的「喜爱歌曲 / Favorite Songs」写入，支持将「我喜欢的音乐」按曲风拆分为多个平衡歌单（`genre-split`）、汇总为单个普通歌单（`single`）或跳过（`skip`）；
  - 绝不删除或覆盖 Apple Music 已有歌单与曲目，绝不绕过或自动点击 macOS 系统权限弹窗；
  - 迁移后自动生成 `MIGRATION_REPORT.md`、`UNMATCHED_AND_FALLBACKS.csv/json`，保证 **100% 全量对账闭环**（零静默顶替、零静默跳过）。

> **方向说明**：当前版本聚焦 **网易云音乐 → Apple Music** 迁移（并附带 `ncm2am snapshot --format json|csv` 导出 Apple Music 歌单快照）；出于只读安全边界，不向网易云音乐写入或修改数据。

---

## 30 秒安装（Antigravity & Codex）

前置条件：macOS 13+、Python `>= 3.10`，且本机桌面端**网易云音乐**与 **Apple Music (`Music.app`)** 均已登录。

```bash
git clone https://github.com/WeltPRICKETT/netease-to-apple-music.git
cd netease-to-apple-music
python3 scripts/install.py
```

`scripts/install.py` 会幂等地完成（支持 `--client agy|codex|cursor`、`--no-mcp` 与 `--uninstall`）：

1. 软链全局命令 `~/.local/bin/ncm2am`（及别名 `netease-to-apple-music`）；
2. 部署共享 Skill 到 `~/.agents/skills/netease-to-apple-music`、Antigravity (`~/.gemini/config/skills/`)、Codex (`~/.codex/skills/`) 与 Cursor (`~/.cursor/skills/`)；
3. 注册零依赖 Stdio MCP Server `ncm2am` 到 Antigravity (`~/.gemini/config/mcp_config.json`)、Codex (`~/.codex/config.toml`) 与 Cursor (`~/.cursor/mcp.json`)。

也可以通过标准 Python 打包方式安装 CLI：

```bash
pip install -e .        # 或 uv tool install .
```

---

## macOS 权限准备（首次运行）

运行健康自检查看缺哪项权限：

```bash
ncm2am doctor
```

在 **系统设置 → 隐私与安全性 (System Settings → Privacy & Security)** 中为你的终端或 Agent 宿主（如 Terminal / iTerm / Antigravity / Codex）开启：

1. **自动化 (Automation)**：允许控制 `Music`（用于读取/新建歌单与快速复用曲库歌曲）；
2. **辅助功能 (Accessibility)**：允许控制电脑（用于 `native` 引擎驱动 `Music.app` 的「更多 → 添加到播放列表」菜单）。
3. *(可选)* 若希望迁移全程**完全不抢焦点**，可额外安装 [`cua-driver`](https://github.com/trycua/cua)：`ncm2am --backend auto` 会自动发现并启用它。

---

## 快速上手

### 方式 A：直接交给 Antigravity 或 Codex（推荐）

安装完后，直接在 Antigravity 或 Codex 对话框里说：

> “帮我把网易云音乐里的歌单迁移到 Apple Music，先用 `ncm2am` 检查环境并列出歌单，给我看 dry-run 规划后再执行。”

Agent 会自动调用 `ncm2am` MCP 工具或 CLI，全程以结构化 JSON 驱动，无需截图点击循环。

### 方式 B：终端分步或一键执行

```bash
# 1. 环境自检
ncm2am doctor

# 2. 只读列出当前登录网易云账号的自建歌单（含私密歌单与「我喜欢的音乐」）
ncm2am list-playlists

# 3. Dry-run 演练：只读提取 + 基线快照 + Apple Music 曲库匹配 + 生成规划（不改动 Apple Music）
ncm2am migrate --dry-run \
  --workdir ~/ncm2am-run \
  --storefront cn \
  --liked-mode genre-split \
  --all-created --include-liked

# 4. 1 首端到端冒烟验证（可选，推荐首次执行前跑一次）
ncm2am apply --workdir ~/ncm2am-run --backend auto --smoke-test

# 5. 正式断点续跑执行 + 缺失补齐 + 全量安全对账与审计报告
ncm2am apply --workdir ~/ncm2am-run --backend auto --resume --verify-every 25
ncm2am repair --workdir ~/ncm2am-run --backend auto
ncm2am verify --workdir ~/ncm2am-run --json
```

导出 Apple Music 现有歌单为 JSON 或 CSV：

```bash
ncm2am snapshot --format csv --out ~/apple_music_playlists.csv
```

---

## CLI 命令总览

| 命令 | 作用 | 是否修改 Apple Music |
|---|---|---|
| `ncm2am doctor` | 检查 macOS 权限、网易云登录、Apple Music、`cua-driver` 及 AGY/Codex 集成状态 | 否 |
| `ncm2am list-playlists` | 只读列出已登录网易云账号歌单（含 ID、曲目数、私密/喜欢标记） | 否 |
| `ncm2am snapshot` | 只读导出 Apple Music 播放列表快照（JSON / CSV） | 否 |
| `ncm2am extract` | 只读提取所选网易云歌单（支持 `--playlist-id`、`--playlist-name`、`--all-created`、`--include-liked`、`--exclude`） | 否 |
| `ncm2am match` | 多区 Apple Music 曲库搜索、三档版本分级与防同名错配校验 | 否 |
| `ncm2am plan` | 生成去重、时长一致的 R1 + R2 迁移规划（`--liked-mode genre-split\|single\|skip`） | 否 |
| `ncm2am apply` | 混合执行引擎（同库 `osascript duplicate` + `native`/`cua` UI 添加），支持 `--smoke-test`、`--resume`、`--batch-size` | 是（仅目标歌单） |
| `ncm2am repair` | 针对 Apple Music 实测缺失曲目执行定向补齐 | 是（仅目标歌单） |
| `ncm2am verify` | 抓取迁移后快照、校验全部安全不变量并生成 `MIGRATION_REPORT.md` 与 `UNMATCHED_AND_FALLBACKS.{csv,json}` | 否 |
| `ncm2am migrate` | 一键串联全流程（加 `--dry-run` 仅运行至规划阶段） | `--dry-run` 时否 |
| `ncm2am mcp` | 启动零依赖 Stdio MCP Server（供 Antigravity / Codex 直接调用） | 按调用工具 |

---

## English Quickstart

**`ncm2am` (`netease-to-apple-music`)** is a zero-dependency macOS CLI & Stdio MCP server built for **Antigravity (AGY)** and **Codex** to migrate NetEase Cloud Music playlists and Liked Songs into Apple Music (`Music.app`) with **95%+ lower token usage** than screenshot-based computer use.

- **Pure Python 3.10+ stdlib** — no virtualenv or third-party dependencies.
- **Dual macOS UI backend (`--backend auto|native|cua`)** — works out-of-the-box via built-in macOS JXA + System Events Accessibility (`native`), and automatically uses [`cua-driver`](https://github.com/trycua/cua) when installed (`cua`) for non-disruptive background automation.
- **Multi-locale & multi-storefront** — supports English, Simplified Chinese, and Traditional Chinese `Music.app` UI and any Apple Music storefront (`--storefront us|cn|jp|hk|tw|gb|...`).
- **Auditable safety guarantees** — NetEase is strictly read-only, cookies are never logged/persisted, Apple Music `Favorite Songs` is never modified, pre-existing playlists are preserved, and `ncm2am verify` enforces 100% track accounting.

```bash
git clone https://github.com/WeltPRICKETT/netease-to-apple-music.git
cd netease-to-apple-music
python3 scripts/install.py          # Installs CLI + Skills + Stdio MCP for Antigravity, Codex & Cursor
ncm2am doctor                       # Verify permissions and NetEase / Music.app readiness
ncm2am list-playlists               # Discover playlists without screenshots
ncm2am migrate --dry-run --workdir ~/ncm2am-run --storefront us --all-created --include-liked
```

Full architecture and safety invariants are documented in [SPEC.md](SPEC.md).

---

## 开发与测试

```bash
python3 -W error -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
