#!/usr/bin/env python3
"""Static checks for the official Playwright Firefox MCP configuration."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class FirefoxMcpConfig(unittest.TestCase):
    def test_opencode_config_uses_official_playwright_firefox(self) -> None:
        cfg = json.loads((ROOT / ".opencode" / "opencode.json").read_text(encoding="utf-8"))
        servers = cfg.get("mcp", {}).get("servers", {})
        self.assertIn("firefox-browser", servers)
        self.assertNotIn("ctf-session-controller", servers)
        srv = servers["firefox-browser"]
        self.assertEqual(srv["type"], "local")
        cmd = srv["command"]
        self.assertIn("@playwright/mcp@0.0.88", cmd)
        self.assertIn("--browser", cmd)
        self.assertEqual(cmd[cmd.index("--browser") + 1], "firefox")
        self.assertIn("--user-data-dir", cmd)
        self.assertIn("/root/.ctf-tools/firefox-mcp-profile", cmd)
        self.assertIn("DISPLAY=:0", cmd)
        self.assertIn("-u", cmd)
        self.assertIn("XDG_RUNTIME_DIR", cmd)
        self.assertNotIn("--headless", cmd)

    def test_setup_sh_generates_firefox_mcp(self) -> None:
        text = (ROOT / "scripts" / "setup.sh").read_text(encoding="utf-8")
        self.assertIn("firefox-browser", text)
        self.assertIn("@playwright/mcp@0.0.88", text)
        self.assertIn("--browser", text)
        self.assertNotIn("mcp_session_server.py", text)
        self.assertNotIn("ctf-session-controller", text)

    def test_old_custom_controller_removed(self) -> None:
        for name in ("session_controller.py", "mcp_session_server.py",
                     "start_shared_desktop.sh"):
            self.assertFalse((ROOT / "scripts" / name).exists(), name)
        self.assertFalse((ROOT / "tests" / "test_session_controller.py").exists())


if __name__ == "__main__":
    unittest.main()
