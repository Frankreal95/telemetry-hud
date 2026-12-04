"""Measure hot handlers and JSON-RPC responses using an isolated copy of the real ledger."""
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def measure(label, call, runs):
    elapsed = []
    for _ in range(runs):
        before = time.perf_counter_ns()
        call()
        elapsed.append((time.perf_counter_ns() - before) / 1e6)
    p95 = sorted(elapsed)[math.ceil(.95 * runs) - 1]
    print(f"{label}  n={runs}  p50={statistics.median(elapsed):.4f} ms  p95={p95:.4f} ms")
    return p95


def stdio(data, runs):
    env = dict(os.environ, TELEMETRY_HUD_DATA_DIR=str(data))
    with subprocess.Popen([sys.executable, str(ROOT / "server/hud_server.py")], env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        seq = 0

        def send(method, params, notify=False):
            nonlocal seq
            seq += 1
            request = dict(jsonrpc="2.0", method=method, params=params)
            if not notify:
                request["id"] = seq
            proc.stdin.write(json.dumps(request).encode() + b"\n")
            proc.stdin.flush()
            if not notify:
                return proc.stdout.readline()

        def tool(name, arguments):
            return send("tools/call", dict(name=name, arguments=arguments))

        try:
            send("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                                    clientInfo=dict(name="local-benchmark", version="1")))
            send("notifications/initialized", {}, notify=True)
            raw = tool("open_dashboard", {"window": "24h"})
            cockpit = json.loads(raw)["result"]["structuredContent"]["cockpit"]
            args = dict(since_seq=cockpit["seq"], window="24h", last_bucket_minute=cockpit["bucket_minute"])
            # Reading the complete frame includes server serialization and pipe transfer.
            # Decode and verify each kind outside the timed interval.
            measure("stdio open_dashboard", lambda: tool("open_dashboard", {"window": "24h"}), runs)
            def poll():
                raw = tool("poll_usage_delta", args)
                if b'"unchanged":true' not in raw:
                    c = json.loads(raw)["result"]["structuredContent"]["cockpit"]
                    args.update(since_seq=c["seq"], last_bucket_minute=c["bucket_minute"])
                    raw = tool("poll_usage_delta", args)
                return raw
            assert json.loads(poll())["result"]["structuredContent"]["unchanged"]
            measure("stdio poll", poll, runs)
            print("open_dashboard JSON-RPC bytes:", len(raw))
        finally:
            proc.stdin.close()


def main():
    source = Path(os.getenv("TELEMETRY_HUD_DATA_DIR") or ROOT / ".data") / "usage_ledger.sqlite"
    with tempfile.TemporaryDirectory(prefix="hud-bench-") as tmp:
        data = Path(tmp)
        if source.exists():
            with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db, sqlite3.connect(data/source.name) as copy:
                db.backup(copy)
        os.environ["TELEMETRY_HUD_DATA_DIR"] = tmp
        from server import hud_server as hud
        baseline = hud.open_dashboard(window="24h")
        c = baseline["cockpit"]
        print(f"24h events={c['summary']['events']}  AG sessions={len(hud._LEDGER.sessions)}")
        from server.ledger import COMPONENTS, HOUR
        from contextlib import closing
        for window, hours in (("24h",24),("30d",720)):
            view = hud.get_usage_cockpit(window)
            with closing(hud._LEDGER._connect()) as db:
                sums = ", ".join(f"coalesce(sum({field}), 0)" for field in COMPONENTS)
                raw = db.execute(f"SELECT {sums},count(*) FROM usage_events WHERE ts_ms BETWEEN ? AND ?",
                                 (view["as_of_ms"]-hours*HOUR,view["as_of_ms"])).fetchone()
            agg = tuple(view["summary"][field] for field in (*COMPONENTS,"events"))
            assert raw == agg, (window,raw,agg)
        print("Raw SQL parity: 24h and 30d, six token components plus event count")
        print("Input cache read rates:", {k: v["input_cache_read_rate"] for k, v in c["summary"]["by_engine"].items()})
        try:
            open_p95 = measure("handler open_dashboard + JSON", lambda: json.dumps(hud.open_dashboard(window="24h")), 501)
            def poll_json():
                state = hud._LEDGER.state
                result = hud.poll_usage_delta(state["seq"], "24h", int(time.time() // 60))
                assert result["unchanged"]
                return json.dumps(result)
            poll_p95 = measure("handler unchanged poll + JSON", poll_json, 501)
        finally:
            hud._LEDGER.stop.set()
            hud._LEDGER.thread.join()
        stdio(data, 200)
        if open_p95 > 4 or poll_p95 > 1:
            raise SystemExit("Hot handler latency exceeded the requested budget")


if __name__ == "__main__":
    main()
