# Telemetry HUD (Antigravity Prompt Cache & Cost Diagnostics)

A **100% local, read-only** MCP App plugin for **Google Antigravity** that renders directly inside the Antigravity side pane (`aux_pane`).

> **Why did your Prompt Cache hit rate drop from 90%+ to 86%?**
> Warm consecutive turns still hit **95%+**. Most cache drain comes from two silent culprits: **mid-session model switching** (isolated KV caches across models) and **idle TTL expiration (>5m)** on large contexts—while naive log parsers also inflate "tool errors" by counting background `RUNNING` tasks as failures.

---

## Dashboard Preview

### Overview · Global KPIs & Uncached Token Attribution
![Telemetry HUD Overview](assets/dashboard-overview.png)

### Session Detail · Per-Turn Drop Timeline & Root Cause Badges
![Telemetry HUD Session Detail](assets/dashboard-detail.png)

---

## How It Works

![How Telemetry HUD Diagnoses Prompt Cache Drain](assets/how-it-works.png)

---

## What You Get After Installing

1. **Uncached Token Attribution** — Splits every input token into 4 buckets (`In-Session Model Switch`, `Idle TTL Expired (>5m)`, `Warm Active (≤5m)`, `First-Turn Cold Base`) so you know *why* cache missed.
2. **Per-Turn Cache Drop Timeline** — Visualizes hit-rate drops vs. context size growth and tags exact turns with `Model Switch`, `TTL Expired`, or `Context Spike`.
3. **Accurate 1:1 Tool & Exit Auditing** — Separates async `RUNNING` background tasks and shell `exit != 0` codes from genuine protocol errors, attributing failures 1:1 instead of blaming parallel sibling tools.
4. **Tiered Model Cost & Savings Estimator** — Preconfigured tiered pricing for Gemini 4 / 3.8 / 2.5 and Claude families, editable live in the **Pricing** tab (`pricing.json`).
5. **1-Click Chat Diagnosis & Bilingual UI** — Send a structured optimization summary straight to your active chat, and toggle between **EN / 中文** in the header.

---

## Installation

### Prerequisites
- **Google Antigravity** desktop app
- **Python 3.10+**
- Recommended: [`uv`](https://docs.astral.sh/uv/) (if `uv` is not installed, `install.py` automatically falls back to your Python environment or creates an isolated `.venv` inside the plugin folder)

### One-Command Install (macOS / Linux / Windows)

```bash
git clone https://github.com/Frankreal95/telemetry-hud.git
cd telemetry-hud
python3 install.py
```

*(On Windows, run `python install.py` if `python3` is not aliased.)*

To uninstall cleanly:

```bash
python3 install.py --uninstall
```

### Usage in Antigravity
1. Reload plugins or restart Antigravity after running `install.py`.
2. Open the **Telemetry HUD** panel from the side-pane entrypoints, or ask the agent:
   - `"Open the Telemetry HUD dashboard"`
   - `"Diagnose my cache hit rate and token cost over the last 7 days"`
   - `"Show which turn caused a cache drop in the latest session"`

---

## Privacy & Security

- **100% Local Read-Only**: Reads only `~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl` on your machine.
- **Zero Network Calls / Zero Telemetry**: The MCP server makes no outbound HTTP requests and ships as a single self-contained `app.html` bundle.
- **No Lock-In**: Custom model pricing is stored locally in `pricing.json` inside the plugin's data directory.

---

## Development & Tests

```bash
# Run unit & MCP stdio protocol tests (100% synthetic fixtures)
python3 -m unittest discover -s tests -v

# Rebuild single-file UI bundle (requires Node.js)
cd ui && npm install && node build.mjs
```

## License

[MIT](LICENSE)
