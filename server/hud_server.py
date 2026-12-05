"""Offline Telemetry HUD MCP App."""
import argparse
from functools import lru_cache, wraps
import json
import os
from pathlib import Path
import sys
from threading import Lock
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.ledger import DEFAULT_DIRS, UsageLedger  # noqa: E402
from server.parser import load_conversation_detail, project_overview  # noqa: E402
from server.pricing import get_default_pricing, load_pricing, save_pricing as persist_pricing  # noqa: E402

APP_URI = "ui://telemetry-hud/app.html"
parser = argparse.ArgumentParser(description=__doc__, add_help=__name__ == "__main__")
for source, default in dict(DEFAULT_DIRS, data=ROOT / ".data").items():
    parser.add_argument(f"--{source}_dir", type=Path,
                        default=os.environ.get(f"TELEMETRY_HUD_{source.upper()}_DIR") or default)
dirs = vars(parser.parse_known_args()[0])
_LEDGER = None
_init = Lock()


def _get_ledger():
    global _LEDGER
    if _LEDGER is None or not _LEDGER.ready.is_set():
        with _init:
            if _LEDGER is None:
                _LEDGER = UsageLedger(**dirs, enable_zst_backfill=os.getenv("TELEMETRY_HUD_DISABLE_ZST") != "1")
            _LEDGER.start()
    if _LEDGER.failure and not _LEDGER.synced:
        raise RuntimeError("Telemetry indexing failed") from _LEDGER.failure
    return _LEDGER


def app_html() -> str:
    path = Path(os.getenv("TELEMETRY_HUD_APP_HTML") or ROOT / "server/app.html")
    return path.read_text(encoding="utf-8") if path.exists() else "<html><body>Telemetry HUD UI bundle missing.</body></html>"


def get_usage_cockpit(window: str = "24h") -> dict[str, Any]:
    ledger = _get_ledger()
    return ledger.query_cockpit(window, ledger.pricing)


@lru_cache(maxsize=24)
def _snapshot(ledger, seq, prices, minute, days, model, window, conversation_id):
    if window is None:
        if days == 14 and model in (None, "all"):
            return ledger.overview
        return project_overview(ledger.sessions.values(), days, model)
    overview = _snapshot(ledger, seq, prices, minute, days, None, None, None)
    selected = conversation_id or next((c["conversation_id"] for c in overview["conversations"]), None)
    k = overview["kpis"]
    summary = (f"Last {days} days across {k['conversation_count']} sessions: "
               f"cache hit rate {k['cache_hit_rate']:.1%}, estimated cost ${k['actual_cost']:.4f}, "
               f"{k['tool_call_count']} tool calls ({k['error_count']} protocol errors).")
    return dict(summary=summary, cockpit=ledger.query_cockpit(window, ledger.pricing), overview=overview,
                selected_conversation_id=selected, selected_detail=get_conversation_detail(selected) if selected else None,
                pricing=ledger.pricing)


def _response(days, model=None, window=None, conversation_id=None):
    ledger = _get_ledger()
    return _snapshot(ledger, ledger.state["seq"], ledger.pricing_version, int(time.time() // 60),
                     days, model, window, conversation_id)


def open_dashboard(conversation_id: str | None = None, days: int = 14, window: str = "24h") -> dict[str, Any]:
    return _response(days, window=window, conversation_id=conversation_id)


def get_overview(days: int = 14, model_filter: str | None = None) -> dict[str, Any]:
    return _response(days, model_filter)


def get_conversation_detail(conversation_id: str) -> dict[str, Any]:
    ledger = _LEDGER
    if ledger and (detail := ledger.sessions.get(conversation_id)) is not None:
        return detail
    pricing = ledger.pricing if ledger else load_pricing(dirs["data_dir"])
    return load_conversation_detail(dirs["brain_dir"], pricing, conversation_id)


def get_pricing() -> dict[str, Any]:
    pricing = _LEDGER.pricing if _LEDGER else load_pricing(dirs["data_dir"])
    return dict(pricing=pricing, defaults=get_default_pricing())


def save_pricing(pricing: dict[str, dict[str, float]]) -> dict[str, Any]:
    with _init:
        saved = _LEDGER.update_pricing(pricing) if _LEDGER else persist_pricing(dirs["data_dir"], pricing)
    return dict(pricing=saved, saved=True)


def poll_usage_delta(since_seq: int = 0, window: str = "24h", last_bucket_minute: int = 0) -> dict[str, Any]:
    ledger = _get_ledger()
    return ledger.poll_delta(since_seq, window, ledger.pricing, last_bucket_minute)


def _result(payload):
    from mcp.types import CallToolResult, TextContent

    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return CallToolResult(content=[TextContent(type="text", text=text)], structuredContent=payload)


@lru_cache(maxsize=8)
def _dashboard_result(ledger, seq, prices, minute, days, window, conversation_id):
    return _result(_snapshot(ledger, seq, prices, minute, days, None, window, conversation_id))


@wraps(open_dashboard)
def _wire_dashboard(conversation_id=None, days=14, window="24h"):
    ledger = _get_ledger()
    return _dashboard_result(ledger, ledger.state["seq"], ledger.pricing_version,
                             int(time.time() // 60), days, window, conversation_id)


@wraps(poll_usage_delta)
def _wire_poll(**arguments):
    return _result(poll_usage_delta(**arguments))


entrypoints = [{"type": kind, "title": "Telemetry HUD"} for kind in ("aux_pane", "global")]
tools = (
    (open_dashboard, "Telemetry HUD", "Open the local three-engine usage dashboard and selected conversation."),
    (get_overview, "Get Telemetry Overview", "Aggregate Antigravity cache, cost and tool usage over a day range."),
    (get_usage_cockpit, "Get Multi-Engine Usage Cockpit", "Query usage and cache diagnostics for 5h, 24h, 7d or 30d."),
    (get_conversation_detail, "Get Conversation Telemetry Detail", "Inspect turns and tool use in one conversation."),
    (get_pricing, "Get Model Pricing", "Read the active rates and default prices in USD per million tokens."),
    (save_pricing, "Save Model Pricing", "Persist model rates in the local pricing table."),
    (poll_usage_delta, "Poll Usage Delta", "Return activity or a changed usage snapshot since the supplied version."),
)


@lru_cache(maxsize=1)
def _mcp_app():
    from mcp.server.fastmcp import FastMCP

    app = FastMCP("telemetry-hud")
    app.resource(APP_URI, name="Telemetry HUD", mime_type="text/html;profile=mcp-app",
                 meta={"ui": {"prefersBorder": False}})(app_html)
    for tool, title, description in tools:
        meta = {"ui": {"visibility": ["app", "model"] if tool == get_overview else ["app"]}}
        if tool == open_dashboard:
            meta = {"ui": {"resourceUri": APP_URI}, "com.google.antigravity/ui": {"entrypoints": entrypoints}}
        handler = {open_dashboard: _wire_dashboard, poll_usage_delta: _wire_poll}.get(tool, tool)
        app.tool(title=title, description=description, meta=meta)(handler)
    return app


def __getattr__(name):
    # MCP hosts may import hud_server.mcp. The desktop transport needs only the tools.
    if name == "mcp":
        return _mcp_app()
    raise AttributeError(name)


if __name__ == "__main__":
    _mcp_app().run(transport="stdio")
