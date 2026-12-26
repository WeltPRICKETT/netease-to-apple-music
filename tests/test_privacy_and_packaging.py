"""Repository-wide privacy, portability, and cross-agent packaging audit tests."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_REPO_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hardcoded_macos_home_path", re.compile(r"/Users/[A-Za-z0-9._-]+/")),
    ("raw_cookie_assignment", re.compile(r"MUSIC_U=[A-Za-z0-9]{20,}")),
)


class TestPrivacyAndPackaging(unittest.TestCase):
    def test_required_cross_agent_files_exist(self) -> None:
        required = (
            REPO_ROOT / "README.md",
            REPO_ROOT / "SPEC.md",
            REPO_ROOT / "AGENTS.md",
            REPO_ROOT / "LICENSE",
            REPO_ROOT / "pyproject.toml",
            REPO_ROOT / "bin/ncm2am",
            REPO_ROOT / "scripts/install.py",
            REPO_ROOT / "skills/netease-to-apple-music/SKILL.md",
            REPO_ROOT / "skills/netease-to-apple-music/agents/openai.yaml",
            REPO_ROOT / ".agents/skills/netease-to-apple-music/SKILL.md",
        )
        for path in required:
            self.assertTrue(path.is_file(), f"Missing required repo file: {path}")

    def test_no_hardcoded_user_paths_or_tokens_in_repo(self) -> None:
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part in {".git", "__pycache__", ".venv", "dist", "build"} for part in path.parts):
                continue
            if path.suffix in {".pyc", ".png", ".jpg", ".sqlite3", ".binarycookies"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for label, pat in FORBIDDEN_REPO_PATTERNS:
                if path.name == "test_privacy_and_packaging.py":
                    continue
                self.assertIsNone(
                    pat.search(text),
                    f"Forbidden pattern {label!r} found in {path.relative_to(REPO_ROOT)}",
                )

    def test_skill_frontmatter_valid_for_antigravity_and_codex(self) -> None:
        skill_text = (REPO_ROOT / "skills/netease-to-apple-music/SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---\n"))
        self.assertIn("name: netease-to-apple-music", skill_text)
        self.assertIn("description:", skill_text)

        openai_yaml = (REPO_ROOT / "skills/netease-to-apple-music/agents/openai.yaml").read_text(encoding="utf-8")
        self.assertIn("display_name:", openai_yaml)
        self.assertIn("short_description:", openai_yaml)
        self.assertIn("default_prompt:", openai_yaml)


if __name__ == "__main__":
    unittest.main()
