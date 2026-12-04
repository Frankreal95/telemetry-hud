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

                for source in ("CODEX", "CLAUDE", "CLAUDE_ADVISOR"):
                    env[f"TELEMETRY_HUD_{source}_DIR"] = str(Path(data_dir) / source)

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
                        signatures = {
                            "open_dashboard": {"conversation_id", "days", "window"},
                            "get_overview": {"days", "model_filter"},
                            "get_conversation_detail": {"conversation_id"},
                            "get_pricing": set(), "save_pricing": {"pricing"},
                            "get_usage_cockpit": {"window"},
                            "poll_usage_delta": {"since_seq", "window", "last_bucket_minute"},
                        }
                        self.assertEqual({n: set(t.inputSchema["properties"]) for n, t in tools_by_name.items()}, signatures)
                        open_tool = tools_by_name["open_dashboard"]
                        meta = getattr(open_tool, "meta", None) or {}
                        self.assertEqual(meta.get("ui", {}).get("resourceUri"), "ui://telemetry-hud/app.html")
                        entrypoints = meta.get("com.google.antigravity/ui", {}).get("entrypoints", [])
                        types = {ep.get("type") for ep in entrypoints}
                        self.assertEqual(types, {"aux_pane", "global"})

                        dash_res = await session.call_tool("open_dashboard", {"days": 0})
                        self.assertFalse(dash_res.isError)
                        dash_data = dash_res.structuredContent or json.loads(dash_res.content[0].text)
                        self.assertEqual(json.loads(dash_res.content[0].text), dash_data)
                        self.assertIn("overview", dash_data)
                        self.assertGreater(dash_data["overview"]["kpis"]["cache_hit_rate"], 0.0)

                        self.assertEqual(set(dash_data), {
                            "selected_detail", "selected_conversation_id", "pricing", "cockpit", "overview", "summary"
                        })
                        async def call(name, **kwargs):
                            result = await session.call_tool(name, kwargs)
                            self.assertFalse(result.isError)
                            return result.structuredContent or json.loads(result.content[0].text)

                        detail = await call("get_conversation_detail", conversation_id="conv-stdio-001")
                        golden = json.loads((ROOT / "tests/fixtures/ag_dashboard.json").read_text())
                        def assert_snapshot(value, expected):
                            if isinstance(expected, dict):
                                for k, v in expected.items():
                                    with self.subTest(field=k):
                                        assert_snapshot(value[k], v)
                            elif isinstance(expected, list):
                                self.assertEqual(len(value), len(expected))
                                for item, reference in zip(value, expected):
                                    assert_snapshot(item, reference)
                            else:
                                self.assertEqual(value, expected)
                        for field, expected in golden.items():
                            assert_snapshot(dash_data[field], expected)
                        self.assertEqual(detail, dash_data["selected_detail"])
                        self.assertEqual(dash_data["selected_conversation_id"], "conv-stdio-001")
                        self.assertEqual(detail["skill_counts"], {"auth-audit": 1})
                        self.assertEqual([s["total_input"] for s in detail["steps"]], [18500, 22100])
                        overview = await call("get_overview", days=0)
                        self.assertEqual(overview, dash_data["overview"])
                        self.assertEqual(overview["kpis"]["total_cache_read_tokens"], 20300)
                        self.assertEqual(set(overview), {"days", "model_filter", "available_models", "kpis",
                            "cache_diagnostics", "daily_series", "model_breakdown", "tool_stats",
                            "skill_subagent_stats", "conversations"})
                        cockpit = await call("get_usage_cockpit", window="24h")
                        self.assertTrue({"summary", "hours_24", "heatmap_7x24", "activity", "coverage",
                            "top_peaks", "claude_rate_limit", "codex_rate_limit", "claude_rolling_5h"} <= cockpit.keys())
                        delta = await call("poll_usage_delta", since_seq=cockpit["seq"],
                                           last_bucket_minute=cockpit["bucket_minute"])
                        self.assertTrue(delta["unchanged"])
                        self.assertEqual(set(delta), {"unchanged", "seq", "bucket_minute", "activity",
                                                      "zst_done", "zst_failed", "zst_total"})
                        self.assertEqual(set(await call("poll_usage_delta")), {"unchanged", "cockpit"})
                        self.assertEqual(set(await call("get_pricing")), {"pricing", "defaults"})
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
                        self.assertEqual(set(save_data), {"saved", "pricing"})
                        self.assertEqual((await call("get_pricing"))["pricing"]["default"]["input"], 1.5)

        asyncio.run(run_check())


if __name__ == "__main__":
    unittest.main()
