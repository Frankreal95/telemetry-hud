"""Antigravity Telemetry HUD MCP App Server."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Any

# Ensure parent plugin directory is on sys.path when invoked as a script.
_SERVER_DIR = Path(__file__).resolve().parent
_ROOT_DIR = _SERVER_DIR.parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from mcp.server.fastmcp import FastMCP

from server.parser import load_conversation_detail, load_overview
from server.pricing import get_default_pricing, load_pricing, save_pricing as persist_pricing

APP_URI = "ui://telemetry-hud/app.html"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Antigravity Telemetry HUD MCP Server")
    parser.add_argument(
        "--data_dir",
        default=os.environ.get("TELEMETRY_HUD_DATA_DIR", ""),
        help="Persistent data directory for pricing.json",
    )
    parser.add_argument(
        "--brain_dir",
        default=os.environ.get(
            "TELEMETRY_HUD_BRAIN_DIR",
            str(Path.home() / ".gemini" / "antigravity" / "brain"),
        ),
        help="Antigravity brain directory containing conversation transcripts",
    )
    args, _unknown = parser.parse_known_args()
    return args


_ARGS = _parse_args()
_DATA_DIR = Path(_ARGS.data_dir) if _ARGS.data_dir else (_ROOT_DIR / ".data")
_BRAIN_DIR = Path(_ARGS.brain_dir)

mcp = FastMCP("telemetry-hud")


def _app_html_path() -> Path:
    override = os.environ.get("TELEMETRY_HUD_APP_HTML", "").strip()
    if override:
        return Path(override)
    return _SERVER_DIR / "app.html"


@mcp.resource(
    APP_URI,
    name="Telemetry HUD",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def app_html() -> str:
    """Serve the single-file MCP App HTML document."""
    path = _app_html_path()
    if not path.exists():
        return "<!doctype html><html><body><p>Telemetry HUD UI bundle missing.</p></body></html>"
    return path.read_text(encoding="utf-8")


@mcp.tool(
    name="open_dashboard",
    title="Telemetry HUD",
    description="Open the Telemetry HUD dashboard showing prompt cache hit rate, token cost, and agent efficiency.",
    meta={
        "ui": {"resourceUri": APP_URI},
        "com.google.antigravity/ui": {
            "entrypoints": [
                {"type": "aux_pane", "title": "Telemetry HUD"},
                {"type": "global", "title": "Telemetry HUD"},
            ]
        },
    },
)
def open_dashboard(
    conversation_id: str | None = None, days: int = 14
) -> dict[str, Any]:
    """Return initial overview telemetry and optional selected conversation ID."""
    pricing = load_pricing(_DATA_DIR)
    overview = load_overview(_BRAIN_DIR, pricing, days=days)
    selected_id = conversation_id
    if not selected_id and overview["conversations"]:
        selected_id = overview["conversations"][0]["conversation_id"]
    selected_detail = (
        load_conversation_detail(_BRAIN_DIR, pricing, selected_id)
        if selected_id
        else None
    )
    kpis = overview["kpis"]
    warm_rate = overview.get("cache_diagnostics", {}).get("warm_hit_rate", kpis["cache_hit_rate"])
    summary_text = (
        f"Last {days} days across {kpis['conversation_count']} sessions: "
        f"global cache hit rate {kpis['cache_hit_rate'] * 100:.1f}% "
        f"(warm active {warm_rate * 100:.1f}%), "
        f"est. cost ${kpis['actual_cost']:.4f} (saved ${kpis['cache_savings']:.4f}), "
        f"{kpis['tool_call_count']} tool calls with {kpis['execution_success_rate'] * 100:.1f}% success rate "
        f"({kpis['error_count']} protocol errors)."
    )
    return {
        "summary": summary_text,
        "overview": overview,
        "selected_conversation_id": selected_id,
        "selected_detail": selected_detail,
        "pricing": pricing,
    }


@mcp.tool(
    name="get_overview",
    title="Get Telemetry Overview",
    description="Query aggregated cache hit rate, token cost, and agent behavior telemetry.",
    meta={"ui": {"visibility": ["app", "model"]}},
)
def get_overview(days: int = 14, model_filter: str | None = None) -> dict[str, Any]:
    """Query overview telemetry for the given time window and optional model filter."""
    pricing = load_pricing(_DATA_DIR)
    return load_overview(_BRAIN_DIR, pricing, days=days, model_filter=model_filter)


@mcp.tool(
    name="get_conversation_detail",
    title="Get Conversation Telemetry Detail",
    description="Load step-by-step cache hit rate, token usage, and tool breakdown for one conversation.",
    meta={"ui": {"visibility": ["app"]}},
)
def get_conversation_detail(conversation_id: str) -> dict[str, Any]:
    """Load step-level telemetry for a specific conversation."""
    pricing = load_pricing(_DATA_DIR)
    return load_conversation_detail(_BRAIN_DIR, pricing, conversation_id)


@mcp.tool(
    name="get_pricing",
    title="Get Model Pricing",
    description="Return current model token pricing configuration (USD per 1M tokens).",
    meta={"ui": {"visibility": ["app"]}},
)
def get_pricing() -> dict[str, Any]:
    """Return current pricing table and defaults."""
    return {
        "pricing": load_pricing(_DATA_DIR),
        "defaults": get_default_pricing(),
    }


@mcp.tool(
    name="save_pricing",
    title="Save Model Pricing",
    description="Persist updated model token pricing configuration (USD per 1M tokens).",
    meta={"ui": {"visibility": ["app"]}},
)
def save_pricing(pricing: dict[str, dict[str, float]]) -> dict[str, Any]:
    """Save edited pricing table to pricing.json."""
    saved = persist_pricing(_DATA_DIR, pricing)
    return {"pricing": saved, "saved": True}


if __name__ == "__main__":
    mcp.run(transport="stdio")
