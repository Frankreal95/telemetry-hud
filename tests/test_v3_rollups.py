"""Raw-SQL oracle and regression cases for v3 rollups, pricing and adjacent samples."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from server.ledger import COMPONENTS, HOUR, UsageLedger
from server.pricing import get_default_pricing


class RollupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ledger = UsageLedger(root / "data", root / "ag", root / "cc", root / "cx",
                                  root / "adv", enable_zst_backfill=False)
        self.cc = root / "cc/projects/p/unique-session.jsonl"
        self.cc.parent.mkdir(parents=True)
        self.now = int(time.time() * 1000)
        self.pricing = get_default_pricing()

    def append(self, ms, ident, uncached, read, write, model="claude-opus", path=None):
        record = {"type":"assistant","requestId":f"req-{ident}","timestamp":self.iso(ms),
                  "message":{"id":ident,"model":model,"usage":{"input_tokens":uncached,
                      "cache_read_input_tokens":read,"cache_creation":{"ephemeral_1h_input_tokens":write},
                      "output_tokens":1}}}
        with (path or self.cc).open("a") as f:
            f.write(json.dumps(record)+"\n")

    @staticmethod
    def iso(ms):
        return datetime.fromtimestamp(ms/1000, tz=timezone.utc).isoformat()

    def assert_parity(self, start, stop):
        with closing(self.ledger._connect()) as db:
            expected = defaultdict(Counter)
            for eng, model, sub, *values in db.execute(f"""
                SELECT engine,model,is_subagent,{','.join(COMPONENTS)} FROM usage_events
                WHERE ts_ms>=? AND ts_ms<?""", (start,stop)):
                expected[eng,model,sub].update(dict(zip(COMPONENTS,values), events=1))
            actual = defaultdict(Counter)
            for _, eng, model, sub, *values, count in self.ledger._range(db,start,stop):
                actual[eng,model,sub].update(dict(zip(COMPONENTS,values),events=count))
            self.assertEqual(actual,expected)

    def test_edges_cross_hour_corrections_and_idempotency(self):
        for i, ms in enumerate([self.now-720*HOUR-1,self.now-720*HOUR,self.now-24*HOUR-1,
                                self.now-24*HOUR,self.now-2*HOUR,self.now,self.now+1]):
            self.append(ms,str(i),i+1,i*2,i*3)
        self.ledger.sync_active()
        for duration in [0,1,HOUR,24*HOUR,720*HOUR]:
            self.assert_parity(self.now-duration,self.now+1)
        version = self.ledger.state["seq"]
        self.append(self.now-HOUR,"4",33,2,7,"claude-sonnet")
        self.ledger.sync_active()
        self.assertGreater(self.ledger.state["seq"], version)
        self.assert_parity(self.now-720*HOUR,self.now+1)
        with closing(self.ledger._connect()) as db:
            self.assertEqual(db.execute("SELECT sum(events) FROM usage_hour").fetchone()[0],7)
            self.assertFalse(db.execute("SELECT 1 FROM usage_hour WHERE hour_utc=?",
                                        ((self.now-2*HOUR)//HOUR,)).fetchone())
        version = self.ledger.state["seq"]
        self.ledger.sync_active()
        self.assertEqual(self.ledger.state["seq"],version)

    def test_signed_cost_coverage_and_observations(self):
        self.append(self.now-600000,"a",0,100,0)
        self.append(self.now-1000,"b",0,0,1000)
        self.append(self.now-500,"c",0,0,0,model="unpriced")
        # Same timestamp and same six-character display prefix, distinct session.
        self.append(self.now-1000,"d",100,0,0,path=self.cc.with_name("unique-other.jsonl"))
        self.ledger.sync_active()
        cockpit = self.ledger.query_cockpit("24h", self.pricing)
        self.assertEqual(cockpit["burn_tokens_per_min"], {"antigravity": 0, "codex": 0, "claude": 1103})
        d = cockpit["cache_diagnostics"]
        g = d["global"]
        self.assertAlmostEqual(g["net_savings_usd"],(450-5000)/1e6)
        self.assertAlmostEqual(g["saved"],450/1e6)
        self.assertAlmostEqual(g["priced_coverage_pct"],1203/1204*100)
        self.assertEqual(g["comparable_samples"],1)
        self.assertEqual(d["by_engine"]["codex"]["input_cache_read_rate"],None)
        self.assertEqual(len(d["drops"]["claude"]),1)
        drop = d["drops"]["claude"][0]
        self.assertEqual((drop["reason"],drop["sample_kind"]),("observed_drop","response"))
        self.assertEqual(drop["session_key"],"unique-session")

    def test_tur_supersedes_prior_counter_and_archive(self):
        cx = self.ledger.dirs["codex"] / "sessions/rollout-separate.jsonl"
        cx.parent.mkdir(parents=True)
        usage = {"input_tokens":50,"cached_input_tokens":40,"cache_write_input_tokens":8,"output_tokens":3}
        counter = {"type":"event_msg","timestamp":self.iso(self.now-2000),
                   "payload":{"type":"token_count","info":{"total_token_usage":usage}}}
        cx.write_text(json.dumps(counter)+"\n")
        self.ledger.sync_active()
        tur = {"type":"token_usage_record","timestamp":self.iso(self.now-1000),
               "payload":{"response_id":"test-response","usage":usage}}
        with cx.open("a") as f:
            f.write(json.dumps(tur)+"\n")
        self.ledger.sync_active()
        self.assert_parity(self.now-HOUR,self.now)
        with closing(self.ledger._connect()) as db:
            self.assertEqual(db.execute("SELECT sum(events),sum(cache_read) FROM usage_hour").fetchone(),(1,40))
        if shutil.which("zstd"):
            self.ledger.zstd = shutil.which("zstd")
            archive = cx.with_suffix(".jsonl.zst")
            subprocess.run([self.ledger.zstd,"-q",str(cx),"-o",str(archive)],check=True)
            self.ledger.sync_active()
            c = self.ledger.query_cockpit("30d",self.pricing)
            self.assertEqual(c["summary"]["events"],1)
            self.assertEqual(c["coverage"]["zst_done"],1)
            self.assertEqual(c["summary"]["total_tokens"],61)
            self.assertAlmostEqual(c["summary"]["input_cache_read_rate"],40 / 58)

    def test_codex_tied_timestamp_uses_event_key_and_full_session(self):
        directory = self.ledger.dirs["codex"] / "sessions"
        directory.mkdir(parents=True)
        ms = self.iso(self.now-700000)
        def record(response, read):
            return {"type":"token_usage_record","timestamp":ms, "payload":{"response_id":response,
                    "usage":{"input_tokens":100,"cached_input_tokens":read,"output_tokens":1}}}
        first = {"type":"turn_context", "payload":{"model":"gpt-6.2-astra"}}
        switch = {"type":"turn_context", "payload":{"model":"gpt-6.2-sol"}}
        path = directory / "first-abcdef.jsonl"
        path.write_text("".join(json.dumps(r)+"\n" for r in (switch,record("b",10),first,record("a",90))))
        path.with_name("other-abcdef.jsonl").write_text(json.dumps(record("c",0))+"\n")
        self.ledger.sync_active()
        diag = self.ledger.query_cockpit("24h",self.pricing)["cache_diagnostics"]
        self.assertEqual(diag["by_engine"]["codex"]["comparable_samples"],1)
        drops = diag["drops"]["codex"]
        self.assertEqual([(d["event_key"],d["reason"],d["session_key"]) for d in drops],
                         [("cx:b","model_switch","first-abcdef")])

    def test_shorter_archive_does_not_erase_live_counter_or_timestamp_edit(self):
        path = self.ledger.dirs["codex"] / "sessions/rollout-counter.jsonl"
        path.parent.mkdir(parents=True)
        def counter(ms, n):
            totals = {"input_tokens": n, "cached_input_tokens": n // 2, "output_tokens": n // 10}
            return json.dumps({"type": "event_msg", "timestamp": self.iso(ms),
                               "payload": {"type": "token_count", "info": {"total_token_usage": totals}}}) + "\n"
        first = counter(self.now-3*HOUR, 100)
        last = counter(self.now-HOUR, 200)
        path.write_text(first + last)
        self.ledger.sync_active()
        if shutil.which("zstd"):
            self.ledger.zstd = shutil.which("zstd")
            subprocess.run([self.ledger.zstd, "-qo", str(path.with_suffix(".jsonl.zst"))],
                           input=first.encode(), check=True)
            self.ledger.sync_active()
        path.write_text(counter(self.now-2*HOUR, 100) + last)
        os.utime(path, (time.time()+1,time.time()+1))
        self.ledger.sync_active()
        with closing(self.ledger._connect()) as db:
            self.assertEqual(db.execute("SELECT sum(events),sum(uncached_in+cache_read+output) FROM usage_hour").fetchone(),
                             (2,220))
            self.assertEqual(db.execute("SELECT min(ts_ms) FROM usage_events").fetchone()[0], self.now-2*HOUR)
        self.assert_parity(self.now-24*HOUR, self.now)

    def test_failed_batch_rolls_back_cursor_events_rollup_and_version(self):
        self.append(self.now-2000,"a",1,10,0)
        before = self.ledger.sync_active()["seq"]
        self.append(self.now-1000,"b",10,0,0)
        with patch.object(self.ledger,"_refresh",side_effect=sqlite3.OperationalError("injected failure")):
            with self.assertRaises(sqlite3.OperationalError):
                self.ledger.sync_active()
        with closing(self.ledger._connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM usage_events").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT value FROM meta_state WHERE key='data_version'").fetchone()[0],str(before))
        self.ledger.sync_active()
        self.assert_parity(self.now-24*HOUR,self.now)
        self.assertEqual(self.ledger.query_cockpit("24h",self.pricing)["summary"]["events"],2)

    def test_hot_tools_do_not_scan_or_read_transcripts(self):
        from server import hud_server as hud
        self.append(self.now-1000,"a",1,2,3)
        self.ledger.sync_active()
        self.ledger.ready.set()
        with patch.object(hud,"_LEDGER",self.ledger), patch.object(self.ledger,"_sources",side_effect=AssertionError):
            d = hud.open_dashboard()
            with patch.object(self.ledger,"_connect",side_effect=AssertionError), patch.object(Path,"open",side_effect=AssertionError):
                self.assertIs(hud.open_dashboard(),d)
                self.assertEqual(hud.get_overview(),d["overview"])
                c = d["cockpit"]
                self.assertTrue(hud.poll_usage_delta(c["seq"],"24h",c["bucket_minute"])["unchanged"])
            hud.save_pricing({"claude-opus":{"input":99,"cache_read":99,"output":99}})
            updated = hud.poll_usage_delta(c["seq"],"24h",c["bucket_minute"])
            self.assertFalse(updated["unchanged"])
            self.assertNotEqual(updated["cockpit"]["summary"]["cost"],c["summary"]["cost"])
