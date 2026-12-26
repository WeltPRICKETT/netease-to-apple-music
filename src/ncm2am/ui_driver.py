"""Dual-backend, multi-locale macOS Music.app UI driver (Native JXA/AX + optional cua-driver)."""

from __future__ import annotations

import json
import re
import subprocess
import time
from difflib import SequenceMatcher
from typing import Any

from .catalog_search import normalize_storefront
from .doctor import find_cua_driver_binary
from .matching import (
    is_protected_playlist_name,
    normalize_music_text,
    parse_duration_str_ms,
    strip_punct,
)

DEFAULT_SESSION = "ncm2am-music-migrator"

# Multi-locale Apple Music UI labels (English, Simplified Chinese, Traditional Chinese)
MUSIC_APP_NAMES: tuple[str, ...] = ("Music", "音乐", "音樂")
TRACK_TABLE_LABELS: tuple[str, ...] = ("音轨列表", "音軌列表", "Track List", "Songs", "Tracks")
ALBUM_SCROLL_LABELS: tuple[str, ...] = ("专辑详细信息", "專輯詳細資訊", "Album Details")
MORE_BUTTON_LABELS: tuple[str, ...] = ("更多", "More", "⋯", "...")
ADD_TO_PLAYLIST_LABELS: tuple[str, ...] = ("添加到播放列表", "加入播放列表", "Add to Playlist")
ALL_PLAYLISTS_LABELS: tuple[str, ...] = ("所有播放列表", "All Playlists")
SONG_MENU_LABELS: tuple[str, ...] = ("歌曲", "Song")

DUPLICATE_ALERT_KEYWORDS: tuple[str, ...] = (
    "此播放列表已包含此歌曲",
    "此播放列表已包含這首歌曲",
    "已包含此歌曲",
    "已在此播放列表中",
    "重复项目",
    "重複項目",
    "重复",
    "already in this playlist",
    "already in",
    "duplicate",
)
ERROR_ALERT_KEYWORDS: tuple[str, ...] = (
    "不可用",
    "无法",
    "無法",
    "错误",
    "錯誤",
    "网络",
    "網路",
    "超时",
    "逾時",
    "登录",
    "登入",
    "警告",
    "unavailable",
    "cannot",
    "error",
    "sign in",
)
SKIP_BUTTON_LABELS: tuple[str, ...] = ("跳过", "略過", "取消", "Skip", "Cancel", "好", "OK", "确定", "確定")
DISMISS_BUTTON_LABELS: tuple[str, ...] = ("好", "确定", "確定", "关闭", "關閉", "取消", "跳过", "略過", "OK", "Close", "Cancel")


def to_music_url(
    apple_url: str,
    apple_album_id: str | None = None,
    apple_catalog_id: str | None = None,
    *,
    storefront: str = "cn",
) -> str:
    sf = normalize_storefront(storefront)
    url = (apple_url or "").strip()
    if url.startswith("https://"):
        return "music://" + url[len("https://") :]
    if url.startswith("http://"):
        return "music://" + url[len("http://") :]
    if url.startswith("music://"):
        return url
    if apple_album_id and apple_catalog_id:
        return f"music://music.apple.com/{sf}/album/{apple_album_id}?i={apple_catalog_id}"
    if apple_catalog_id:
        return f"music://music.apple.com/{sf}/song/{apple_catalog_id}"
    raise ValueError(f"Cannot construct music:// URL from {apple_url!r}")


class ModalOutcome(RuntimeError):
    """Raised when a blocking Music.app modal was detected and handled."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


class _TrackMatcherMixin:
    """Shared track-row scoring logic (classical works, movements, catalog keys, durations)."""

    @staticmethod
    def _candidate_title_variants(title: str) -> list[str]:
        nt = normalize_music_text(title)
        variants: list[str] = []

        def _add(v: str) -> None:
            v = re.sub(r"\s+", " ", v).strip()
            if v and v not in variants:
                variants.append(v)

        _add(nt)
        _add(re.sub(r"\s*[\(\[（【][^\)\]）】]*[\)\]）】]\s*$", "", nt).strip())
        _add(re.sub(r"\s*[\(\[（【][^\)\]）】]*[\)\]）】]", "", nt).strip())

        for base in list(variants):
            if ":" in base:
                parts = [base[idx_c + 1 :].strip() for idx_c, ch in enumerate(base) if ch == ":"]
                for part in parts:
                    if not part:
                        continue
                    _add(part)
                    _add(part.strip('" '))
                    stripped = re.sub(
                        r"^(?:pt\.?\s*(?:\d+|one|two|three|iv|v)\s*[:,]?\s*)?(?:no\.?\s*\d+|\d+[ivxlcdm]*|[ivxlcdm]+)\.?\s*(?:[-–:,.]\s*|\s+)",
                        "",
                        part,
                    ).strip()
                    _add(stripped)
                    _add(stripped.strip('" '))
                    if " - " in part:
                        for sub in part.split(" - ", 1):
                            if len(sub.strip()) >= 3:
                                _add(sub.strip())
                    m_q = re.search(r'"([^"]{4,})"', part)
                    if m_q:
                        _add(m_q.group(1))
            elif " - " in base:
                left, right = base.split(" - ", 1)
                if len(right.strip()) >= 3:
                    _add(right.strip())
                if len(left.strip()) >= 3:
                    _add(left.strip())
        for m_p in re.finditer(r"[\(\[（【]([^\)\]）】]{8,})[\)\]）】]", nt):
            inner = m_p.group(1).strip()
            if not any(kw in inner for kw in ("recording", "remaster", "version", "edit", "mix", "live", "cover", "ver.")):
                _add(inner)
        return variants

    @staticmethod
    def _extract_catalog_keys(text: str) -> list[tuple[str, str]]:
        nt = normalize_music_text(text)
        keys: list[tuple[str, str]] = []
        patterns = (
            ("bwv", r"\bbwv\s*(\d+[a-z]?)\b"),
            ("op", r"\bop\.?\s*(\d+)\b"),
            ("k", r"\bk\.?\s*(\d+[a-z]?)\b"),
            ("rv", r"\brv\.?\s*(\d+)\b"),
            ("hob", r"\bhob\.?\s*([ivx]+\s*[:/]\s*[a-z]?\d+)\b"),
            ("woo", r"\bwoo\.?\s*(\d+)\b"),
            ("s", r"\bs\.?\s*(\d+)\b"),
        )
        for kind, pat in patterns:
            for m in re.finditer(pat, nt):
                val = re.sub(r"\s+", "", m.group(1)).replace(":", "/")
                keys.append((kind, val))
        return keys

    def _score_row_match(
        self,
        row: dict[str, Any],
        target_title: str,
        target_duration_ms: int | None = None,
    ) -> float:
        texts = row.get("texts") or []
        if not texts:
            return 0.0

        variants = self._candidate_title_variants(target_title)
        primary_norm = variants[0]
        primary_stripped = strip_punct(primary_norm)

        best_title_score = 0.0
        used_suffix_variant = False
        for txt in texts:
            nt = normalize_music_text(txt)
            st = strip_punct(txt)
            nt_no_paren = re.sub(r"\s*[\(\[（【][^\)\]）】]*[\)\]）】]", "", nt).strip()

            if nt == primary_norm:
                best_title_score = max(best_title_score, 1.0)
            elif st and primary_stripped and st == primary_stripped:
                best_title_score = max(best_title_score, 0.96)
            else:
                for idx, var in enumerate(variants):
                    var_st = strip_punct(var)
                    if nt == var or (nt_no_paren and nt_no_paren == var):
                        sc = 0.93 if idx <= 2 else 0.88
                        if idx >= 3 or (":" in primary_norm and ":" not in var):
                            used_suffix_variant = True
                        best_title_score = max(best_title_score, sc)
                    elif st and var_st and st == var_st:
                        sc = 0.91 if idx <= 2 else 0.86
                        if idx >= 3 or (":" in primary_norm and ":" not in var):
                            used_suffix_variant = True
                        best_title_score = max(best_title_score, sc)
                    else:
                        ratio = SequenceMatcher(None, nt, var).ratio()
                        if var_st and st:
                            ratio = max(ratio, SequenceMatcher(None, st, var_st).ratio())
                        if nt_no_paren and var:
                            ratio = max(ratio, SequenceMatcher(None, nt_no_paren, var).ratio())
                        if ratio * 0.85 > best_title_score:
                            best_title_score = ratio * 0.85
                            if idx >= 3 or (":" in primary_norm and ":" not in var):
                                used_suffix_variant = True

        if best_title_score < 0.65:
            return best_title_score

        wh = row.get("work_header") or ""
        if wh and ":" in primary_norm:
            target_keys = self._extract_catalog_keys(primary_norm.split(":", 1)[0])
            header_keys = self._extract_catalog_keys(wh)
            if target_keys and header_keys:
                if any(tk in header_keys for tk in target_keys):
                    best_title_score += 0.18
                else:
                    best_title_score -= 0.25

        dur = row.get("duration_ms")
        if target_duration_ms and dur:
            diff_s = abs(dur - target_duration_ms) / 1000.0
            if diff_s <= 3.0:
                best_title_score += 0.12
            elif diff_s <= 10.0:
                best_title_score += 0.07
            elif diff_s > 45.0:
                best_title_score -= 0.25 if used_suffix_variant else 0.12
        if row.get("track_num") is not None:
            best_title_score += 0.03
        return best_title_score


class NativeAXMusicDriver(_TrackMatcherMixin):
    """Zero-dependency macOS Music.app driver using built-in osascript (JXA + System Events AX)."""

    backend_name = "native"

    def __init__(
        self,
        *,
        storefront: str = "cn",
        verbose: bool = False,
        protected_playlists: set[str] | None = None,
    ) -> None:
        self.storefront = normalize_storefront(storefront)
        self.verbose = verbose
        self.protected_playlists = set(protected_playlists or set())
        self.current_album_id: str | None = None
        self.last_open_ts: float = 0.0
        self.post_open_wait_s: float = 1.1
        self.open_poll_timeout_s: float = 8.0
        self.post_menu_click_wait_s: float = 0.35

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(f"[{self.backend_name}] {msg}", flush=True)

    def ensure_window(self, refresh: bool = False) -> tuple[int, int]:
        jxa = """
const se = Application("System Events");
const procs = se.processes.whose({bundleIdentifier: "com.apple.Music"});
if (procs.length === 0) {
  JSON.stringify({running: false, windows: 0});
} else {
  const p = procs[0];
  JSON.stringify({running: true, pid: Number(p.unixId()), windows: p.windows.length});
}
"""
        out = subprocess.check_output(["osascript", "-l", "JavaScript", "-e", jxa], text=True, timeout=10.0)
        info = json.loads(out)
        if not info.get("running") or int(info.get("windows", 0)) == 0:
            subprocess.run(["open", "-g", "-a", "Music"], check=False)
            time.sleep(1.5)
            out = subprocess.check_output(["osascript", "-l", "JavaScript", "-e", jxa], text=True, timeout=10.0)
            info = json.loads(out)
        if not info.get("running"):
            raise RuntimeError("Music.app is not running and could not be launched.")
        return int(info.get("pid", 0)), 0

    def _jxa_inspect_and_handle_alerts(self) -> str | None:
        cfg = json.dumps(
            {
                "dup_kw": list(DUPLICATE_ALERT_KEYWORDS),
                "err_kw": list(ERROR_ALERT_KEYWORDS),
                "skip_btns": list(SKIP_BUTTON_LABELS),
                "dismiss_btns": list(DISMISS_BUTTON_LABELS),
            },
            ensure_ascii=False,
        )
        jxa = f"""
const cfg = {cfg};
const se = Application("System Events");
const procs = se.processes.whose({{bundleIdentifier: "com.apple.Music"}});
if (procs.length === 0) {{ JSON.stringify({{outcome: null}}); }}
else {{
  const p = procs[0];
  const wins = p.windows();
  let containers = [];
  for (let i = 0; i < wins.length; i++) {{
    const w = wins[i];
    try {{
      const sheets = w.sheets();
      for (let s = 0; s < sheets.length; s++) containers.push(sheets[s]);
    }} catch (e) {{}}
    try {{
      const subrole = String(w.subrole() || "");
      if (subrole === "AXDialog" || subrole === "AXSystemDialog") containers.push(w);
    }} catch (e) {{}}
  }}
  let outcome = null;
  for (let c = 0; c < containers.length; c++) {{
    const box = containers[c];
    let texts = [];
    try {{
      const sts = box.staticTexts();
      for (let i = 0; i < sts.length; i++) texts.push(String(sts[i].value() || sts[i].title() || ""));
    }} catch (e) {{}}
    const joined = texts.join(" | ").toLowerCase();
    let btns = [];
    try {{ btns = box.buttons(); }} catch (e) {{}}
    const clickPref = (prefs) => {{
      for (const pref of prefs) {{
        for (let b = 0; b < btns.length; b++) {{
          const t = String(btns[b].title() || btns[b].name() || "").trim();
          if (t.toLowerCase() === pref.toLowerCase()) {{
            btns[b].actions.byName("AXPress").perform();
            return true;
          }}
        }}
      }}
      return false;
    }};
    if (cfg.dup_kw.some(k => joined.includes(k.toLowerCase()))) {{
      clickPref(cfg.skip_btns);
      outcome = "already_present";
      break;
    }}
    if (cfg.err_kw.some(k => joined.includes(k.toLowerCase()))) {{
      clickPref(cfg.dismiss_btns);
      outcome = "modal_error:" + joined.slice(0, 160);
      break;
    }}
  }}
  JSON.stringify({{outcome}});
}}
"""
        try:
            out = subprocess.check_output(["osascript", "-l", "JavaScript", "-e", jxa], text=True, timeout=10.0)
            return json.loads(out).get("outcome")
        except Exception:
            return None

    def _jxa_find_rows(
        self,
        expected_title: str,
        expected_duration_ms: int | None = None,
        *,
        wide: bool = True,
    ) -> dict[str, Any] | None:
        """Scan visible (or full small) AXTable rows in Music.app via System Events JXA."""
        top_offset = 50 if wide else 260
        jxa = f"""
const se = Application("System Events");
const procs = se.processes.whose({{bundleIdentifier: "com.apple.Music"}});
if (procs.length === 0 || procs[0].windows.length === 0) {{ JSON.stringify({{rows: []}}); }}
else {{
  const win = procs[0].windows[0];
  const winPos = win.position();
  const winSz = win.size();
  let sa = null, table = null;
  function findTable(node, depth) {{
    if (depth > 6 || table) return;
    let ch = [];
    try {{ ch = node.uiElements(); }} catch (e) {{ return; }}
    for (let i = 0; i < ch.length && !table; i++) {{
      let r = "";
      try {{ r = String(ch[i].role() || ""); }} catch (e) {{ continue; }}
      if (r === "AXScrollArea") sa = ch[i];
      if (r === "AXTable") {{ table = ch[i]; return; }}
      if (r === "AXSplitGroup" || r === "AXScrollArea" || r === "AXGroup") {{
        findTable(ch[i], depth + 1);
      }}
    }}
  }}
  findTable(win, 0);
  if (!table) {{ JSON.stringify({{rows: []}}); }}
  else {{
    const nr = table.rows.length;
    const rows = [];
    if (nr <= 80) {{
      for (let i = 0; i < nr; i++) {{
        const r = table.rows[i];
        const p = r.position();
        const cells = r.uiElements();
        const texts = [];
        for (let c = 0; c < cells.length; c++) {{
          const st = cells[c].staticTexts();
          for (let j = 0; j < st.length; j++) {{
            const v = String(st[j].value() || st[j].title() || "").replace(/\\ufffc/g, "").trim();
            if (v) texts.push(v);
          }}
        }}
        rows.push({{idx: i, y: p[1], texts}});
      }}
    }} else {{
      const topY = winPos[1] + {top_offset};
      const botY = winPos[1] + winSz[1] + 40;
      let sbVal = 0.0;
      try {{
        if (sa) {{
          const sbs = sa.scrollBars();
          if (sbs.length > 0) sbVal = Number(sbs[0].value() || 0);
        }}
      }} catch (e) {{}}
      let start = Math.max(0, Math.min(nr - 1, Math.floor(sbVal * nr) - 8));
      let py = table.rows[start].position()[1];
      if (py > topY || py < topY - 2500) {{
        let lo = 0, hi = nr - 1;
        start = 0;
        while (lo <= hi) {{
          const mid = (lo + hi) >> 1;
          const my = table.rows[mid].position()[1];
          if (my < topY - 120) lo = mid + 1;
          else {{ start = mid; hi = mid - 1; }}
        }}
      }} else {{
        while (start > 0 && table.rows[start].position()[1] > topY - 80) start--;
        while (start + 1 < nr && table.rows[start].position()[1] < topY - 140) start++;
      }}
      const scanStart = Math.max(0, start - 2);
      for (let i = scanStart; i < nr; i++) {{
        const r = table.rows[i];
        const p = r.position();
        if (p[1] > botY) break;
        const cells = r.uiElements();
        const texts = [];
        for (let c = 0; c < cells.length; c++) {{
          const st = cells[c].staticTexts();
          for (let j = 0; j < st.length; j++) {{
            const v = String(st[j].value() || st[j].title() || "").replace(/\\ufffc/g, "").trim();
            if (v) texts.push(v);
          }}
        }}
        rows.push({{idx: i, y: p[1], texts}});
      }}
    }}
    JSON.stringify({{winPos, winSz, rows}});
  }}
}}
"""
        try:
            out = subprocess.check_output(["osascript", "-l", "JavaScript", "-e", jxa], text=True, timeout=45.0)
            data = json.loads(out)
        except Exception as exc:
            self._log(f"JXA row scan failed: {exc}")
            return None

        parsed_rows: list[dict[str, Any]] = []
        current_work_header: str | None = None
        for r in data.get("rows", []):
            raw_texts = r.get("texts") or []
            track_num: int | None = None
            duration_ms: int | None = None
            row_texts: list[str] = []
            for idx_t, val in enumerate(raw_texts):
                if idx_t == 0 and re.fullmatch(r"\d{1,3}", val):
                    track_num = int(val)
                    continue
                pd = parse_duration_str_ms(val)
                if pd is not None:
                    duration_ms = pd
                    continue
                row_texts.append(val)
            if track_num is None and row_texts:
                if not re.fullmatch(r"(?:光盘|光碟|disc|cd)\s*\d+", row_texts[0].strip(), re.I):
                    current_work_header = " ".join(row_texts)
            parsed_rows.append(
                {
                    "jxa_table_idx": int(r["idx"]),
                    "center_y": float(r["y"]) + 27.0,
                    "track_num": track_num,
                    "texts": row_texts,
                    "duration_ms": duration_ms,
                    "work_header": current_work_header,
                }
            )
        best_row = None
        best_score = 0.0
        for row in parsed_rows:
            sc = self._score_row_match(row, expected_title, expected_duration_ms)
            if sc > best_score:
                best_score = sc
                best_row = row
        return best_row if best_score >= 0.72 else None

    def _jxa_click_more_and_playlist(self, jxa_table_idx: int, playlist_name: str) -> bool:
        """Press row's More button (EN/zh-Hans/zh-Hant) via AXPress and choose Add to Playlist -> target."""
        payload = json.dumps(
            {
                "idx": int(jxa_table_idx),
                "playlist": playlist_name,
                "norm": normalize_music_text(playlist_name),
                "more_labels": [s.lower() for s in MORE_BUTTON_LABELS],
                "add_labels": [s.lower() for s in ADD_TO_PLAYLIST_LABELS],
            },
            ensure_ascii=False,
        )
        jxa = f"""
const cfg = {payload};
const se = Application("System Events");
const procs = se.processes.whose({{bundleIdentifier: "com.apple.Music"}});
if (procs.length === 0 || procs[0].windows.length === 0) {{
  JSON.stringify({{ok: false, reason: "no_music_window"}});
}} else {{
  const win = procs[0].windows[0];
  let table = null;
  function findTable(node, depth) {{
    if (depth > 6 || table) return;
    let ch = [];
    try {{ ch = node.uiElements(); }} catch (e) {{ return; }}
    for (let i = 0; i < ch.length && !table; i++) {{
      let r = "";
      try {{ r = String(ch[i].role() || ""); }} catch (e) {{ continue; }}
      if (r === "AXTable") {{ table = ch[i]; return; }}
      if (r === "AXSplitGroup" || r === "AXScrollArea" || r === "AXGroup") {{
        findTable(ch[i], depth + 1);
      }}
    }}
  }}
  findTable(win, 0);
  if (!table) {{ JSON.stringify({{ok: false, reason: "no_table"}}); }}
  else {{
    const row = table.rows[cfg.idx];
    const cells = row.uiElements();
    let btn = null;
    let fallbackBtn = null;
    for (let c = 0; c < cells.length; c++) {{
      const ch = cells[c].uiElements();
      for (let j = 0; j < ch.length; j++) {{
        const u = ch[j];
        if (String(u.role() || "") !== "AXButton") continue;
        fallbackBtn = u;
        const lbl = String(u.title() || u.description() || u.name() || "").trim().toLowerCase();
        if (cfg.more_labels.includes(lbl)) {{ btn = u; break; }}
      }}
      if (btn) break;
    }}
    btn = btn || fallbackBtn;
    if (!btn) {{ JSON.stringify({{ok: false, reason: "no_more_btn"}}); }}
    else {{
      btn.actions.byName("AXPress").perform();
      delay(0.45);
      const menus = btn.menus();
      if (menus.length === 0) {{ JSON.stringify({{ok: false, reason: "no_popup_menu"}}); }}
      else {{
        const mis = menus[0].menuItems();
        let subMenu = null;
        for (let i = 0; i < mis.length; i++) {{
          const title = String(mis[i].title() || "").trim().toLowerCase();
          if (cfg.add_labels.includes(title) || title.includes("playlist") || title.includes("播放列表")) {{
            const sms = mis[i].menus();
            if (sms.length > 0) {{ subMenu = sms[0]; break; }}
          }}
        }}
        if (!subMenu) {{ JSON.stringify({{ok: false, reason: "no_add_submenu"}}); }}
        else {{
          const targets = subMenu.menuItems();
          let hit = null;
          for (let i = 0; i < targets.length; i++) {{
            const t = String(targets[i].title() || "").trim();
            if (t === cfg.playlist) {{ hit = targets[i]; break; }}
          }}
          if (!hit) {{
            for (let i = 0; i < targets.length; i++) {{
              const t = String(targets[i].title() || "").trim();
              if (t && t.normalize("NFKC").toLowerCase().replace(/……/g, "...").replace(/…/g, "...").replace(/～/g, "~") === cfg.norm) {{
                hit = targets[i]; break;
              }}
            }}
          }}
          if (!hit) {{ JSON.stringify({{ok: false, reason: "playlist_not_in_popup"}}); }}
          else {{
            hit.actions.byName("AXPress").perform();
            JSON.stringify({{ok: true}});
          }}
        }}
      }}
    }}
  }}
}}
"""
        out = subprocess.check_output(["osascript", "-l", "JavaScript", "-e", jxa], text=True, timeout=30.0)
        res = json.loads(out)
        if not res.get("ok"):
            self._log(f"JXA popup add failed: {res}")
            return False
        return True

    def open_album_or_song(
        self,
        apple_url: str,
        apple_album_id: str | None,
        apple_catalog_id: str | None,
        expected_title: str,
        expected_duration_ms: int | None = None,
        force_reopen: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        if not force_reopen and apple_album_id and self.current_album_id == apple_album_id:
            row = self._jxa_find_rows(expected_title, expected_duration_ms, wide=True)
            if row is not None:
                return {}, row

        music_url = to_music_url(apple_url, apple_album_id, apple_catalog_id, storefront=self.storefront)
        urls_to_try = [music_url]
        if apple_catalog_id:
            song_url = f"music://music.apple.com/{self.storefront}/song/{apple_catalog_id}"
            if song_url != music_url:
                urls_to_try.append(song_url)

        for target_url in urls_to_try:
            self._log(f"Opening {target_url}")
            subprocess.run(["open", "-g", target_url], check=False)
            self.last_open_ts = time.monotonic()
            time.sleep(self.post_open_wait_s)
            deadline = time.monotonic() + self.open_poll_timeout_s
            while time.monotonic() < deadline:
                modal = self._jxa_inspect_and_handle_alerts()
                if modal and modal.startswith("modal_error:"):
                    raise ModalOutcome("unavailable", modal)
                row = self._jxa_find_rows(expected_title, expected_duration_ms, wide=True)
                if row is not None:
                    self.current_album_id = apple_album_id
                    return {}, row
                time.sleep(0.55)
        return {}, None

    def add_open_track_to_playlist(
        self,
        expected_title: str,
        expected_duration_ms: int | None,
        playlist_name: str,
        *,
        allow_foreground_fallback: bool = True,
        retries: int = 3,
        initial_state: dict[str, Any] | None = None,
        initial_row: dict[str, Any] | None = None,
    ) -> str:
        if is_protected_playlist_name(playlist_name, self.protected_playlists):
            raise RuntimeError(f"SAFETY REFUSAL: Cannot add to protected playlist {playlist_name!r}")

        last_err: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                row = initial_row if (attempt == 1 and initial_row is not None) else self._jxa_find_rows(
                    expected_title, expected_duration_ms, wide=True
                )
                if row is None:
                    raise RuntimeError(f"Track row {expected_title!r} not found in Music.app AXTable")
                ok = self._jxa_click_more_and_playlist(int(row["jxa_table_idx"]), playlist_name)
                if not ok:
                    raise RuntimeError(f"Native AX popup add failed for {expected_title!r} -> {playlist_name!r}")
                time.sleep(self.post_menu_click_wait_s)
                post_modal = self._jxa_inspect_and_handle_alerts()
                if post_modal == "already_present":
                    return "already_present"
                if post_modal and post_modal.startswith("modal_error:"):
                    raise ModalOutcome("unavailable", post_modal)
                return "added"
            except ModalOutcome as me:
                if me.kind == "already_present":
                    return "already_present"
                last_err = me
            except Exception as exc:
                last_err = exc
                self._log(f"Attempt {attempt}/{retries} failed: {exc}")
                time.sleep(0.4)
        raise RuntimeError(f"Native AX UI add failed after {retries} attempts ({expected_title!r} -> {playlist_name!r}): {last_err}")


class CuaMusicDriver(NativeAXMusicDriver):
    """Background-first Music.app driver powered by optional `cua-driver` + native JXA fallback."""

    backend_name = "cua"

    def __init__(
        self,
        *,
        cua_binary: str | None = None,
        session: str = DEFAULT_SESSION,
        storefront: str = "cn",
        verbose: bool = False,
        protected_playlists: set[str] | None = None,
    ) -> None:
        super().__init__(storefront=storefront, verbose=verbose, protected_playlists=protected_playlists)
        resolved = cua_binary or find_cua_driver_binary()
        if not resolved:
            raise RuntimeError(
                "cua-driver binary not found. Install cua-driver or use --backend native (or --backend auto)."
            )
        self.cua_binary = resolved
        self.session = session
        self.pid: int | None = None
        self.window_id: int | None = None
        self.window_bounds: dict[str, float] = {"x": 0.0, "y": 0.0, "width": 1200.0, "height": 900.0}
        self._screenshot_ctx_wid: int | None = None
        self.post_more_click_wait_s: float = 0.25

    def _call(self, tool: str, args: dict[str, Any] | None = None, timeout: float = 12.0) -> dict[str, Any]:
        payload = dict(args or {})
        if tool not in ("list_windows", "list_apps") and "session" not in payload:
            payload["session"] = self.session
        cmd = [self.cua_binary, "call", tool, json.dumps(payload, ensure_ascii=False)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0:
            raise RuntimeError(f"cua-driver {tool} rc={proc.returncode}: {stdout or stderr}")
        return json.loads(stdout) if stdout else {}

    def _get_music_windows(self) -> list[dict[str, Any]]:
        data = self._call("list_windows", {"app": "Music"}, timeout=8.0)
        return [w for w in data.get("windows", []) if w.get("app_name") in MUSIC_APP_NAMES]

    def ensure_window(self, refresh: bool = False) -> tuple[int, int]:
        if not refresh and self.pid and self.window_id:
            return self.pid, self.window_id
        wins = self._get_music_windows()
        if not wins:
            try:
                self._call("launch_app", {"bundle_id": "com.apple.Music"}, timeout=10.0)
            except Exception:
                subprocess.run(["open", "-g", "-a", "Music"], check=False)
            time.sleep(2.0)
            wins = self._get_music_windows()
        if not wins:
            raise RuntimeError("Music.app window not found via cua-driver list_windows")
        main_win = max(
            wins,
            key=lambda w: (
                1 if w.get("title") in MUSIC_APP_NAMES else 0,
                float((w.get("bounds") or {}).get("width", 0)) * float((w.get("bounds") or {}).get("height", 0)),
            ),
        )
        new_pid = int(main_win["pid"])
        new_wid = int(main_win["window_id"])
        bounds = main_win.get("bounds") or {}
        if bounds:
            self.window_bounds = {
                "x": float(bounds.get("x", 0.0)),
                "y": float(bounds.get("y", 0.0)),
                "width": float(bounds.get("width", 1200.0)),
                "height": float(bounds.get("height", 900.0)),
            }
        if new_wid != self.window_id:
            self._screenshot_ctx_wid = None
        self.pid = new_pid
        self.window_id = new_wid
        return self.pid, self.window_id

    def _is_row_in_window(self, row: dict[str, Any]) -> bool:
        wy = self.window_bounds["y"]
        wh = self.window_bounds["height"]
        cy = float(row.get("center_y", -9999.0))
        return (wy + 55.0) <= cy <= (wy + wh - 65.0)

    def get_state(
        self,
        max_elements: int = 1200,
        timeout_ms: int = 8000,
        query: str | None = None,
        max_depth: int | None = None,
    ) -> dict[str, Any]:
        pid, wid = self.ensure_window()
        args: dict[str, Any] = {
            "pid": pid,
            "window_id": wid,
            "tree_format": "elements",
            "include_screenshot": False,
            "max_elements": max_elements,
            "timeout_ms": timeout_ms,
        }
        if query:
            args["query"] = query
        if max_depth is not None:
            args["max_depth"] = max_depth
        try:
            return self._call("get_window_state", args, timeout=(timeout_ms / 1000.0) + 6.0)
        except Exception as exc:
            if "window_id_not_found" in str(exc) or "not found" in str(exc):
                pid, wid = self.ensure_window(refresh=True)
                args["pid"] = pid
                args["window_id"] = wid
                return self._call("get_window_state", args, timeout=(timeout_ms / 1000.0) + 6.0)
            raise

    def press_escape(self, delivery_mode: str = "background") -> None:
        try:
            pid, wid = self.ensure_window()
            self._call("press_key", {"pid": pid, "window_id": wid, "key": "escape", "delivery_mode": delivery_mode}, timeout=5.0)
        except Exception:
            pass

    def _handle_modal_elements(self, state: dict[str, Any], modal_pid: int | None = None, modal_wid: int | None = None) -> str | None:
        elements = state.get("elements") or []
        observations = state.get("observations") or []
        texts = [
            str(item.get("label") or item.get("value") or "")
            for item in (elements + observations)
            if item.get("role") in ("AXStaticText", "AXSheet", "AXDialog", "AXWindow")
        ]
        joined = " | ".join(t for t in texts if t.strip())
        low_joined = joined.lower()
        buttons = [el for el in elements if el.get("role") == "AXButton"]

        def _dismiss(btn_el: dict[str, Any]) -> None:
            try:
                self._call("click", {"element_token": btn_el["element_token"]}, timeout=5.0)
            except Exception:
                if modal_pid and modal_wid:
                    self._call("press_key", {"pid": modal_pid, "window_id": modal_wid, "key": "escape"}, timeout=5.0)
                else:
                    self.press_escape()

        if any(k.lower() in low_joined for k in DUPLICATE_ALERT_KEYWORDS):
            for pref in SKIP_BUTTON_LABELS:
                for b in buttons:
                    if str(b.get("label") or "").strip().lower() == pref.lower():
                        _dismiss(b)
                        return "already_present"
            self.press_escape()
            return "already_present"

        if any(k.lower() in low_joined for k in ERROR_ALERT_KEYWORDS):
            for pref in DISMISS_BUTTON_LABELS:
                for b in buttons:
                    if str(b.get("label") or "").strip().lower() == pref.lower():
                        _dismiss(b)
                        return f"modal_error:{joined[:160]}"
            self.press_escape()
            return f"modal_error:{joined[:160]}"
        return None

    def _inspect_and_handle_alerts(self, state: dict[str, Any] | None = None, check_main_window: bool = True) -> str | None:
        try:
            music_wins = self._get_music_windows()
            _, main_wid = self.ensure_window()
            for w in music_wins:
                wid = int(w["window_id"])
                title = str(w.get("title") or "")
                if wid != main_wid and title not in MUSIC_APP_NAMES:
                    st = self._call(
                        "get_window_state",
                        {"pid": int(w["pid"]), "window_id": wid, "tree_format": "elements", "include_screenshot": False},
                        timeout=6.0,
                    )
                    outcome = self._handle_modal_elements(st, modal_pid=int(w["pid"]), modal_wid=wid)
                    if outcome:
                        return outcome
        except Exception:
            pass

        if not check_main_window and state is None:
            return None
        if state is None:
            try:
                state = self.get_state(max_elements=400, timeout_ms=3000)
            except Exception:
                return None

        elements = state.get("elements") or []
        observations = state.get("observations") or []
        has_sheet = any(el.get("role") in ("AXSheet", "AXDialog") for el in elements + observations)
        all_texts = " ".join(
            str(item.get("label") or item.get("value") or "")
            for item in (elements + observations)
            if item.get("role") in ("AXStaticText", "AXButton", "AXSheet", "AXDialog")
        ).lower()
        if has_sheet or any(k.lower() in all_texts for k in DUPLICATE_ALERT_KEYWORDS + ERROR_ALERT_KEYWORDS):
            return self._handle_modal_elements(state)
        return None

    def _extract_track_rows(self, state: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
        elements = state.get("elements") or []
        observations = state.get("observations") or []
        table_labels_low = {s.lower() for s in TRACK_TABLE_LABELS}
        scroll_labels_low = {s.lower() for s in ALBUM_SCROLL_LABELS}
        more_labels_low = {s.lower() for s in MORE_BUTTON_LABELS}

        table_el = None
        for el in elements:
            if el.get("role") == "AXTable" and (str(el.get("label") or "").lower() in table_labels_low or el.get("frame")):
                table_el = el
                if str(el.get("label") or "").lower() in table_labels_low:
                    break

        scroll_area = next(
            (
                item
                for item in observations + elements
                if item.get("role") == "AXScrollArea" and str(item.get("label") or "").lower() in scroll_labels_low
            ),
            None,
        )
        if not table_el:
            return None, scroll_area, []

        table_idx = table_el.get("element_index")
        tframe = table_el.get("frame") or {"x": 200.0, "y": 400.0, "w": 775.0, "h": 550.0}
        tx = float(tframe.get("x", 200.0))
        tw = float(tframe.get("w", 775.0))

        more_buttons = [
            el
            for el in elements
            if el.get("role") == "AXButton"
            and str(el.get("label") or "").strip().lower() in more_labels_low
            and el.get("parent_index") == table_idx
            and el.get("frame")
            and float(el["frame"].get("x", 0.0)) > tx + tw * 0.65
        ]
        if not more_buttons:
            more_buttons = [
                el
                for el in elements
                if el.get("role") == "AXButton"
                and str(el.get("label") or "").strip().lower() in more_labels_low
                and el.get("frame")
                and tx + tw * 0.65 < float(el["frame"].get("x", 0.0)) < tx + tw + 15
                and float(el["frame"].get("h", 0.0)) >= 25
            ]

        static_texts = [ob for ob in (observations + elements) if ob.get("role") == "AXStaticText" and ob.get("frame")]
        rows: list[dict[str, Any]] = []
        current_work_header: str | None = None
        for btn in sorted(more_buttons, key=lambda b: float(b["frame"]["y"])):
            bf = btn["frame"]
            by, bh, bx = float(bf["y"]), float(bf["h"]), float(bf["x"])
            bcy = by + bh / 2.0
            row_texts: list[str] = []
            duration_ms: int | None = None
            track_num: int | None = None

            for st in static_texts:
                sf = st["frame"]
                scy = float(sf["y"]) + float(sf["h"]) / 2.0
                sx = float(sf["x"])
                if abs(scy - bcy) > max(20.0, bh * 0.55) or sx < tx - 5 or sx > bx + 25:
                    continue
                val = str(st.get("label") or st.get("value") or "").replace("\ufffc", "").strip()
                if not val:
                    continue
                if sx < tx + 70 and re.fullmatch(r"\d{1,3}", val):
                    track_num = int(val)
                    continue
                parsed_dur = parse_duration_str_ms(val)
                if parsed_dur is not None and sx >= bx - 90:
                    duration_ms = parsed_dur
                    continue
                row_texts.append(val)

            if track_num is None and row_texts and not re.fullmatch(r"(?:光盘|光碟|disc|cd)\s*\d+", row_texts[0].strip(), re.I):
                current_work_header = " ".join(row_texts)

            rows.append(
                {
                    "more_token": btn["element_token"],
                    "frame": bf,
                    "center_y": bcy,
                    "track_num": track_num,
                    "texts": row_texts,
                    "duration_ms": duration_ms,
                    "work_header": current_work_header,
                }
            )
        return table_el, scroll_area, rows

    def _find_matching_row(
        self,
        state: dict[str, Any],
        target_title: str,
        target_duration_ms: int | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
        table_el, scroll_area, rows = self._extract_track_rows(state)
        best_row = None
        best_score = 0.0
        for row in rows:
            sc = self._score_row_match(row, target_title, target_duration_ms)
            if sc > best_score:
                best_score = sc
                best_row = row
        if best_score < 0.72:
            best_row = None
        return table_el, scroll_area, best_row, rows

    def _open_url_background(self, target_url: str, use_background: bool) -> None:
        if use_background:
            try:
                self._call("launch_app", {"bundle_id": "com.apple.Music", "urls": [target_url]}, timeout=8.0)
                return
            except Exception:
                pass
            subprocess.run(["open", "-g", target_url], check=False)
        else:
            subprocess.run(["open", target_url], check=False)

    def open_album_or_song(
        self,
        apple_url: str,
        apple_album_id: str | None,
        apple_catalog_id: str | None,
        expected_title: str,
        expected_duration_ms: int | None = None,
        force_reopen: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        if not force_reopen and apple_album_id and self.current_album_id == apple_album_id:
            try:
                st = self.get_state(max_elements=1500, timeout_ms=8000, max_depth=6)
                _, _, row, _ = self._find_matching_row(st, expected_title, expected_duration_ms)
                if row is not None and (self._is_row_in_window(row) or not st.get("truncated")):
                    return st, row
            except Exception:
                pass

        music_url = to_music_url(apple_url, apple_album_id, apple_catalog_id, storefront=self.storefront)
        self.press_escape(delivery_mode="background")

        def _try_open(target_url: str, use_background: bool) -> tuple[dict[str, Any], dict[str, Any] | None]:
            self._open_url_background(target_url, use_background=use_background)
            self.last_open_ts = time.monotonic()
            time.sleep(self.post_open_wait_s if use_background else 1.5)
            deadline = time.monotonic() + self.open_poll_timeout_s
            st_last: dict[str, Any] = {}
            while time.monotonic() < deadline:
                st_last = self.get_state(max_elements=1500, timeout_ms=8000, max_depth=6)
                modal = self._inspect_and_handle_alerts(st_last)
                if modal and modal.startswith("modal_error:"):
                    raise ModalOutcome("unavailable", modal)
                _, _, row, _ = self._find_matching_row(st_last, expected_title, expected_duration_ms)
                if row is not None and (self._is_row_in_window(row) or not st_last.get("truncated")):
                    return st_last, row
                if st_last.get("truncated"):
                    jxa_row = self._jxa_find_rows(expected_title, expected_duration_ms, wide=True)
                    if jxa_row is not None:
                        return st_last, jxa_row
                    if row is not None:
                        return st_last, row
                    break
                time.sleep(0.5)
            return st_last, None

        last_state, row = _try_open(music_url, use_background=True)
        if row is not None:
            self.current_album_id = apple_album_id
            return last_state, row

        song_url = f"music://music.apple.com/{self.storefront}/song/{apple_catalog_id}" if apple_catalog_id else None
        if song_url and song_url != music_url:
            last_state, row = _try_open(song_url, use_background=True)
            if row is not None:
                self.current_album_id = apple_album_id
                return last_state, row

        if not force_reopen:
            last_state, row = _try_open(song_url or music_url, use_background=False)
            if row is not None:
                self.current_album_id = apple_album_id
                return last_state, row

        return last_state, None

    def _find_playlist_menu_item(self, state: dict[str, Any], playlist_name: str) -> dict[str, Any] | None:
        elements = state.get("elements") or []
        norm_target = normalize_music_text(playlist_name)
        by_idx = {el["element_index"]: el for el in elements if "element_index" in el}
        add_labels_low = {s.lower() for s in ADD_TO_PLAYLIST_LABELS}
        all_pl_low = {s.lower() for s in ALL_PLAYLISTS_LABELS}

        def is_under_menubar(el: dict[str, Any]) -> bool:
            cur = el
            for _ in range(12):
                if cur.get("role") == "AXMenuBar":
                    return True
                p = cur.get("parent_index")
                if p is None or p not in by_idx:
                    return False
                cur = by_idx[p]
            return False

        add_menu_indices = {
            el["element_index"]
            for el in elements
            if el.get("role") == "AXMenu" and str(el.get("label") or "").strip().lower() in add_labels_low
        }

        candidates: list[tuple[int, dict[str, Any]]] = []
        seen_all_playlists_header = False
        for el in elements:
            if el.get("role") != "AXMenuItem":
                continue
            if add_menu_indices and el.get("parent_index") not in add_menu_indices:
                continue
            label = str(el.get("label") or "").strip()
            if label.lower() in all_pl_low:
                seen_all_playlists_header = True
                continue
            if not el.get("enabled", True):
                continue
            under_mb = is_under_menubar(el)
            if label == playlist_name:
                candidates.append(((10 if under_mb else 2) + (1 if seen_all_playlists_header else 0), el))
            elif normalize_music_text(label) == norm_target:
                candidates.append(((8 if under_mb else 0) + (1 if seen_all_playlists_header else 0), el))

        if candidates:
            candidates.sort(key=lambda x: (-x[0], -x[1]["element_index"]))
            return candidates[0][1]
        return None

    def add_open_track_to_playlist(
        self,
        expected_title: str,
        expected_duration_ms: int | None,
        playlist_name: str,
        *,
        allow_foreground_fallback: bool = True,
        retries: int = 3,
        initial_state: dict[str, Any] | None = None,
        initial_row: dict[str, Any] | None = None,
    ) -> str:
        if is_protected_playlist_name(playlist_name, self.protected_playlists):
            raise RuntimeError(f"SAFETY REFUSAL: Cannot add to protected playlist {playlist_name!r}")

        add_labels_low = {s.lower() for s in ADD_TO_PLAYLIST_LABELS}
        last_err: Exception | None = None
        for attempt in range(1, retries + 1):
            delivery_mode = "background" if (attempt < retries or not allow_foreground_fallback) else "foreground"
            try:
                if attempt > 1:
                    modal = self._inspect_and_handle_alerts()
                    self.press_escape(delivery_mode="background")
                    if modal == "already_present":
                        return "already_present"

                if attempt == 1 and initial_state is not None and initial_row is not None:
                    state = initial_state
                    row = initial_row
                else:
                    state = self.get_state(max_elements=1500, timeout_ms=8000, max_depth=6)
                    modal = self._inspect_and_handle_alerts(state)
                    if modal == "already_present":
                        return "already_present"
                    if modal and modal.startswith("modal_error:"):
                        raise ModalOutcome("unavailable", modal)
                    _, _, row, _ = self._find_matching_row(state, expected_title, expected_duration_ms)
                    if row is None or (state.get("truncated") and not self._is_row_in_window(row)):
                        row = self._jxa_find_rows(expected_title, expected_duration_ms, wide=True)
                    if row is None:
                        raise RuntimeError(f"Track row {expected_title!r} not found in Music.app trackTable")

                if row.get("jxa_table_idx") is not None:
                    if not self._jxa_click_more_and_playlist(int(row["jxa_table_idx"]), playlist_name):
                        raise RuntimeError(f"JXA popup add failed for {expected_title!r} -> {playlist_name!r}")
                    time.sleep(self.post_menu_click_wait_s)
                    post_modal = self._inspect_and_handle_alerts(check_main_window=False)
                    if post_modal == "already_present":
                        return "already_present"
                    if post_modal and post_modal.startswith("modal_error:"):
                        raise ModalOutcome("unavailable", post_modal)
                    return "added"

                pid, wid = self.ensure_window()
                try:
                    self._call("click", {"element_token": row["more_token"], "pid": pid, "delivery_mode": delivery_mode}, timeout=8.0)
                except Exception as click_exc:
                    if "element_outside_target_window" in str(click_exc):
                        jxa_row = self._jxa_find_rows(expected_title, expected_duration_ms, wide=True)
                        if jxa_row is not None and self._jxa_click_more_and_playlist(int(jxa_row["jxa_table_idx"]), playlist_name):
                            time.sleep(self.post_menu_click_wait_s)
                            post_modal = self._inspect_and_handle_alerts(check_main_window=False)
                            return "already_present" if post_modal == "already_present" else "added"
                    raise
                time.sleep(self.post_more_click_wait_s if attempt == 1 else 0.5)

                q_short = playlist_name.split("｜")[-1].split()[0] if "｜" in playlist_name else playlist_name
                menu_query = "|".join([*ADD_TO_PLAYLIST_LABELS, playlist_name, q_short])
                menu_state = self.get_state(max_elements=4000, timeout_ms=8000, query=menu_query, max_depth=12)
                pl_item = self._find_playlist_menu_item(menu_state, playlist_name)

                if pl_item is None:
                    sub_item = next(
                        (
                            el
                            for el in (menu_state.get("elements") or [])
                            if el.get("role") == "AXMenuItem" and str(el.get("label") or "").strip().lower() in add_labels_low
                        ),
                        None,
                    )
                    if sub_item:
                        self._call("click", {"element_token": sub_item["element_token"], "pid": pid, "delivery_mode": delivery_mode}, timeout=6.0)
                        time.sleep(0.25)
                        menu_state = self.get_state(max_elements=1500, timeout_ms=6000, query=menu_query, max_depth=12)
                        pl_item = self._find_playlist_menu_item(menu_state, playlist_name)

                if pl_item is not None:
                    self._call("click", {"element_token": pl_item["element_token"], "pid": pid, "delivery_mode": delivery_mode}, timeout=8.0)
                else:
                    self.press_escape(delivery_mode=delivery_mode)
                    time.sleep(0.15)
                    jxa_row = self._jxa_find_rows(expected_title, expected_duration_ms, wide=True)
                    if not (jxa_row is not None and self._jxa_click_more_and_playlist(int(jxa_row["jxa_table_idx"]), playlist_name)):
                        invoked = False
                        for song_lbl in SONG_MENU_LABELS:
                            for add_lbl in ADD_TO_PLAYLIST_LABELS:
                                try:
                                    self._call(
                                        "invoke_menu",
                                        {
                                            "pid": pid,
                                            "window_id": wid,
                                            "path": [song_lbl, add_lbl, playlist_name],
                                            "delivery_mode": "foreground" if (allow_foreground_fallback and attempt >= 2) else delivery_mode,
                                        },
                                        timeout=6.0,
                                    )
                                    invoked = True
                                    break
                                except Exception:
                                    continue
                            if invoked:
                                break
                        if not invoked:
                            raise RuntimeError(f"Could not invoke Add to Playlist menu for {playlist_name!r}")

                time.sleep(self.post_menu_click_wait_s)
                post_modal = self._inspect_and_handle_alerts(check_main_window=False)
                if post_modal == "already_present":
                    return "already_present"
                if post_modal and post_modal.startswith("modal_error:"):
                    raise ModalOutcome("unavailable", post_modal)
                return "added"

            except ModalOutcome as me:
                if me.kind == "already_present":
                    return "already_present"
                last_err = me
            except Exception as exc:
                last_err = exc
                self._log(f"Attempt {attempt}/{retries} failed ({expected_title!r} -> {playlist_name!r}): {exc}")
                time.sleep(0.35)

        self.press_escape(delivery_mode="background")
        raise RuntimeError(f"Failed UI add after {retries} attempts ({expected_title!r} -> {playlist_name!r}): {last_err}")


def create_music_driver(
    backend: str = "auto",
    *,
    storefront: str = "cn",
    verbose: bool = False,
    protected_playlists: set[str] | None = None,
) -> NativeAXMusicDriver:
    """Instantiate the best available macOS Music.app UI driver (`auto`, `native`, or `cua`)."""
    choice = (backend or "auto").strip().lower()
    if choice == "native":
        return NativeAXMusicDriver(storefront=storefront, verbose=verbose, protected_playlists=protected_playlists)
    if choice == "cua":
        return CuaMusicDriver(storefront=storefront, verbose=verbose, protected_playlists=protected_playlists)
    if choice == "auto":
        cua_bin = find_cua_driver_binary()
        if cua_bin:
            return CuaMusicDriver(
                cua_binary=cua_bin,
                storefront=storefront,
                verbose=verbose,
                protected_playlists=protected_playlists,
            )
        return NativeAXMusicDriver(storefront=storefront, verbose=verbose, protected_playlists=protected_playlists)
    raise ValueError(f"Unsupported backend {backend!r}; expected auto, native, or cua")
