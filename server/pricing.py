"""Pricing configuration and cost calculation for Antigravity Telemetry HUD."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Reference prices in USD per 1M tokens. Users can edit and persist these in pricing.json.
DEFAULT_PRICING: dict[str, dict[str, float]] = {
    "gemini-flash": {"input": 0.15, "cache_read": 0.015, "output": 0.60},
    "gemini-3.8-flash": {"input": 0.15, "cache_read": 0.015, "output": 0.60},
    "gemini-4-argon": {"input": 0.30, "cache_read": 0.03, "output": 1.20},
    "gemini-4-hydrogen": {"input": 1.25, "cache_read": 0.125, "output": 5.00},
    "gemini-4-neon": {"input": 1.25, "cache_read": 0.125, "output": 5.00},
    "gemini-pro-orchestrator": {"input": 1.25, "cache_read": 0.125, "output": 5.00},
    "gemini-4-carbon": {"input": 2.50, "cache_read": 0.25, "output": 10.00},
    "gemini-3": {"input": 1.25, "cache_read": 0.125, "output": 5.00},
    "gemini-2.5-pro": {"input": 1.25, "cache_read": 0.3125, "output": 10.00},
    "gemini-2.5-flash": {"input": 0.15, "cache_read": 0.0375, "output": 0.60},
    "claude-opus": {"input": 5.00, "cache_read": 0.50, "output": 25.00},
    "claude-sonnet": {"input": 3.00, "cache_read": 0.30, "output": 15.00},
    "claude": {"input": 3.00, "cache_read": 0.30, "output": 15.00},
    "default": {"input": 1.25, "cache_read": 0.125, "output": 5.00},
}


def get_default_pricing() -> dict[str, dict[str, float]]:
    """Return a deep copy of the default pricing table."""
    return {k: dict(v) for k, v in DEFAULT_PRICING.items()}


def _pricing_file(data_dir: str | Path | None) -> Path | None:
    if not data_dir:
        return None
    return Path(data_dir) / "pricing.json"


def _normalize_entry(entry: dict[str, Any]) -> dict[str, float]:
    return {
        "input": max(0.0, float(entry.get("input", 0.0))),
        "cache_read": max(0.0, float(entry.get("cache_read", 0.0))),
        "output": max(0.0, float(entry.get("output", 0.0))),
    }


def load_pricing(data_dir: str | Path | None) -> dict[str, dict[str, float]]:
    """Load pricing from <data_dir>/pricing.json, falling back to DEFAULT_PRICING."""
    pricing = get_default_pricing()
    path = _pricing_file(data_dir)
    if path and path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key, val in raw.items():
                    if isinstance(key, str) and isinstance(val, dict):
                        pricing[key] = _normalize_entry(val)
        except (OSError, ValueError, TypeError):
            pass
    return pricing


def save_pricing(
    data_dir: str | Path | None, pricing: dict[str, dict[str, Any]]
) -> dict[str, dict[str, float]]:
    """Validate, normalize, and persist pricing to <data_dir>/pricing.json."""
    normalized: dict[str, dict[str, float]] = {}
    for key, val in pricing.items():
        if isinstance(key, str) and key.strip() and isinstance(val, dict):
            normalized[key.strip()] = _normalize_entry(val)
    if "default" not in normalized:
        normalized["default"] = dict(DEFAULT_PRICING["default"])

    path = _pricing_file(data_dir)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(normalized, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return normalized


def match_model_price(
    model: str | None, pricing: dict[str, dict[str, float]]
) -> dict[str, float]:
    """Match a model name by exact key or longest prefix; fallback to 'default'."""
    if model:
        lowered = model.lower()
        if lowered in pricing:
            return pricing[lowered]
        # Longest prefix match first (excluding 'default')
        candidates = [k for k in pricing if k != "default" and lowered.startswith(k.lower())]
        if candidates:
            best = max(candidates, key=len)
            return pricing[best]
        # Substring match fallback
        sub_candidates = [k for k in pricing if k != "default" and k.lower() in lowered]
        if sub_candidates:
            best = max(sub_candidates, key=len)
            return pricing[best]
    return pricing.get("default", DEFAULT_PRICING["default"])


def calculate_cost(
    model: str | None,
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    pricing: dict[str, dict[str, float]],
) -> tuple[float, float]:
    """Return (actual_cost_usd, cache_savings_usd)."""
    p = match_model_price(model, pricing)
    total_input = input_tokens + cache_read_tokens
    actual_cost = (
        input_tokens * p["input"]
        + cache_read_tokens * p["cache_read"]
        + output_tokens * p["output"]
    ) / 1_000_000.0
    uncached_cost = (
        total_input * p["input"] + output_tokens * p["output"]
    ) / 1_000_000.0
    cache_savings = max(0.0, uncached_cost - actual_cost)
    return actual_cost, cache_savings
