"""Unit tests for CLI parser, Stdio MCP JSON-RPC protocol, and installer idempotency."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import install as installer  # noqa: E402
from ncm2am.cli import build_parser  # noqa: E402
from ncm2am.mcp_server import TOOLS, handle_jsonrpc_message  # noqa: E402


class TestCliAndMcp(unittest.TestCase):
    def test_cli_subcommands_parse_cleanly(self) -> None:
        parser = build_parser()
        ns = parser.parse_args(["migrate", "--dry-run", "--storefront", "us", "--liked-mode", "single", "--backend", "native"])
        self.assertEqual(ns.command, "migrate")
        self.assertTrue(ns.dry_run)
        self.assertEqual(ns.storefront, "us")
        self.assertEqual(ns.liked_mode, "single")
        self.assertEqual(ns.backend, "native")

        ns_mcp = parser.parse_args(["mcp"])
        self.assertEqual(ns_mcp.command, "mcp")

    def test_mcp_protocol_lifecycle_and_tools_list(self) -> None:
        init_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "ncm2am")

        self.assertIsNone(handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))

        list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertEqual(tool_names, {t["name"] for t in TOOLS})
        self.assertIn("ncm2am_doctor", tool_names)
        self.assertIn("ncm2am_list_playlists", tool_names)

        unknown = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 3, "method": "no/such/method"})
        self.assertEqual(unknown["error"]["code"], -32601)

        with mock.patch("ncm2am.mcp_server.doctor_report", return_value={"ready_for_migration": True}):
            call_resp = handle_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ncm2am_doctor", "arguments": {}}}
            )
            self.assertFalse(call_resp["result"]["isError"])
            body = json.loads(call_resp["result"]["content"][0]["text"])
            self.assertTrue(body["ready_for_migration"])

    def test_installer_json_and_codex_toml_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agy_cfg = str(Path(tmp) / "mcp_config.json")
            codex_toml = str(Path(tmp) / "config.toml")

            self.assertTrue(installer.ensure_json_mcp(agy_cfg, "/usr/bin/python3", "/usr/bin"))
            self.assertFalse(installer.ensure_json_mcp(agy_cfg, "/usr/bin/python3", "/usr/bin"))
            data = json.loads(Path(agy_cfg).read_text(encoding="utf-8"))
            self.assertIn("ncm2am", data["mcpServers"])
            self.assertTrue(installer.remove_json_mcp(agy_cfg))
            self.assertNotIn("ncm2am", json.loads(Path(agy_cfg).read_text(encoding="utf-8"))["mcpServers"])

            self.assertTrue(installer.ensure_codex_toml_mcp(codex_toml, "/usr/bin/python3", "/usr/bin"))
            self.assertFalse(installer.ensure_codex_toml_mcp(codex_toml, "/usr/bin/python3", "/usr/bin"))
            self.assertIn("[mcp_servers.ncm2am]", Path(codex_toml).read_text(encoding="utf-8"))
            self.assertTrue(installer.remove_codex_toml_mcp(codex_toml))
            self.assertNotIn("[mcp_servers.ncm2am]", Path(codex_toml).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
