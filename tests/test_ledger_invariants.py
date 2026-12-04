"""Invariant, incremental tailing, and privacy tests for UsageLedger."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.ledger import UsageLedger
from server.pricing import get_default_pricing


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class TestLedgerInvariants(unittest.TestCase):
    def test_canonical_dedup_subagents_and_privacy(self) -> None:
        now = datetime.now(timezone.utc)
        ts1 = _iso(now - timedelta(minutes=30))
        ts2 = _iso(now - timedelta(minutes=20))
        ts3 = _iso(now - timedelta(minutes=10))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            brain = root / "brain"
            claude = root / "claude"
            codex = root / "codex"
            data = root / "data"

            # 1. Antigravity fixture
            ag_log = brain / "conv-123456" / ".system_generated" / "logs" / "transcript.jsonl"
            ag_log.parent.mkdir(parents=True, exist_ok=True)
            ag_log.write_text(
                "\n".join([
                    json.dumps({"type": "USER_INPUT", "content": "SECRET_PROMPT_SENTINEL_AG", "title": "PRIVATE_TITLE_444", "authorization": "PRIVATE_KEY_444", "created_at": ts1}),
                    json.dumps({
                        "type": "PLANNER_RESPONSE", "step_index": 1, "model": "gemini-4-neon",
                        "input_tokens": 100, "cache_read_tokens": 900, "output_tokens": 50, "created_at": ts1,
                    }),
                ]) + "\n",
                encoding="utf-8",
            )

            # 2. Claude Code fixture: <synthetic> + streaming duplicate + subagent
            cc_main = claude / "projects" / "proj-a" / "sess-1.jsonl"
            cc_main.parent.mkdir(parents=True, exist_ok=True)
            cc_main.write_text(
                "\n".join([
                    json.dumps({"type": "user", "message": {"content": "SECRET_PROMPT_SENTINEL_CC"}, "timestamp": ts1}),
                    json.dumps({
                        "type": "assistant", "requestId": "req1", "timestamp": ts2,
                        "message": {"id": "msg1", "model": "<synthetic>", "usage": {"input_tokens": 999, "output_tokens": 999}},
                    }),
                    json.dumps({
                        "type": "assistant", "requestId": "req2", "timestamp": ts2,
                        "message": {
                            "id": "msg2", "model": "claude-opus-5-5-20261101",
                            "usage": {"input_tokens": 10, "cache_read_input_tokens": 200, "output_tokens": 20},
                        },
                    }),
                    # Streaming duplicate with higher output (must overwrite, not double-count)
                    json.dumps({
                        "type": "assistant", "requestId": "req2", "timestamp": ts2,
                        "message": {
                            "id": "msg2", "model": "claude-opus-5-5-20261101",
                            "usage": {
                                "input_tokens": 10, "cache_read_input_tokens": 200,
                                "cache_creation": {"ephemeral_5m_input_tokens": 50, "ephemeral_1h_input_tokens": 30},
                                "output_tokens": 40,
                                "output_tokens_details": {"thinking_tokens": 15},
                            },
                        },
                    }),
                ]) + "\n",
                encoding="utf-8",
            )
            cc_sub = claude / "projects" / "proj-a" / "subagents" / "sub-1.jsonl"
            cc_sub.parent.mkdir(parents=True, exist_ok=True)
            cc_sub.write_text(
                json.dumps({
                    "type": "assistant", "requestId": "req_sub", "timestamp": ts3,
                    "message": {
                        "id": "msg_sub", "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 25},
                    },
                }) + "\n",
                encoding="utf-8",
            )

            # 3. Codex fixture: token_usage_record (input includes cached_input_tokens) + rate_limits
            cx_log = codex / "sessions" / "2026" / "12" / "03" / "rollout-abcdef.jsonl"
            cx_log.parent.mkdir(parents=True, exist_ok=True)
            cx_log.write_text(
                "\n".join([
                    json.dumps({"type": "turn_context", "timestamp": ts1, "payload": {"model": "gpt-6.2-astra"}}),
                    json.dumps({
                        "type": "token_usage_record", "timestamp": ts2,
                        "payload": {
                            "response_id": "resp_1",
                            "usage": {
                                "input_tokens": 500, "cached_input_tokens": 400,
                                "cache_write_input_tokens": 0, "output_tokens": 60, "reasoning_output_tokens": 20,
                            },
                        },
                    }),
                    # Duplicate response_id must be ignored
                    json.dumps({
                        "type": "token_usage_record", "timestamp": ts2,
                        "payload": {
                            "response_id": "resp_1",
                            "usage": {"input_tokens": 500, "cached_input_tokens": 400, "cache_write_input_tokens": 0, "output_tokens": 60},
                        },
                    }),
                    json.dumps({
                        "type": "event_msg", "timestamp": ts3,
                        "payload": {
                            "type": "token_count",
                            "info": {"total_token_usage": {"input_tokens": 500, "cached_input_tokens": 400, "output_tokens": 60}},
                            "rate_limits": {"plan_type": "prolite", "primary": {"used_percent": 12.5, "window_minutes": 10080, "resets_at": 1800000000}},
                        },
                    }),
                ]) + "\n",
                encoding="utf-8",
            )

            ledger = UsageLedger(data, brain_dir=brain, claude_dir=claude, codex_dir=codex, claude_advisor_dir=root / "advisor_runs", enable_zst_backfill=False)
            keeper = ledger._connect()  # Keep the WAL alive for the physical privacy check.
            keeper.execute("BEGIN")
            keeper.execute("SELECT count(*) FROM usage_events").fetchone()
            self.addCleanup(keeper.close)
            ledger.sync_active()
            cockpit = ledger.query_cockpit("24h", get_default_pricing())
            s = cockpit["summary"]

            # Expected totals:
            # AG: 100 + 900 + 50 = 1050
            # CC main: 10 + 200 + 50 + 30 + 40 = 330; CC sub: 5 + 100 + 25 = 130 => CC total = 460
            # CX: (500 - 400) + 400 + 60 = 560
            self.assertEqual(s["by_engine"]["antigravity"]["total"], 1050)
            self.assertEqual(s["by_engine"]["claude"]["total"], 460)
            self.assertEqual(s["by_engine"]["claude"]["subagent_tokens"], 130)
            self.assertEqual(s["by_engine"]["codex"]["total"], 560)
            self.assertEqual(s["total_tokens"], 1050 + 460 + 560)
            self.assertEqual(cockpit["codex_rate_limit"]["used_percent"], 12.5)

            with cx_log.open("a") as log:
                log.write(json.dumps({"type": "event_msg", "timestamp": _iso(now), "payload": {
                    "type": "token_count", "rate_limits": {"primary": {"resets_at": 1800000000}}
                }}) + "\n")
            ledger.sync_active()
            quota = ledger.query_cockpit("24h", ledger.pricing)["codex_rate_limit"]
            self.assertIsNone(quota["window_minutes"])
            self.assertIsNone(quota["used_percent"])

            for engine, rate in {"antigravity": .9, "claude": 300 / 395, "codex": 400 / 500}.items():
                self.assertAlmostEqual(s["by_engine"][engine]["input_cache_read_rate"], rate)
            self.assertAlmostEqual(s["input_cache_read_rate"], 1600 / 1895)
            self.assertTrue((data / "usage_ledger.sqlite-wal").stat().st_size)
            for path in data.glob("usage_ledger.sqlite*"):
                for private in (b"SECRET_PROMPT_SENTINEL", b"PRIVATE_KEY_444", b"PRIVATE_TITLE_444"):
                    self.assertNotIn(private, path.read_bytes())
            # Privacy invariant: SQLite DB must contain zero prompt sentinels
            db_bytes = (data / "usage_ledger.sqlite").read_bytes()
            self.assertNotIn(b"SECRET_PROMPT_SENTINEL_AG", db_bytes)
            self.assertNotIn(b"SECRET_PROMPT_SENTINEL_CC", db_bytes)

    def test_half_line_append_and_replay_zero_diff(self) -> None:
        now = datetime.now(timezone.utc)
        ts1 = _iso(now - timedelta(minutes=15))
        ts2 = _iso(now - timedelta(minutes=5))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            brain = root / "brain"
            claude = root / "claude"
            codex = root / "codex"

            ag_log = brain / "conv-half" / ".system_generated" / "logs" / "transcript.jsonl"
            ag_log.parent.mkdir(parents=True, exist_ok=True)
            line1 = json.dumps({
                "type": "PLANNER_RESPONSE", "step_index": 1, "model": "gemini-4-neon",
                "input_tokens": 50, "cache_read_tokens": 150, "output_tokens": 20, "created_at": ts1,
            }) + "\n"
            line2 = json.dumps({
                "type": "PLANNER_RESPONSE", "step_index": 2, "model": "gemini-4-neon",
                "input_tokens": 30, "cache_read_tokens": 270, "output_tokens": 10, "created_at": ts2,
            }) + "\n"

            # Write line1 + partial half of line2
            split_at = len(line2) // 2
            ag_log.write_text(line1 + line2[:split_at], encoding="utf-8")

            inc_ledger = UsageLedger(root / "data_inc", brain_dir=brain, claude_dir=claude, codex_dir=codex, claude_advisor_dir=root / "advisor_runs", enable_zst_backfill=False)
            inc_ledger.sync_active()
            c1 = inc_ledger.query_cockpit("24h", get_default_pricing())
            self.assertEqual(c1["summary"]["total_tokens"], 220)

            # Finish line2
            with ag_log.open("a", encoding="utf-8") as fh:
                fh.write(line2[split_at:])
            inc_ledger.sync_active()
            c2 = inc_ledger.query_cockpit("24h", get_default_pricing())

            # Cold build on complete file
            cold_ledger = UsageLedger(root / "data_cold", brain_dir=brain, claude_dir=claude, codex_dir=codex, claude_advisor_dir=root / "advisor_runs", enable_zst_backfill=False)
            cold_ledger.sync_active()
            c_cold = cold_ledger.query_cockpit("24h", get_default_pricing())

            self.assertEqual(c2["summary"]["total_tokens"], 530)
            self.assertEqual(c2["summary"]["total_tokens"], c_cold["summary"]["total_tokens"])
            self.assertEqual(c2["coverage"]["parse_errors"], 0)

    def test_claude_advisor_stream_jsonl_ingestion(self) -> None:
        now_local = datetime.now().astimezone()
        run_id = now_local.strftime("%Y%m%d-%H%M%S") + "-deadbeef"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adv_dir = root / "advisor_runs"
            stream = adv_dir / run_id / "stream.jsonl"
            stream.parent.mkdir(parents=True, exist_ok=True)
            stream.write_text(
                "\n".join([
                    # Intermediate assistant streaming line (must NOT be summed)
                    json.dumps({
                        "type": "assistant",
                        "message": {"id": "msg_x", "usage": {"input_tokens": 2, "output_tokens": 5}},
                    }),
                    # Official rate_limit_event
                    json.dumps({
                        "type": "rate_limit_event",
                        "rate_limit_info": {
                            "status": "allowed_warning",
                            "resetsAt": int(now_local.timestamp()) + 3600,
                            "utilization": 0.96,
                            "unifiedWindows": {
                                "five_hour": {"utilization": 0.96, "resetsAt": int(now_local.timestamp()) + 3600, "status": "allowed_warning"},
                                "seven_day": {"utilization": 0.13, "resetsAt": int(now_local.timestamp()) + 86400, "status": "allowed"},
                            },
                        },
                    }),
                    # Final result line with authoritative modelUsage
                    json.dumps({
                        "type": "result",
                        "subtype": "success",
                        "modelUsage": {
                            "claude-opus-5-5": {
                                "inputTokens": 10,
                                "outputTokens": 5000,
                                "cacheReadInputTokens": 3000,
                                "cacheCreationEphemeral5mInputTokens": 0,
                                "cacheCreationEphemeral1hInputTokens": 2000,
                                "thinkingTokens": 1200,
                                "canonicalModel": "claude-opus-5-5",
                            }
                        },
                    }),
                ]) + "\n",
                encoding="utf-8",
            )

            ledger = UsageLedger(
                root / "data",
                brain_dir=root / "brain",
                claude_dir=root / "claude",
                codex_dir=root / "codex",
                claude_advisor_dir=adv_dir,
                enable_zst_backfill=False,
            )
            ledger.sync_active()
            # Replay sync must be idempotent
            ledger.sync_active()
            c = ledger.query_cockpit("24h", get_default_pricing())
            cc = c["summary"]["by_engine"]["claude"]
            # 10 + 3000 + 2000 + 5000 = 10010 (thinkingTokens is detail only, not double-counted)
            self.assertEqual(cc["total"], 10010)
            self.assertAlmostEqual(cc["input_cache_read_rate"], 3000 / 5010)
            self.assertEqual(cc["output"], 5000)
            self.assertEqual(cc["cache_write_1h"], 2000)
            self.assertEqual(cc["reasoning"], 1200)
            self.assertEqual(c["claude_rate_limit"]["five_hour_percent"], 96.0)
            self.assertEqual(c["claude_rate_limit"]["seven_day_percent"], 13.0)
            self.assertEqual(c["claude_rate_limit"]["five_hour_status"], "allowed_warning")
            self.assertEqual(c["coverage"]["parse_errors"], 0)

            # Cross a reset inside the very same cached minute, without another log record.
            start = int(now_local.timestamp()) // 60 * 60
            def sample(windows):
                with stream.open("a") as log:
                    log.write(json.dumps({"type": "rate_limit_event",
                                          "rate_limit_info": {"unifiedWindows": windows}}) + "\n")
                ledger.sync_active()
            sample({"five_hour": {"resetsAt": start + 20, "utilization": 0},
                    "seven_day": {"resetsAt": start + 600}})
            with patch("server.ledger.time.time", return_value=start + 10):
                quota = ledger.query_cockpit("24h", ledger.pricing)["claude_rate_limit"]
                self.assertEqual(quota["five_hour_percent"], 0)
                self.assertIsNone(quota["seven_day_percent"])
            with patch("server.ledger.time.time", return_value=start + 20):
                self.assertIsNone(ledger.query_cockpit("24h", ledger.pricing)["claude_rate_limit"]["five_hour_percent"])

    def test_codex_mode_lock_and_live_activity_signal(self) -> None:
        now = datetime.now(timezone.utc)
        ts1 = _iso(now - timedelta(seconds=5))
        ts2 = _iso(now - timedelta(seconds=2))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"
            cx_log = codex / "sessions" / "2026" / "12" / "04" / "rollout-lock.jsonl"
            cx_log.parent.mkdir(parents=True, exist_ok=True)
            # Chunk 1: only token_usage_record (locks mode='tur')
            cx_log.write_text(
                json.dumps({"type": "turn_context", "timestamp": ts1, "payload": {"model": "gpt-6.2-astra"}}) + "\n"
                + json.dumps({
                    "type": "token_usage_record", "timestamp": ts1,
                    "payload": {"response_id": "r1", "usage": {"input_tokens": 100, "cached_input_tokens": 50, "output_tokens": 20}},
                }) + "\n",
                encoding="utf-8",
            )

            ledger = UsageLedger(
                root / "data",
                brain_dir=root / "brain",
                claude_dir=root / "claude",
                codex_dir=codex,
                claude_advisor_dir=root / "adv",
                enable_zst_backfill=False,
            )
            res1 = ledger.sync_active()
            self.assertEqual(res1["activity"]["engines"]["codex"]["state"], "cooking")
            self.assertEqual(res1["activity"]["engines"]["claude"]["state"], "idle")

            # Chunk 2: append only event_msg(token_count); mode='tur' lock must prevent double-counting
            with cx_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "type": "event_msg", "timestamp": ts2,
                    "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 100, "cached_input_tokens": 50, "output_tokens": 20}}},
                }) + "\n")

            delta = ledger.poll_delta(res1["seq"], "24h", get_default_pricing(), int(now.timestamp() // 60))
            self.assertTrue(delta["unchanged"])
            self.assertIn("activity", delta)
            self.assertEqual(delta["activity"]["engines"]["codex"]["state"], "cooking")

            c = ledger.query_cockpit("24h", get_default_pricing())
            self.assertEqual(c["summary"]["by_engine"]["codex"]["total"], 120)


if __name__ == "__main__":
    unittest.main()
