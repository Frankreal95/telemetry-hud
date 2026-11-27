"""End-to-end stdio MCP protocol tests for hud_server.py (portable)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
SERVER_SCRIPT = ROOT / "server" / "hud_server.py"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_parser_and_pricing import write_synthetic_session


class TestMcpStdio(unittest.TestCase):
    def test_mcp_stdio_roundtrip(self) -> None:
        async def run_check() -> None:
            with tempfile.TemporaryDirectory() as data_dir, tempfile.TemporaryDirectory() as brain_dir:
                write_synthetic_session(Path(brain_dir), "conv-stdio-001")

                env = dict(os.environ)
                env["TELEMETRY_HUD_DATA_DIR"] = data_dir
                env["TELEMETRY_HUD_BRAIN_DIR"] = brain_dir

                params = StdioServerParameters(
                    command=sys.executable,
                    args=[str(SERVER_SCRIPT), f"--data_dir={data_dir}", f"--brain_dir={brain_dir}"],
                    env=env,
                )
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        resources_res = await session.list_resources()
                        res_by_uri = {str(r.uri): r for r in resources_res.resources}
                        self.assertIn("ui://telemetry-hud/app.html", res_by_uri)
                        ui_res = res_by_uri["ui://telemetry-hud/app.html"]
                        self.assertEqual(ui_res.mimeType, "text/html;profile=mcp-app")

                        read_res = await session.read_resource("ui://telemetry-hud/app.html")
                        html = read_res.contents[0].text
                        self.assertIn("<html", html.lower())
                        self.assertNotIn('<script src="http', html.lower())
                        self.assertNotIn('<link href="http', html.lower())

                        tools_res = await session.list_tools()
                        tools_by_name = {t.name: t for t in tools_res.tools}
                        self.assertIn("open_dashboard", tools_by_name)
                        open_tool = tools_by_name["open_dashboard"]
                        meta = getattr(open_tool, "meta", None) or {}
                        self.assertEqual(meta.get("ui", {}).get("resourceUri"), "ui://telemetry-hud/app.html")
                        entrypoints = meta.get("com.google.antigravity/ui", {}).get("entrypoints", [])
                        types = {ep.get("type") for ep in entrypoints}
                        self.assertEqual(types, {"aux_pane", "global"})

                        dash_res = await session.call_tool("open_dashboard", {})
                        self.assertFalse(dash_res.isError)
                        dash_data = dash_res.structuredContent or json.loads(dash_res.content[0].text)
                        self.assertIn("overview", dash_data)
                        self.assertGreater(dash_data["overview"]["kpis"]["cache_hit_rate"], 0.0)

                        ov_res = await session.call_tool("get_overview", {"days": 0})
                        self.assertFalse(ov_res.isError)

                        pr_res = await session.call_tool("get_pricing", {})
                        self.assertFalse(pr_res.isError)

                        save_res = await session.call_tool(
                            "save_pricing",
                            {"pricing": {"default": {"input": 1.5, "cache_read": 0.15, "output": 6.0}}},
                        )
                        self.assertFalse(save_res.isError)
                        save_data = save_res.structuredContent or json.loads(save_res.content[0].text)
                        self.assertTrue(save_data.get("saved"))

        asyncio.run(run_check())


if __name__ == "__main__":
    unittest.main()
