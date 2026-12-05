"""Exercise the desktop CLI and HTTP bridge without any site-packages."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from server import desktop
from server.ledger import UsageLedger
from tests.test_parser_and_pricing import write_synthetic_session


ROOT = Path(__file__).resolve().parents[1]
TOKEN_SCRIPT = re.compile(r'<script>window\.__TELEMETRY_DESKTOP_TOKEN__ = "([\w-]+)";</script>')


class DesktopHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.data = root / "data"
        cls.brain = root / "private-source"
        write_synthetic_session(cls.brain, "desktop-session")
        env = dict(os.environ, TELEMETRY_HUD_DATA_DIR=str(cls.data), TELEMETRY_HUD_BRAIN_DIR=str(cls.brain))
        for source in ("CODEX", "CLAUDE", "CLAUDE_ADVISOR"):
            env[f"TELEMETRY_HUD_{source}_DIR"] = str(root / source)
        # -S prevents the desktop path from silently depending on the MCP test environment.
        process = subprocess.Popen([sys.executable, "-B", "-S", str(ROOT / "desktop.py"), "--no-open", "--port", "0"],
                                   cwd=root, env=env, stdout=subprocess.PIPE, text=True)
        cls.addClassCleanup(process.stdout.close)
        cls.addClassCleanup(process.wait, 5)
        cls.addClassCleanup(process.terminate)
        match = re.search(r"http://127\.0\.0\.1:(\d+)/", process.stdout.readline())
        if not match:
            raise RuntimeError("The stdlib-only desktop CLI did not report a loopback URL")
        cls.port = int(match[1])
        status, _, page = cls.request("GET", "/")
        bootstrap = TOKEN_SCRIPT.search(page)
        if status != 200 or not bootstrap:
            raise RuntimeError("Desktop bootstrap was not served")
        cls.token = bootstrap[1]

    @classmethod
    def request(cls, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", cls.port, timeout=10)
        try:
            conn.request(method, path, body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.headers, response.read().decode()
        finally:
            conn.close()

    def post(self, tool, args, token=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Telemetry-Token"] = token
        status, _, body = self.request("POST", "/api/tool/" + tool, json.dumps(args), headers)
        return status, json.loads(body)

    def test_bootstrap_and_static_mcp_policy(self):
        code, headers, page = self.request("GET", "/")
        self.assertEqual(code, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
        self.assertIn("connect-src 'self'", desktop.CSP_META.search(page)[1])
        scripts = list(re.finditer(r"<script\b[^>]*>", page, re.I))
        self.assertEqual(scripts[0].start(), TOKEN_SCRIPT.search(page).start())
        self.assertGreater(len(scripts), 1)
        self.assertTrue(re.fullmatch(r"[\w-]{32}", self.token))
        static = (ROOT / "server/app.html").read_text(encoding="utf-8")
        policy = desktop.CSP_META.search(static)[1]
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("connect-src", policy)
        self.assertFalse(self.token in static)
        self.assertNotRegex(static, TOKEN_SCRIPT)

    def test_open_dashboard_requires_this_launch_token(self):
        for token in (None, self.token + "x", "wrong"):
            with self.subTest(token_present=token is not None):
                code, data = self.post("open_dashboard", {}, token)
                self.assertEqual(code, 403)
                self.assertIs(data["ok"], False)

    def test_open_dashboard_and_tool_results(self):
        code, data = self.post("open_dashboard", {"days": 0}, self.token)
        self.assertEqual(code, 200)
        self.assertIs(data["ok"], True)
        dashboard = data["result"]
        self.assertEqual(dashboard["selected_conversation_id"], "desktop-session")
        self.assertGreater(dashboard["overview"]["kpis"]["total_cache_read_tokens"], 0)
        self.assertEqual(self.post("get_overview", {"days": 0}, self.token)[1]["result"], dashboard["overview"])
        self.assertEqual(self.post("get_conversation_detail", {"conversation_id": "desktop-session"}, self.token)
                         [1]["result"], dashboard["selected_detail"])
        cockpit = self.post("get_usage_cockpit", {"window": "7d"}, self.token)[1]["result"]
        self.assertEqual(cockpit["window"], "7d")
        delta = self.post("poll_cockpit", {"since_seq": cockpit["seq"], "window": "7d",
                                          "last_bucket_minute": cockpit["bucket_minute"]}, self.token)[1]["result"]
        self.assertIn("unchanged", delta)

    def test_unknown_tools_are_not_exposed(self):
        for tool in ("unknown", "get_pricing", "save_pricing", "poll_usage_delta", "_get_ledger"):
            with self.subTest(tool=tool):
                code, data = self.post(tool, {}, self.token)
                self.assertEqual(code, 404)
                self.assertIs(data["ok"], False)
        self.assertEqual(self.post("unknown", {})[0], 404)

    def test_update_pricing_and_invalid_requests(self):
        for tool, args in (("update_pricing", []), ("update_pricing", {"pricing": "bad"}),
                           ("get_overview", {"days": "all"}), ("get_conversation_detail", {})):
            self.assertEqual(self.post(tool, args, self.token)[0], 400)
        self.assertEqual(self.request("POST", "/api/tool/open_dashboard", "{", {"X-Telemetry-Token": self.token})[0], 400)
        rates = {"default": {"input": 0.75, "cache_read": 0.1, "output": 2}}
        code, data = self.post("update_pricing", {"pricing": rates}, self.token)
        self.assertEqual(code, 200)
        self.assertTrue(data["result"]["saved"])
        self.assertEqual(self.post("open_dashboard", {}, self.token)[1]["result"]["pricing"]["default"], rates["default"])
        self.assertEqual(json.loads((self.data / "pricing.json").read_text())["default"], rates["default"])

    def test_private_values_stay_out_of_desktop_files(self):
        self.assertEqual(self.post("open_dashboard", {"days": 0}, self.token)[0], 200)
        with closing(sqlite3.connect(self.data / "usage_ledger.sqlite")) as db:
            keys = db.execute("SELECT path FROM file_cursors").fetchall()
        self.assertTrue(keys)
        self.assertTrue(all(re.fullmatch(r"[a-f0-9]{64}", key) for key, in keys))
        for path in self.data.iterdir():
            content = path.read_bytes()
            for private in (os.fsencode(self.brain), self.token.encode(), b"Refactor OAuth2 PKCE token refresh"):
                self.assertFalse(private in content, path.name)

    def test_bootstrap_rejects_foreign_host_and_api_rejects_foreign_origin(self):
        self.assertEqual(self.request("GET", "/", headers={"Host": "untrusted.invalid"})[0], 403)
        headers = {"Origin": "https://untrusted.invalid", "X-Telemetry-Token": self.token}
        self.assertEqual(self.request("POST", "/api/tool/open_dashboard", "{}", headers)[0], 403)


class DesktopWindowTests(unittest.TestCase):
    def test_each_listener_has_its_own_token_and_loopback_address(self):
        with desktop.DesktopServer() as first, desktop.DesktopServer() as second:
            self.assertEqual(first.server_address[0], "127.0.0.1")
            self.assertFalse(first.token == second.token)

    def test_windows_install_locations_and_linux_path(self):
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, {"LOCALAPPDATA": "apps"}, clear=True), \
                patch.object(desktop.shutil, "which", return_value=None):
            self.assertEqual(list(desktop._browser_candidates()), [
                Path("apps/Google/Chrome/Application/chrome.exe"),
                Path("apps/Microsoft/Edge/Application/msedge.exe"),
                Path("apps/BraveSoftware/Brave-Browser/Application/brave.exe"),
            ])
        available = {"google-chrome": "bin/chrome", "microsoft-edge": "bin/edge", "brave-browser": "bin/brave"}
        with patch.object(sys, "platform", "linux"), patch.object(desktop.shutil, "which", side_effect=available.get):
            self.assertEqual(list(desktop._browser_candidates()), [Path(path) for path in available.values()])

    def test_app_window_and_default_browser_fallback(self):
        url = "http://127.0.0.1:8765/"
        with patch.object(desktop, "_browser_candidates", return_value=[Path(sys.executable)]), \
                patch.object(desktop.subprocess, "Popen") as launch, patch.object(desktop.webbrowser, "open") as fallback:
            desktop.open_window(url)
            self.assertEqual(launch.call_args.args[0], [sys.executable, "--app=" + url, "--window-size=1180,820"])
            fallback.assert_not_called()
            launch.side_effect = OSError("Unable to launch")
            desktop.open_window(url)
            fallback.assert_called_once_with(url)
        with patch.object(desktop, "_browser_candidates", return_value=[]), patch.object(desktop.webbrowser, "open") as fallback:
            desktop.open_window(url)
            fallback.assert_called_once_with(url)


class LedgerPrivacyTests(unittest.TestCase):
    def test_legacy_cursor_preserves_its_offset_when_reopened(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = UsageLedger(tmp)
            with closing(ledger._connect()) as db, db:
                db.execute("INSERT INTO file_cursors(path, byte_offset) VALUES(?, ?)", ("fixture/source.jsonl", 417))
            ledger = UsageLedger(tmp)
            with closing(ledger._connect()) as db:
                rows = db.execute("SELECT path,byte_offset FROM file_cursors").fetchall()
            self.assertEqual(len(rows), 1)
            key, offset = rows[0]
            self.assertRegex(key, r"^[a-f0-9]{64}$")
            self.assertEqual(offset, 417)
