# Telemetry HUD v3.1

An offline MCP App for the Antigravity side pane. See how many tokens each engine used, what that usage would cost at API rates, and where prompt caching saved money.

![Telemetry HUD v3.1 — Animated Lulu & 3-Engine Cockpit](assets/lulu-showcase.svg)

## Inside the cockpit

- **3-engine unified cockpit.** Compare Google Antigravity, OpenAI Codex CLI, and Anthropic Claude Code side by side. Select an engine to see its per-model breakdown.
- **Live Lulu & DOOM pixel-fire oven.** Each engine has its own activity scene. While **Cooking**, four Lulus orbit a central bonfire. Each engine’s token count over the last minute sets its orbit speed, from 0.9 to 3.4 rad/s. Two Lulus tend a bowl and read while **Simmering**, or sip tea and nap on the mint pedestal while **Idle**. Choose **🐾 Pet** to turn a local photo into a sticker for the same scenes, or **Reset Lulu** to bring Lulu back.
- **Provider gauges.** The segmented battery shows cache hit rate. The ring shows remaining quota for the Codex weekly window (or another reported window) and the Claude five-hour window. A dashed ring marks unavailable quota.
- **Unified cache hit rate & drop diagnostics.** Across all three engines, `input_cache_read_rate` divides cached input reads by total input. Net savings includes 5-minute and 1-hour cache-write premiums and can be negative. Compare adjacent samples to locate a drop, then drill into Antigravity turns, tool calls, and skills.
- **392× faster hot path & 50.5% leaner code.** SQLite WAL hourly rollups and a versioned cache brought dashboard hot p95 from 404.6 ms to 1.03 ms in the v3 reference benchmark. The code reduction covers the eight production source files.
- **Bilingual controls & dual themes.** Switch instantly between **EN / 中文** and choose Tesla Mint or Obsidian Dark.
- **100% offline & private.** The dashboard makes zero network calls. Its self-contained UI uses a `default-src 'none'` Content Security Policy. Prompts and conversation titles stay out of SQLite and its WAL.

## Install

With Google Antigravity and Python 3.10+ installed, download or clone this repository. From its root, run:

```bash
python3 install.py
```

On Windows, use `python install.py`. The installer prefers `uv` and can create a local virtual environment. Reload plugins or restart Antigravity, then open **Telemetry HUD** in the side pane. To remove it, run `python3 install.py --uninstall`.

The ledger reads local Antigravity, Codex CLI, and Claude Code logs. For optional Claude stream logs, set `TELEMETRY_HUD_CLAUDE_STREAMS_DIR` in the MCP server environment to a directory with one `<run>/stream.jsonl` file per run. It defaults to `~/.claude/stream-runs`. Edit model rates in the **Pricing** tab.

## Development

```bash
# Run the tests
uv run --with "mcp>=1.2.0,<2" python -m unittest discover -s tests -v

# Benchmark hot handlers and stdio using an isolated ledger copy
uv run --with "mcp>=1.2.0,<2" python tests/bench_dashboard.py

# Rebuild the bundled UI
cd ui && npm ci && node build.mjs
```

[MIT License](LICENSE)
