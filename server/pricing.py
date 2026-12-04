"""Pricing configuration and cost calculation for Antigravity Telemetry HUD."""

from __future__ import annotations

import json
import logging
import math
from tempfile import NamedTemporaryFile
from pathlib import Path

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
    "claude-opus": {"input": 5.00, "cache_read": 0.50, "cache_write_5m": 6.25, "cache_write_1h": 10.00, "output": 25.00},
    "claude-sonnet": {"input": 3.00, "cache_read": 0.30, "cache_write_5m": 3.75, "cache_write_1h": 6.00, "output": 15.00},
    "claude-haiku": {"input": 0.80, "cache_read": 0.08, "cache_write_5m": 1.00, "cache_write_1h": 1.60, "output": 4.00},
    "claude": {"input": 3.00, "cache_read": 0.30, "cache_write_5m": 3.75, "cache_write_1h": 6.00, "output": 15.00},
    "gpt-6.2-astra": {"input": 2.50, "cache_read": 0.25, "output": 15.00},
    "gpt-6.2-sol": {"input": 1.50, "cache_read": 0.15, "output": 8.00},
    "gpt-6.1-sol": {"input": 1.50, "cache_read": 0.15, "output": 8.00},
    "gpt-6-luna": {"input": 1.00, "cache_read": 0.10, "output": 4.00},
    "gpt-6-astra": {"input": 2.50, "cache_read": 0.25, "output": 15.00},
    "codex-auto-review": {"input": 1.50, "cache_read": 0.15, "output": 8.00},
    "gpt-5.4-mini": {"input": 0.40, "cache_read": 0.10, "output": 1.60},
    "gpt-5.4": {"input": 2.50, "cache_read": 0.625, "output": 10.00},
    "o3": {"input": 2.00, "cache_read": 0.50, "output": 8.00},
    "default": {"input": 1.25, "cache_read": 0.125, "output": 5.00},
}


def get_default_pricing() -> dict[str, dict[str, float]]:
    """Return a deep copy of the default pricing table."""
    return {k: dict(v) for k, v in DEFAULT_PRICING.items()}


def _pricing_file(data_dir: str | Path | None) -> Path | None:
    if not data_dir:
        return None
    return Path(data_dir) / "pricing.json"


def _normalize(entry):
    fields = ("input", "cache_read", "output", "cache_write_5m", "cache_write_1h")
    rates = {key: float(entry.get(key, 0)) for key in fields if key in fields[:3] or key in entry}
    if not all(math.isfinite(rate) for rate in rates.values()):
        raise ValueError("Prices must be finite")
    return {key: max(0.0, rate) for key, rate in rates.items()}


def load_pricing(data_dir):
    pricing = get_default_pricing()
    path = _pricing_file(data_dir)
    if path and path.exists():
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            pricing.update({k: _normalize(v) for k, v in entries.items() if isinstance(v, dict)})
        except (AttributeError, OSError, TypeError, ValueError) as exc:
            logging.warning("Unable to read pricing table: %s", type(exc).__name__)
    return pricing


def save_pricing(data_dir, pricing):
    normalized = {k.strip(): _normalize(v) for k, v in pricing.items()
                  if isinstance(k, str) and k.strip() and isinstance(v, dict)}
    normalized.setdefault("default", dict(DEFAULT_PRICING["default"]))
    path = _pricing_file(data_dir)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as tmp:
            json.dump(normalized, tmp, ensure_ascii=False, indent=2)
        Path(tmp.name).replace(path)
    return normalized


def explicit_rate(model, pricing):
    name = (model or "").lower()
    matches = [k for k in pricing if k != "default" and k.lower() in name]
    key = max(matches, key=lambda k: (name.startswith(k.lower()), len(k)), default=None)
    return pricing.get(key)


def match_model_price(model, pricing):
    return explicit_rate(model, pricing) or pricing.get("default", DEFAULT_PRICING["default"])


def is_model_explicitly_priced(model, pricing):
    return explicit_rate(model, pricing) is not None


def cost_and_net(p, uncached, read, write5, write1, output):
    base = p["input"]
    savings = (read * (base - p["cache_read"])
               + write5 * (base - p.get("cache_write_5m", base * 1.25))
               + write1 * (base - p.get("cache_write_1h", base * 2)))
    list_cost = (uncached + read + write5 + write1) * base + output * p["output"]
    return (list_cost - savings) / 1e6, savings / 1e6


def calculate_cost(model, input_tokens, cache_read_tokens, output_tokens, pricing):
    cost, net = cost_and_net(match_model_price(model, pricing), input_tokens, cache_read_tokens,
                             0, 0, output_tokens)
    return cost, max(0.0, net)


def calculate_canonical_cost(model, uncached_in, cache_read, cache_write_5m, cache_write_1h, output, pricing):
    rate = explicit_rate(model, pricing)
    if rate is None:
        return 0.0, 0.0, False
    cost, net = cost_and_net(rate, uncached_in, cache_read, cache_write_5m, cache_write_1h, output)
    return cost, max(0.0, net), True
