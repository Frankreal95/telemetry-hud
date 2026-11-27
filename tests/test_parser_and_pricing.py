"""Unit tests for parser.py and pricing.py (100% synthetic, portable)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.parser import load_conversation_detail, load_overview, parse_conversation
from server.pricing import calculate_cost, get_default_pricing, load_pricing, save_pricing


def write_synthetic_session(brain_dir: Path, conv_id: str = "conv-synth-001") -> Path:
    """Write a realistic multi-turn synthetic transcript for portable testing."""
    log_dir = brain_dir / conv_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tpath = log_dir / "transcript.jsonl"
    lines = [
        json.dumps({
            "type": "USER_INPUT",
            "content": "Refactor OAuth2 PKCE token refresh and run unit tests",
            "created_at": "2026-11-26T10:00:00Z",
        }),
        json.dumps({
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "model": "gemini-4-hydrogen-medium",
            "input_tokens": 18500,
            "cache_read_tokens": 0,
            "output_tokens": 220,
            "created_at": "2026-11-26T10:00:02Z",
            "status": "DONE",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": "/repo/auth/pkce.py"}},
                {"name": "read_file", "args": {"Path": "/repo/skills/auth-audit/SKILL.md"}},
            ],
        }),
        json.dumps({"type": "GENERIC", "status": "DONE", "created_at": "2026-11-26T10:00:03Z"}),
        json.dumps({"type": "GENERIC", "status": "DONE", "created_at": "2026-11-26T10:00:03Z"}),
        json.dumps({
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "model": "gemini-4-hydrogen-medium",
            "input_tokens": 1800,
            "cache_read_tokens": 20300,
            "output_tokens": 410,
            "created_at": "2026-11-26T10:00:18Z",
            "status": "DONE",
            "tool_calls": [
                {"name": "edit_file", "args": {"Path": "/repo/auth/pkce.py"}},
                {"name": "run_command", "args": {"CommandLine": "pytest tests/test_auth.py"}},
            ],
        }),
        json.dumps({"type": "GENERIC", "status": "DONE", "created_at": "2026-11-26T10:00:19Z"}),
        json.dumps({"type": "GENERIC", "status": "DONE", "created_at": "2026-11-26T10:00:22Z", "content": "Command exited with code 0."}),
    ]
    tpath.write_text("\n".join(lines), encoding="utf-8")
    return tpath


class TestParserAndPricing(unittest.TestCase):
    def test_synthetic_session_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = write_synthetic_session(Path(tmp))
            pricing = get_default_pricing()
            conv = parse_conversation(tpath, pricing)
            self.assertIsNotNone(conv)
            assert conv is not None
            self.assertGreater(conv["cache_read_tokens"], 0)
            self.assertGreater(conv["input_tokens"], 0)
            self.assertGreater(conv["output_tokens"], 0)
            self.assertGreater(conv["cache_hit_rate"], 0.0)
            self.assertLessEqual(conv["cache_hit_rate"], 1.0)
            self.assertEqual(conv["tool_call_count"], 4)
            self.assertEqual(conv["skill_counts"], {"auth-audit": 1})

    def test_edge_cases_malformed_zero_drop_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp)
            log_dir = bdir / "conv-edge-1" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            tpath = log_dir / "transcript.jsonl"
            lines = [
                "",
                "{not valid json",
                json.dumps({"type": "USER_INPUT", "content": "Edge case   multiline\ntitle"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "created_at": "2026-11-22T00:00:00Z",
                    "status": "DONE",
                    "tool_calls": [{"name": "read_file", "args": {"Path": "/x/skills/plugin/SKILL.md"}}],
                }),
                json.dumps({"type": "GENERIC", "status": "DONE", "created_at": "2026-11-22T00:00:02Z"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 2,
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 2000,
                    "cache_read_tokens": 8000,
                    "output_tokens": 100,
                    "created_at": "2026-11-22T00:00:05Z",
                    "status": "DONE",
                    "tool_calls": [{"name": "run_command", "args": {}}],
                }),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 3,
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 16000,
                    "cache_read_tokens": 4000,
                    "output_tokens": 200,
                    "created_at": "2026-11-22T00:00:10Z",
                    "status": "DONE",
                    "tool_calls": [{"name": "invoke_subagent", "args": {}}],
                }),
                json.dumps({"type": "GENERIC", "status": "ERROR", "created_at": "2026-11-22T00:00:12Z"}),
            ]
            tpath.write_text("\n".join(lines), encoding="utf-8")

            pricing = get_default_pricing()
            ov = load_overview(bdir, pricing, days=0)
            self.assertEqual(ov["kpis"]["conversation_count"], 1)
            self.assertEqual(ov["kpis"]["error_count"], 1)
            self.assertAlmostEqual(ov["kpis"]["execution_success_rate"], 0.5)
            self.assertEqual(ov["skill_subagent_stats"]["subagent_calls"], 1)
            self.assertEqual(ov["skill_subagent_stats"]["skills"], [{"name": "plugin", "activations": 1}])

            detail = load_conversation_detail(bdir, pricing, "conv-edge-1")
            self.assertEqual(detail["title"], "Edge case multiline title")
            self.assertEqual(len(detail["steps"]), 3)
            self.assertFalse(detail["steps"][0]["cache_drop"])
            self.assertTrue(detail["steps"][2]["cache_drop"])

    def test_pricing_persistence_and_calculation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom = {"gemini-4-neon": {"input": 2.0, "cache_read": 0.2, "output": 8.0}}
            saved = save_pricing(tmp, custom)
            self.assertIn("default", saved)
            reloaded = load_pricing(tmp)
            self.assertEqual(reloaded["gemini-4-neon"]["input"], 2.0)
            cost, savings = calculate_cost("gemini-4-neon-medium", 500_000, 500_000, 100_000, reloaded)
            self.assertAlmostEqual(cost, 1.9, places=6)
            self.assertAlmostEqual(savings, 0.9, places=6)

    def test_running_not_error_and_one_to_one_tool_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp)
            log_dir = bdir / "conv-attr-1" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            tpath = log_dir / "transcript.jsonl"
            lines = [
                json.dumps({"type": "USER_INPUT", "content": "Test 1:1 tool attribution and RUNNING"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 10000,
                    "cache_read_tokens": 0,
                    "output_tokens": 100,
                    "created_at": "2026-11-27T00:00:00Z",
                    "status": "DONE",
                    "tool_calls": [
                        {"name": "update_focus", "args": {}},
                        {"name": "edit_file", "args": {}},
                        {"name": "run_command", "args": {}},
                    ],
                }),
                json.dumps({"type": "GENERIC", "status": "DONE", "created_at": "2026-11-27T00:00:01Z", "content": "OK"}),
                json.dumps({"type": "GENERIC", "status": "ERROR", "created_at": "2026-11-27T00:00:02Z", "content": "target not found"}),
                json.dumps({"type": "GENERIC", "status": "RUNNING", "created_at": "2026-11-27T00:00:03Z", "content": "Tool is running as a background task"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 2,
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 1000,
                    "cache_read_tokens": 10000,
                    "output_tokens": 50,
                    "created_at": "2026-11-27T00:00:10Z",
                    "status": "DONE",
                    "tool_calls": [{"name": "run_command", "args": {}}],
                }),
                json.dumps({"type": "GENERIC", "status": "DONE", "created_at": "2026-11-27T00:00:12Z", "content": "Command exited with code 1."}),
            ]
            tpath.write_text("\n".join(lines), encoding="utf-8")

            ov = load_overview(bdir, get_default_pricing(), days=0)
            self.assertEqual(ov["kpis"]["error_count"], 1)
            self.assertEqual(ov["kpis"]["background_task_count"], 1)
            self.assertEqual(ov["kpis"]["nonzero_exit_count"], 1)
            self.assertAlmostEqual(ov["kpis"]["execution_success_rate"], 2 / 3, places=4)

            by_tool = {t["name"]: t for t in ov["tool_stats"]}
            self.assertEqual(by_tool["update_focus"]["errors"], 0)
            self.assertEqual(by_tool["edit_file"]["errors"], 1)
            self.assertEqual(by_tool["run_command"]["errors"], 0)
            self.assertEqual(by_tool["run_command"]["nonzero_exits"], 1)

    def test_cache_drop_reasons_and_diagnostics_sum(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp)
            log_dir = bdir / "conv-drop-1" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            tpath = log_dir / "transcript.jsonl"
            lines = [
                json.dumps({"type": "USER_INPUT", "content": "Test cache drop reasons", "created_at": "2026-11-27T00:00:00Z"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 1,
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 20000,
                    "cache_read_tokens": 0,
                    "output_tokens": 100,
                    "created_at": "2026-11-27T00:00:01Z",
                    "status": "DONE",
                }),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 2,
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 2000,
                    "cache_read_tokens": 20000,
                    "output_tokens": 100,
                    "created_at": "2026-11-27T00:00:20Z",
                    "status": "DONE",
                }),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 3,
                    "model": "gemini-4-carbon-medium",
                    "input_tokens": 22000,
                    "cache_read_tokens": 0,
                    "output_tokens": 100,
                    "created_at": "2026-11-27T00:00:40Z",
                    "status": "DONE",
                }),
                json.dumps({"type": "USER_INPUT", "content": "Resume after idle", "created_at": "2026-11-27T00:10:00Z"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 4,
                    "model": "gemini-4-carbon-medium",
                    "input_tokens": 22000,
                    "cache_read_tokens": 0,
                    "output_tokens": 100,
                    "created_at": "2026-11-27T00:10:02Z",
                    "status": "DONE",
                }),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 5,
                    "model": "gemini-4-carbon-medium",
                    "input_tokens": 2000,
                    "cache_read_tokens": 22000,
                    "output_tokens": 100,
                    "created_at": "2026-11-27T00:10:20Z",
                    "status": "DONE",
                }),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "step_index": 6,
                    "model": "gemini-4-carbon-medium",
                    "input_tokens": 30000,
                    "cache_read_tokens": 20000,
                    "output_tokens": 100,
                    "created_at": "2026-11-27T00:10:40Z",
                    "status": "DONE",
                }),
            ]
            tpath.write_text("\n".join(lines), encoding="utf-8")

            pricing = get_default_pricing()
            detail = load_conversation_detail(bdir, pricing, "conv-drop-1")
            self.assertEqual(detail["steps"][0]["turn_bucket"], "first_turn")
            self.assertEqual(detail["steps"][1]["turn_bucket"], "warm_active")
            self.assertEqual(detail["steps"][2]["cache_drop_reason"], "model_switch")
            self.assertEqual(detail["steps"][3]["cache_drop_reason"], "ttl_expired")
            self.assertEqual(detail["steps"][5]["cache_drop_reason"], "context_spike")

            ov = load_overview(bdir, pricing, days=0)
            causes_sum = sum(c["input_tokens"] for c in ov["cache_diagnostics"]["causes"])
            self.assertEqual(causes_sum, ov["kpis"]["total_input_tokens"])

    def test_expanded_model_tier_pricing(self) -> None:
        pricing = get_default_pricing()
        c_flash, _ = calculate_cost("gemini-flash-worker-agy", 1_000_000, 0, 0, pricing)
        c_38, _ = calculate_cost("gemini-3.8-flash-medium", 1_000_000, 0, 0, pricing)
        c_hydro, _ = calculate_cost("gemini-4-hydrogen-medium", 1_000_000, 0, 0, pricing)
        c_carb, _ = calculate_cost("gemini-4-carbon-medium", 1_000_000, 0, 0, pricing)
        c_opus, _ = calculate_cost("claude-opus-5-5-high", 1_000_000, 0, 0, pricing)
        self.assertAlmostEqual(c_flash, 0.15, places=6)
        self.assertAlmostEqual(c_38, 0.15, places=6)
        self.assertAlmostEqual(c_hydro, 1.25, places=6)
        self.assertAlmostEqual(c_carb, 2.50, places=6)
        self.assertAlmostEqual(c_opus, 5.00, places=6)


if __name__ == "__main__":
    unittest.main()
