"""Local, incremental usage ledger and read-only dashboard projections."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time

from .parser import BUCKETS, TRANSCRIPT, attribution, parse_conversation, project_overview, timestamp
from .pricing import calculate_cost, cost_and_net, explicit_rate, load_pricing, save_pricing

if os.name == "posix":
    import fcntl

HOUR = 3_600_000
WINDOWS = {"5h": 5, "24h": 24, "7d": 168, "30d": 720}
ENGINES = {"antigravity": 90, "codex": 180, "claude": 120}
COMPONENTS = ("uncached_in", "cache_read", "cache_write_5m", "cache_write_1h", "output", "reasoning")
SUMS = ", ".join(f"sum({k})" for k in COMPONENTS)
CODEX_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                "output_tokens", "reasoning_output_tokens")
HOME = Path.home()
DEFAULT_DIRS = {"brain": HOME / ".gemini/antigravity/brain", "claude": HOME / ".claude",
                "codex": HOME / ".codex",
                "claude_advisor": Path(os.environ["TELEMETRY_HUD_CLAUDE_STREAMS_DIR"]).expanduser()
                if os.environ.get("TELEMETRY_HUD_CLAUDE_STREAMS_DIR") else (HOME / ".claude/stream-runs")}


def _cursor_key(path):
    return hashlib.sha256(os.fsencode(path)).hexdigest()


def norm(model):
    return re.sub(r"-\d{8}$", "", (model or "unknown").strip())


def numbers(obj, *keys):
    return [max(0, int(obj.get(k) or 0)) for k in keys]


def claude_tokens(usage):
    read, cache = numbers(usage, "cache_read_input_tokens", "cache_creation_input_tokens")
    w5, w1 = numbers(usage.get("cache_creation") or {}, "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
    thinking, = numbers(usage.get("output_tokens_details") or {}, "thinking_tokens")
    uncached, output = numbers(usage, "input_tokens", "output_tokens")
    return (uncached, read, w5 if w5 or w1 else cache, w1,
            output, thinking)


def decode(engine, path, lines, offset, last_model, state):
    """Normalize complete log records. Only numeric cumulative fields enter cursor state."""
    rows, fallback, errors = [], [], 0
    quota = None
    model = last_model or "gpt-6.2-astra"
    mode = state.get("mode", "")
    prev = state.get("total", state or None)
    if prev is not None:
        prev = dict(zip(CODEX_FIELDS, numbers(prev, *CODEX_FIELDS)))
    session = path.name.split(".jsonl")[0]
    run = path.parent.name
    if engine == "claude_advisor":
        try:
            stamp = datetime.strptime(run[:15], "%Y%m%d-%H%M%S").timestamp()
        except ValueError:
            stamp = path.stat().st_mtime
        run_ms = int(stamp * 1000)
    needles = {"codex": (b"turn_context", b"token_usage_record", b"token_count"),
               "claude": (b'"usage"',), "claude_advisor": (b'"result"', b'"rate_limit_event"')}[engine]
    for raw in lines:
        position = offset
        offset += len(raw)
        if not any(key in raw for key in needles):
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                continue
            kind = obj.get("type")
            if engine == "claude_advisor":
                if kind == "rate_limit_event":
                    info = obj["rate_limit_info"]
                    windows = info.get("unifiedWindows") or {}
                    quota = {"sampled_ms": run_ms}
                    fallback_period = info.get("rateLimitType", "five_hour")
                    for period in ("five_hour", "seven_day"):
                        values = windows.get(period, info if period == fallback_period else {}) or {}
                        used = values.get("utilization")
                        quota[period + "_percent"] = None if used is None else round(100 * float(used), 1)
                        quota[period + "_resets_at"] = int(values.get("resetsAt") or 0)
                        if period == "five_hour":
                            quota["five_hour_status"] = values.get("status", "unknown")
                elif kind == "result":
                    for name, usage in (obj.get("modelUsage") or {}).items():
                        mod = norm(usage.get("canonicalModel") or name)
                        uncached, read, w5, w1, output, reason = numbers(
                            usage, "inputTokens", "cacheReadInputTokens", "cacheCreationEphemeral5mInputTokens",
                            "cacheCreationEphemeral1hInputTokens", "outputTokens", "thinkingTokens")
                        if not (w5 or w1):
                            w5, = numbers(usage, "cacheCreationInputTokens")
                        rows.append((f"cc:adv:{run}:{mod}", "claude", run, 0, mod, run_ms,
                                     uncached, read, w5, w1, output, reason))
                    if not obj.get("modelUsage") and isinstance(obj.get("usage"), dict):
                        rows.append((f"cc:adv:{run}:claude", "claude", run, 0, "claude-opus-5-5",
                                     run_ms, *claude_tokens(obj["usage"])))
                continue
            payload = obj.get("payload") or {}
            if kind == "turn_context" and engine == "codex":
                model = norm(payload.get("model") or model)
                continue
            ts = timestamp(obj.get("timestamp"))
            if ts is None:
                continue
            ms = int(ts.timestamp() * 1000)
            if engine == "claude":
                msg = obj.get("message") or {}
                if kind != "assistant" or msg.get("model") == "<synthetic>" or not msg.get("usage"):
                    continue
                mid, rid = msg.get("id", ""), obj.get("requestId", "")
                key = f"cc:{mid}:{rid}" if mid or rid else f"cc:{session}:off:{position}"
                rows.append((key, engine, session, int("subagents" in path.parts), norm(msg.get("model")),
                             ms, *claude_tokens(msg["usage"])))
            elif kind == "event_msg" and payload.get("type") == "token_count":
                limits = payload.get("rate_limits") or {}
                if (limits.get("primary") or limits.get("secondary")) and (not quota or ms >= quota["sampled_ms"]):
                    def window(values):
                        return {k: convert(values[k]) if values.get(k) is not None else None for k, convert in
                                (("used_percent", float), ("window_minutes", int), ("resets_at", int))}
                    quota = window(limits.get("primary") or {})
                    quota.update(sampled_ms=ms, plan_type=limits.get("plan_type") or "pro")
                    if secondary := limits.get("secondary"):
                        quota["secondary"] = window(secondary)
                info = payload.get("info") or {}
                if not info.get("total_token_usage") or mode == "tur":
                    continue
                total = dict(zip(CODEX_FIELDS, numbers(info["total_token_usage"], *CODEX_FIELDS)))
                delta = ([max(0, n - prev.get(k, 0)) for k, n in total.items()] if prev is not None
                         else numbers(info.get("last_token_usage") or total, *CODEX_FIELDS))
                prev = total
                inp, read, write, output, reason = delta
                if any(delta):
                    key = f"cx:tc:{session}:{total['input_tokens']}:{total['output_tokens']}"
                    fallback.append((key, engine, session, 0, model, ms, max(0, inp - read), read, write, 0, output, reason))
            elif kind == "token_usage_record":
                inp, read, write, output, reason = numbers(payload["usage"], *CODEX_FIELDS)
                key = payload.get("response_id") or f"{session}:off:{position}"
                rows.append((f"cx:{key}", engine, session, 0, model, ms, max(0, inp - read), read, write, 0, output, reason))
                mode = "tur"
        except (ValueError, TypeError, KeyError, AttributeError):
            errors += 1
    if engine == "codex":
        if mode != "tur" and fallback:
            mode, rows = "tc", fallback
        state = {"mode": mode, "total": prev}
    return rows, errors, model, state, quota


class UsageLedger:
    def __init__(self, data_dir, brain_dir=None, claude_dir=None, codex_dir=None,
                 claude_advisor_dir=None, enable_zst_backfill=True):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "usage_ledger.sqlite"
        dirs = dict(brain=brain_dir, claude=claude_dir, codex=codex_dir, claude_advisor=claude_advisor_dir)
        self.dirs = {k: Path(v or DEFAULT_DIRS[k]) for k, v in dirs.items()}
        self.index_archives = enable_zst_backfill
        self.zstd = shutil.which("zstd") if enable_zst_backfill else None
        self.archives, self.archive_scan = [], 0
        self.lock, self.ready, self.stop = threading.Lock(), threading.Event(), threading.Event()
        self.failure, self.thread = None, None
        self.sessions, self.signatures = {}, {}
        self.pricing = load_pricing(self.data_dir)
        self.overview = project_overview(())
        self.pricing_version = 0
        self.price_stamp = self._price_stamp()
        self.state = {}
        self.synced = False
        with self.writer() as db:
            db.executescript(f"""
                CREATE TABLE IF NOT EXISTS usage_events(event_key TEXT PRIMARY KEY, engine TEXT,
                    session_id TEXT, is_subagent INTEGER, model TEXT, ts_ms INTEGER,
                    {", ".join(k + " INTEGER NOT NULL" for k in COMPONENTS)});
                CREATE INDEX IF NOT EXISTS idx_usage_events_ts ON usage_events(ts_ms);
                CREATE INDEX IF NOT EXISTS ix_session ON usage_events(engine,session_id,ts_ms,event_key);
                CREATE TABLE IF NOT EXISTS file_cursors(path TEXT PRIMARY KEY,engine TEXT,inode INTEGER,
                    size INTEGER,mtime REAL,byte_offset INTEGER,is_zst INTEGER,done INTEGER,
                    last_model TEXT,last_total_json TEXT);
                CREATE TABLE IF NOT EXISTS meta_state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS usage_hour(hour_utc INTEGER,engine TEXT,model TEXT,is_subagent INTEGER,
                    {", ".join(k + " INTEGER" for k in COMPONENTS)},events INTEGER,
                    PRIMARY KEY(hour_utc,engine,model,is_subagent));
                CREATE TABLE IF NOT EXISTS samples(event_key TEXT PRIMARY KEY,engine TEXT,session_key TEXT,
                    ts_ms INTEGER,prev_ms INTEGER,model TEXT,rate REAL,prev_rate REAL,reason TEXT,sample_kind TEXT,
                    bucket TEXT,uncached_in INTEGER,cache_read INTEGER,w5 INTEGER,w1 INTEGER);
                CREATE INDEX IF NOT EXISTS ix_samples_time ON samples(ts_ms);
                CREATE INDEX IF NOT EXISTS ix_samples_session ON samples(engine,session_key);
                BEGIN IMMEDIATE;
            """)
            # Older ledgers used the full source path as the cursor key. Keep their offsets.
            legacy = db.execute("SELECT path FROM file_cursors WHERE instr(path, '/') OR instr(path, char(92))")
            for (path,) in legacy.fetchall():
                db.execute("UPDATE OR REPLACE file_cursors SET path=? WHERE path=?", (_cursor_key(path), path))
            if not db.execute("SELECT 1 FROM meta_state WHERE key='data_version'").fetchone():
                # Re-index legacy short session labels from available sources. Keep historical events.
                db.execute("UPDATE file_cursors SET inode=-1")
                db.execute("""UPDATE usage_events SET session_id='legacy:' || session_id
                              WHERE engine IN ('codex','claude')""")
                for key, in db.execute("SELECT event_key FROM usage_events WHERE engine='antigravity'").fetchall():
                    session = key.split(":", 2)[1]
                    db.execute("UPDATE usage_events SET session_id=? WHERE event_key=?", (session, key))
                for (key,) in db.execute("SELECT event_key FROM usage_events WHERE event_key LIKE 'cx:tc:%'").fetchall():
                    prefix, _, cumulative_in, cumulative_out = key.rsplit(":", 3)
                    stable = f"{prefix}:{cumulative_in}:{cumulative_out}"
                    db.execute("UPDATE OR REPLACE usage_events SET event_key=?, session_id=? WHERE event_key=?",
                               (stable, prefix.removeprefix("cx:tc:"), key))
                self._refresh(db, {r[0] for r in db.execute(f"SELECT DISTINCT ts_ms/{HOUR} FROM usage_events")},
                              db.execute("SELECT DISTINCT engine,session_id FROM usage_events").fetchall())
                old = dict(db.execute("SELECT key,value FROM meta_state"))
                self._meta(db, "data_version", int(old.get("seq", 0)) + 1)
            meta = dict(db.execute("SELECT key,value FROM meta_state"))
            # Replay candidate source files once: older snapshots conflated absent fields with real zeros.
            for engine, source in (("codex", "codex"), ("claude", "claude_advisor")):
                key = engine + "_rate_limit_json"
                if key in meta:
                    sampled = json.loads(meta[key]).get("sampled_ms", 0)
                    db.execute("UPDATE file_cursors SET inode=-1 WHERE engine=? AND mtime>=?", (source, sampled / 1000))
                    db.execute("DELETE FROM meta_state WHERE key=?", (key,))
            self.state = {k: int(meta.get(k, 0)) for k in ("zst_done", "zst_failed", "zst_total")}
            self.state.update(seq=int(meta["data_version"]), activity=self._activity(time.time(), Counter(), Counter()))

    def _connect(self):
        return sqlite3.connect(self.db_path, timeout=30)

    @contextmanager
    def writer(self):
        with self.lock, (self.data_dir / "usage_ledger.lock").open("a") as lock, closing(self._connect()) as db:
            if os.name == "posix":
                fcntl.flock(lock, fcntl.LOCK_EX)
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db

    @staticmethod
    def _meta(db, key, value):
        db.execute("INSERT OR REPLACE INTO meta_state VALUES(?,?)", (key, str(value)))

    def _refresh(self, db, hours, sessions):
        for hour in hours:
            db.execute("DELETE FROM usage_hour WHERE hour_utc=?", (hour,))
            db.execute(f"""INSERT INTO usage_hour SELECT ?,engine,model,is_subagent,{SUMS},count(*)
                         FROM usage_events WHERE ts_ms>=? AND ts_ms<? GROUP BY engine,model,is_subagent""",
                       (hour, hour * HOUR, (hour + 1) * HOUR))
        for engine, session in sessions:
            db.execute("DELETE FROM samples WHERE engine=? AND session_key=?", (engine, session))
            records = db.execute("""SELECT event_key,ts_ms,model,uncached_in,cache_read,cache_write_5m,cache_write_1h
                                  FROM usage_events WHERE engine=? AND session_id=? ORDER BY ts_ms,event_key""",
                                 (engine, session))
            prev_ms, prev_mod, previous = None, "", None
            samples = []
            for key, ms, model, inp, read, w5, w1 in records:
                denom = inp + read + w5 + w1
                rate = read / denom if denom else None
                kind = ("run_total" if key.startswith("cc:adv:") else "counter_delta" if key.startswith("cx:tc:")
                        else "turn" if engine == "antigravity" else "response")
                comparable = (not session.startswith("legacy:") and previous is not None
                              and rate is not None and kind != "run_total")
                bucket, reason = "", ""
                if engine == "antigravity":
                    bucket, reason = attribution(prev_ms is None, model != prev_mod, (ms - (prev_ms or ms)) / 1000,
                                                 previous, rate, inp)
                elif comparable and previous - rate > .25:
                    reason = "model_switch" if model != prev_mod else "observed_drop"
                samples.append((key, engine, session, ms, prev_ms if comparable else None, model, rate,
                                previous, reason, kind, bucket, inp, read, w5, w1))
                prev_ms, prev_mod, previous = ms, model, rate
            db.executemany("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", samples)

    def _sources(self):
        for engine, root, pattern in (("antigravity", "brain", f"*/{TRANSCRIPT}"),
                ("claude", "claude", "projects/**/*.jsonl"), ("claude_advisor", "claude_advisor", "*/stream.jsonl"),
                ("codex", "codex", "sessions/**/*.jsonl"), ("codex", "codex", "archived_sessions/**/*.jsonl")):
            yield from ((engine, path) for path in self.dirs[root].glob(pattern))
        if (self.index_archives or self.zstd) and time.monotonic() >= self.archive_scan:
            self.archives = [p for folder in ("sessions", "archived_sessions")
                             for p in (self.dirs["codex"] / folder).rglob("*.jsonl.zst")]
            self.archive_scan = time.monotonic() + 60
        if self.zstd:
            yield from (("codex", path) for path in self.archives)

    def sync_active(self):
        with self.writer() as db:
            cursors = {r[0]: r[1:] for r in db.execute(
                "SELECT path,inode,size,mtime,byte_offset,last_model,last_total_json,done FROM file_cursors")}
            meta = dict(db.execute("SELECT key,value FROM meta_state"))
            version, errors = int(meta["data_version"]), int(meta.get("parse_errors", 0))
            price_stamp = self._price_stamp()
            if price_stamp != self.price_stamp:
                self._apply_pricing()
            sessions, signatures = {}, {}
            dirty_hours, dirty_sessions = set(), set()
            modified = price_stamp != self.price_stamp
            archive_count = failed_count = archive_reads = active_count = 0
            latest, warm = Counter(), Counter()
            live_codex = set()
            now = time.time()
            for engine, path in self._sources():
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                key, size, mtime = _cursor_key(path), stat.st_size, stat.st_mtime
                sig = (stat.st_ino, size, mtime)
                cur = cursors.get(key)
                archive = path.suffix == ".zst"
                provider = "claude" if engine == "claude_advisor" else engine
                if archive:
                    if cur and cur[:3] == sig and cur[6]:
                        archive_count += int(cur[6] == 1)
                        failed_count += int(cur[6] != 1)
                        continue
                    if archive_reads >= 2:
                        continue
                    archive_reads += 1
                else:
                    active_count += 1
                    latest[provider] = max(latest[provider], mtime)
                    warm[provider] += int(now - mtime <= ENGINES[provider])
                ag = engine == "antigravity"
                sid = path.parents[2].name if ag else path.name.split(".jsonl")[0]
                if engine == "codex" and not archive:
                    live_codex.add(sid)
                if ag and self.signatures.get(sid) == sig:
                    signatures[sid] = sig
                    if sid in self.sessions:
                        sessions[sid] = self.sessions[sid]
                if cur and cur[:3] == sig and (not ag or sid in signatures):
                    continue
                append = cur and cur[0] == sig[0] and size > cur[1] and not ag and not archive
                offset, model, state = (cur[3], cur[4], json.loads(cur[5] or "{}")) if append else (0, "", {})
                done, quota, rows = 0, None, []
                try:
                    if archive:
                        chunk = subprocess.run([self.zstd, "-dc", path], check=True, capture_output=True, timeout=30).stdout
                    else:
                        with path.open("rb") as source:
                            source.seek(offset)
                            chunk = source.read(size - offset)
                except FileNotFoundError:
                    continue
                except (subprocess.SubprocessError, OSError) as exc:
                    logging.warning("Telemetry source read failed (%s)", type(exc).__name__)
                    if not archive:
                        continue
                    chunk, done = b"", -1
                complete = chunk if archive else chunk[:chunk.rfind(b"\n") + 1]
                if ag:
                    bad_lines = Counter()
                    usage = []
                    detail = parse_conversation(path, self.pricing, lines=chunk.splitlines(True),
                                                parse_errors=bad_lines, usage_rows=usage)
                    rows = [(event, engine, sid, 0, norm(mod), ms, inp, read, 0, 0, out, 0)
                            for event, ms, mod, inp, read, out in usage]
                    prior_errors = json.loads(cur[5] or "{}").get("invalid", 0) if cur else 0
                    errors += bad_lines["invalid"] - prior_errors
                    new_state = dict(bad_lines)
                    signatures[sid] = sig
                    if detail:
                        sessions[sid] = detail
                else:
                    rows, bad, model, new_state, quota = decode(engine, path, complete.splitlines(True), offset, model, state)
                    errors += bad
                if engine == "codex" and new_state["mode"] == "tc":
                    # A compressed and a live copy can expose different generations of the same log.
                    richer = db.execute("""SELECT 1 FROM usage_events WHERE engine='codex' AND session_id=?
                                         AND event_key NOT LIKE 'cx:tc:%' LIMIT 1""", (sid,)).fetchone()
                    if richer:
                        new_state["mode"], rows = "tur", []
                # Capture old keys before replacing them, including corrected timestamps and legacy labels.
                db.execute("CREATE TEMP TABLE IF NOT EXISTS incoming AS SELECT * FROM usage_events WHERE 0")
                db.execute("DELETE FROM incoming")
                db.executemany("INSERT INTO incoming VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                old = db.execute("""SELECT DISTINCT e.ts_ms/3600000,e.engine,e.session_id FROM incoming i
                                  JOIN usage_events e USING(event_key)""").fetchall()
                if ag or (engine == "codex" and new_state["mode"] == "tur"):
                    prefix = f"ag:{sid}:" if ag else f"cx:tc:{sid}:"
                    bounds = (prefix, prefix[:-1] + ";")
                    old += db.execute("""SELECT DISTINCT ts_ms/3600000,engine,session_id FROM usage_events
                                       WHERE event_key>=? AND event_key<?""", bounds).fetchall()
                    db.execute("DELETE FROM usage_events WHERE event_key>=? AND event_key<?", bounds)
                for hour, eng, sess in old:
                    dirty_hours.add(hour)
                    dirty_sessions.add((eng, sess))
                for row in rows:
                    dirty_hours.add(row[5] // HOUR)
                    dirty_sessions.add((row[1], row[2]))
                db.execute("""INSERT INTO usage_events SELECT * FROM incoming WHERE true
                    ON CONFLICT(event_key) DO UPDATE SET (session_id,is_subagent,model,ts_ms,uncached_in,
                        cache_read,cache_write_5m,cache_write_1h,output,reasoning) =
                        (excluded.session_id,excluded.is_subagent,excluded.model,excluded.ts_ms,excluded.uncached_in,
                        excluded.cache_read,excluded.cache_write_5m,excluded.cache_write_1h,excluded.output,excluded.reasoning)
                    WHERE (? OR excluded.session_id!=usage_events.session_id) AND (excluded.engine!='claude'
                    OR excluded.output+excluded.uncached_in>=usage_events.output+usage_events.uncached_in)""",
                           (not archive or sid not in live_codex,))
                if quota:
                    name = provider + "_quota_v31"
                    previous = json.loads(meta.get(name, "{}"))
                    if quota["sampled_ms"] >= previous.get("sampled_ms", 0) and previous != quota:
                        meta[name] = json.dumps(quota)
                        self._meta(db, name, meta[name])
                        modified = True
                if archive:
                    done = done or 1
                    archive_count += int(done == 1)
                    failed_count += int(done == -1)
                modified |= bool(rows or old or ag or archive)
                db.execute("""INSERT OR REPLACE INTO file_cursors(path,engine,inode,size,mtime,byte_offset,
                           is_zst,done,last_model,last_total_json) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                           (key, engine, *sig, offset + len(complete), int(archive), done, model,
                            json.dumps(new_state)))
            self._refresh(db, dirty_hours, dirty_sessions)
            coverage = dict(zst_done=archive_count, zst_total=len(self.archives), zst_failed=failed_count,
                            parse_errors=errors, active_files_scanned=active_count)
            modified |= signatures != self.signatures or any(str(v) != meta.get(k) for k, v in coverage.items())
            version += int(modified)
            for k, v in dict(coverage, data_version=version).items():
                self._meta(db, k, v)
            db.commit()
            if signatures != self.signatures or getattr(self, "overview_day", None) != int(now // 60):
                self.overview = project_overview(sessions.values())
                self.overview_day = int(now // 60)
            self.sessions, self.signatures = sessions, signatures
            self.price_stamp = price_stamp
            self.state = dict(seq=version, activity=self._activity(now, latest, warm), **coverage)
            self.synced = True
            return dict(self.state, changed=modified, active_files=active_count)

    @staticmethod
    def _activity(now, latest, warm):
        engines = {}
        for engine, seconds in ENGINES.items():
            age = max(0, int(now - latest[engine])) if latest[engine] else 999999
            status = "cooking" if age <= 20 else "simmering" if age <= seconds else "idle"
            engines[engine] = dict(active_age_sec=age, state=status, is_active=status != "idle",
                                   active_sessions=warm[engine], hot_sec=20, warm_sec=seconds)
        return dict(server_now_ms=int(now * 1000), engines=engines)

    def _price_stamp(self):
        try:
            return (self.data_dir / "pricing.json").stat().st_mtime_ns
        except FileNotFoundError:
            return 0

    def _apply_pricing(self):
        self.pricing = load_pricing(self.data_dir)
        sessions = {}
        for key, detail in self.sessions.items():
            steps = []
            for step in detail["steps"]:
                cost, net = calculate_cost(step["model"], step["input_tokens"], step["cache_read_tokens"],
                                           step["output_tokens"], self.pricing)
                steps.append(dict(step, actual_cost=round(cost, 6), cache_savings=round(net, 6)))
            totals = {k: round(sum(s[k] for s in steps), 6) for k in ("actual_cost", "cache_savings")}
            sessions[key] = dict(detail, steps=steps, **totals)
        self.sessions = sessions
        self.overview = project_overview(sessions.values())
        self.pricing_version += 1

    def update_pricing(self, table):
        with self.writer() as db:
            saved = save_pricing(self.data_dir, table)
            self._apply_pricing()
            self.price_stamp = self._price_stamp()
            version = int(dict(db.execute("SELECT key,value FROM meta_state"))["data_version"]) + 1
            self._meta(db, "data_version", version)
            db.commit()
            self.state = dict(self.state, seq=version)
            return saved

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="hud-index", daemon=True)
            self.thread.start()
        self.ready.wait()
        if self.failure and not self.synced:
            raise RuntimeError("Telemetry indexing failed") from self.failure

    def _run(self):
        while not self.stop.is_set():
            try:
                self.sync_active()
                self.failure = None
            except Exception as exc:
                self.failure = exc
                logging.exception("Telemetry indexing failed")
            finally:
                self.ready.set()
            self.stop.wait(2)

    def poll_delta(self, since_seq, window, pricing, last_bucket_minute=0):
        state, minute = self.state, int(time.time() // 60)
        if state["seq"] == since_seq and minute == last_bucket_minute:
            return dict(unchanged=True, bucket_minute=minute, **{k: state[k] for k in
                        ("seq", "activity", "zst_done", "zst_failed", "zst_total")})
        return {"unchanged": False, "cockpit": self.query_cockpit(window, pricing)}

    @staticmethod
    def _range(db, start, stop):
        """Half-open millisecond interval, disjoint partial hours and pre-aggregated interiors."""
        first, last = (start + HOUR - 1) // HOUR, stop // HOUR
        if first < last:
            yield from db.execute("SELECT * FROM usage_hour WHERE hour_utc>=? AND hour_utc<?", (first, last))
        edges = [(start, stop)] if first > last else [(start, first * HOUR), (last * HOUR, stop)]
        for low, high in edges:
            if low < high:
                yield from db.execute(f"""SELECT ts_ms/{HOUR},engine,model,is_subagent,{SUMS},count(*)
                    FROM usage_events WHERE ts_ms>=? AND ts_ms<? GROUP BY 1,2,3,4""", (low, high))

    def query_cockpit(self, window, pricing):
        now = time.time()
        minute = int(now // 60)
        rates = tuple((k, tuple(v.items())) for k, v in pricing.items())
        snapshot = self._cockpit(window if window in WINDOWS else "24h", self.state.get("seq", 0), minute, rates)
        cc = snapshot["claude_rate_limit"]
        expired = {p + "_percent": None for p in ("five_hour", "seven_day")
                   if cc[p + "_percent"] is not None and 0 < cc[p + "_resets_at"] <= now}
        return dict(snapshot, claude_rate_limit={**cc, **expired}) if expired else snapshot

    @lru_cache(maxsize=12)
    def _cockpit(self, window, version, minute, rates):
        pricing = {k: dict(v) for k, v in rates}
        now = int(time.time() * 1000)
        start, stop = now - WINDOWS[window] * HOUR, now + 1
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            meta = dict(db.execute("SELECT key,value FROM meta_state"))
            rows = list(self._range(db, start, stop))
            chart_rows = list(self._range(db, now - 168 * HOUR, stop))
            rolling = [(sum(r[4:9]), r[-1]) for r in self._range(db, now - 5 * HOUR, stop) if r[1] == "claude"]
            recent = dict.fromkeys(ENGINES, 0)
            for row in self._range(db, stop - 60_000, stop):
                recent[row[1]] += sum(row[4:9])
            comparisons = Counter()
            for h, engine, model, n in db.execute("""
                SELECT ts_ms/3600000, engine, model, count(*) FROM samples
                WHERE ts_ms>=? AND ts_ms<? AND prev_ms>=? GROUP BY 1,2,3""", (start, stop, start)):
                for group in (h, engine, (engine, model), "all"):
                    comparisons[group] += n
            drops = {eng: [] for eng in ENGINES}
            db.row_factory = sqlite3.Row
            for eng in ENGINES:
                records = db.execute("""SELECT session_key,ts_ms,event_key,model,rate AS input_cache_read_rate,
                    prev_rate,reason,sample_kind,bucket FROM samples WHERE engine=? AND ts_ms>=? AND ts_ms<?
                    AND reason!='' AND (prev_ms>=? OR (engine='antigravity' AND prev_ms IS NULL))
                    ORDER BY ts_ms DESC,event_key DESC LIMIT 50""", (eng, start, stop, start))
                drops[eng] = [dict(r) for r in records]
            causes = [dict(row) for row in db.execute("""
                SELECT bucket AS key, count(*) AS calls, sum(uncached_in) AS input_tokens,
                sum(cache_read) AS cache_read_tokens FROM samples s
                WHERE s.engine='antigravity' AND s.ts_ms>=? AND s.ts_ms<? GROUP BY bucket""", (start, stop))]
            # Add back each negative event's premium for the legacy event-wise clamped metric.
            causes = {row["key"]: row for row in causes}
            causes = [causes.get(key, dict(key=key, calls=0, input_tokens=0, cache_read_tokens=0)) for key in BUCKETS]
            premiums = Counter()
            include_reads = any(p["cache_read"] > p["input"] for p in pricing.values())
            for hour, model, eng, read, w5, w1 in db.execute("""SELECT ts_ms/3600000,model,engine,cache_read,w5,w1 FROM samples
                    WHERE ts_ms>=? AND ts_ms<? AND (w5>0 OR w1>0 OR ?)""", (start, stop, include_reads)):
                if rate := explicit_rate(model, pricing):
                    premium = max(0, -cost_and_net(rate, 0, read, w5, w1, 0)[1])
                    for group in (hour, eng, (eng, model), "all"):
                        premiums[group] += premium
        global_stats, engines, models, peaks = Counter(), defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
        leaders = defaultdict(lambda: (Counter(), Counter()))
        for hour, eng, model, sub, *values, events in rows:
            total = sum(values[:5])
            rate = explicit_rate(model, pricing)
            cost, net = cost_and_net(rate, *values[:5]) if rate else (0, 0)
            counts = dict(zip(COMPONENTS, values), total=total, events=events, cost=cost, net_savings_usd=net,
                          priced_tokens=total if rate else 0, subagent_tokens=total if sub else 0)
            for target in (global_stats, engines[eng], models[eng, model], peaks[hour]):
                target.update(counts)
            leaders[hour][0][eng] += total
            leaders[hour][1][model] += total

        def metrics(row, group):
            inp = sum(row[k] for k in COMPONENTS[:4])
            rate = row["cache_read"] / inp if inp else None
            return dict({k: row[k] for k in (*COMPONENTS, "total", "events", "cost", "subagent_tokens", "net_savings_usd")},
                        comparable_samples=comparisons[group],
                        comparable_sample_coverage_pct=100 * comparisons[group] / row["events"] if row["events"] else None,
                        saved=max(0, row["net_savings_usd"] + premiums[group]), input_total=inp, input_cache_read_rate=rate,
                        priced_coverage_pct=100 * row["priced_tokens"] / row["total"] if row["total"] else None)

        by_engine = {e: metrics(engines[e], e) for e in ENGINES}
        by_model = [dict(metrics(row, (e, m)), engine=e, model=m, priced=explicit_rate(m, pricing) is not None)
                    for (e, m), row in sorted(models.items(), key=lambda item: -item[1]["total"])]
        stats = metrics(global_stats, "all")
        summary = dict(stats, total_tokens=stats["total"], api_equiv_cost=round(stats["cost"], 2),
                       cache_savings=round(stats["saved"], 2), priced_coverage=global_stats["priced_tokens"] /
                       stats["total"] if stats["total"] else 1, cache_hit_rate=round(stats["input_cache_read_rate"] or 0, 4),
                       by_model=by_model, by_engine=by_engine)

        def local(ms):
            return datetime.fromtimestamp(ms / 1000)

        peak_rows = []
        for hour in sorted(peaks, key=lambda h: -peaks[h]["total"])[:5]:
            row = metrics(peaks[hour], hour)
            eng, mod = leaders[hour]
            peak_rows.append(dict(row, slot=local(hour * HOUR).strftime("%m-%d %H:%M"), total_tokens=row["total"],
                                  api_equiv_cost=round(row["cost"], 2), cache_hit_rate=round(row["input_cache_read_rate"] or 0, 4),
                                  top_engine=max(eng, key=eng.get), top_model=max(mod, key=mod.get)))
        hours = {h: dict.fromkeys((*ENGINES, "total"), 0) for h in range(now // HOUR - 23, now // HOUR + 1)}
        days = {(local(now) - timedelta(days=i)).strftime("%m-%d"): [0] * 24 for i in reversed(range(7))}
        for h, eng, _, _, *values, _ in chart_rows:
            total = sum(values[:5])
            if h in hours:
                hours[h][eng] += total
                hours[h]["total"] += total
            dt = local(h * HOUR)
            if (day := dt.strftime("%m-%d")) in days:
                days[day][dt.hour] += total
        coverage = {k: int(meta.get(k, 0)) for k in ("active_files_scanned", "parse_errors", "zst_total", "zst_done", "zst_failed")}
        done, count = coverage["zst_done"], coverage["zst_total"]
        coverage.update(coverage_pct=100 * done / count if count and window == "30d" else 100,
                        archive_reader_missing=bool(count and not self.zstd),
                        backfilling=bool(self.zstd and done + coverage["zst_failed"] < count))
        cx = dict(plan_type="pro", used_percent=None, window_minutes=None, resets_at=0)
        cc = dict(five_hour_percent=None, five_hour_resets_at=0, five_hour_status="unknown",
                  seven_day_percent=None, seven_day_resets_at=0)
        for engine, quota in (("claude", cc), ("codex", cx)):
            quota.update(json.loads(meta.get(engine + "_quota_v31", "{}")))
            sample = quota.pop("sampled_ms", 0)
            quota["sampled_at"] = local(sample).strftime("%H:%M") if sample else "N/A"
        token5 = sum(n for n, _ in rolling)

        def diagnostic(row, *ids):
            fields = (*ids, "events", "saved", "input_total", "cache_read", "input_cache_read_rate",
                      "net_savings_usd", "priced_coverage_pct", "comparable_samples", "comparable_sample_coverage_pct")
            return {key: row[key] for key in fields}

        return {
            "seq": int(meta["data_version"]), "as_of_ms": now, "bucket_minute": minute, "window": window,
            "generated_at": local(now).strftime("%Y-%m-%d %H:%M:%S"),
            "timezone": local(now).astimezone().strftime("%Z (UTC%z)"),
            "burn_tokens_per_min": recent, "summary": summary, "activity": self.state["activity"], "coverage": coverage,
            "codex_rate_limit": cx, "claude_rate_limit": cc,
            "claude_rolling_5h": dict(tokens=token5, events=sum(n for _, n in rolling),
                                      burn_tok_per_min=round(token5 / 300)),
            "hours_24": [dict(v, ts_ms=h * HOUR, label=local(h * HOUR).strftime("%H:%M")) for h, v in hours.items()],
            "heatmap_7x24": [dict(date=k, hours=v) for k, v in days.items()], "top_peaks": peak_rows,
            "cache_diagnostics": {
                "global": diagnostic(stats), "by_engine": {e: diagnostic(v) for e, v in by_engine.items()},
                "by_model": [diagnostic(m, "engine", "model") for m in by_model],
                "peaks": [diagnostic(p, "slot") for p in peak_rows], "drops": drops, "ag_buckets": causes,
            },
        }
