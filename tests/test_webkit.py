"""Verify geometry and DOM identity through a local MCP Apps host protocol fixture."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from server.ledger import UsageLedger
from server.parser import project_overview
from tests.test_parser_and_pricing import write_synthetic_session

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "darwin", "Uses the macOS system WebKit renderer")
class WebKitTests(unittest.TestCase):
    def test_render_and_live_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            write_synthetic_session(data / "brain", "ui-session")
            ledger = UsageLedger(data, data/"brain", data/"cc", data/"cx", data/"advisor", False)
            ledger.sync_active()
            cockpit = ledger.query_cockpit("24h", ledger.pricing)
            for engine, state in zip(("antigravity","codex","claude"),("cooking","simmering","idle")):
                cockpit["activity"]["engines"][engine]["state"] = state
            for engine, rate in zip(("antigravity","codex","claude"),(.22,.55,.9229)):
                cockpit["summary"]["by_engine"][engine]["input_cache_read_rate"] = rate
            cockpit["codex_rate_limit"].update(sampled_at="12:00",window_minutes=300,used_percent=32,resets_at=1)
            future = int(time.time()) + 86400
            cockpit["codex_rate_limit"]["secondary"] = dict(window_minutes=10080, used_percent=75, resets_at=future)
            cockpit["claude_rate_limit"].update(sampled_at="12:00", five_hour_percent=0, five_hour_resets_at=future,
                                              seven_day_percent=90, seven_day_resets_at=future)
            payload = dict(cockpit=cockpit, overview=project_overview(ledger.sessions.values(),0),
                           selected_detail=ledger.sessions["ui-session"], pricing=ledger.pricing)
            app = (ROOT/"server/app.html").read_text()
            host = (ROOT/"tests/webkit_host.html").read_text()
            escape = lambda value: json.dumps(value).replace("</","<\\/")
            (data/"host.html").write_text(host.replace("APP_SOURCE",escape(app)).replace("DASHBOARD",escape(payload)))
            exe = data/"probe"
            subprocess.run(["clang", "-Wno-deprecated-declarations", str(ROOT/"tests/webkit_probe.m"),
                            "-framework","Cocoa","-framework","WebKit","-framework","UniformTypeIdentifiers","-o",str(exe)], check=True)
            cases = [(width, []) for width in (1280, 1100, 600, 380)]
            # A persistent scrollbar puts the Chinese upload control at the end of its row.
            cases.append((380, ["-AppleShowScrollBars", "Always", "-AppleLanguages", "(zh-CN)"]))
            for width, preferences in cases:
                with self.subTest(width=width, preferences=preferences):
                    run = subprocess.run([str(exe),str(data/"host.html"),str(width), *preferences],
                                         capture_output=True,text=True,check=True,timeout=15)
                    result = json.loads(run.stdout)
                    self.assertNotIn("error",result)
                    for check, value in result.items():
                        self.assertTrue(value,check)
