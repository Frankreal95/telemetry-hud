"""Local Antigravity transcript.jsonl parser and telemetry aggregator."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

from .pricing import calculate_cost


def _parse_ts(ts_str: str | None) -> datetime | None:
    if not ts_str or not isinstance(ts_str, str):
        return None
    try:
        if ts_str.endswith("Z"):
            ts_str = ts_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(ts_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _clean_title(text: str | None) -> str:
    if not text or not isinstance(text, str):
        return ""
    single = " ".join(text.strip().split())
    if len(single) > 80:
        return single[:77] + "..."
    return single


def _extract_skill_name(path_str: str) -> str | None:
    if not path_str.endswith("SKILL.md"):
        return None
    parts = Path(path_str).parts
    if len(parts) >= 2:
        return parts[-2]
    return "SKILL.md"


def parse_conversation(
    transcript_path: Path, pricing: dict[str, dict[str, float]]
) -> dict[str, Any] | None:
    """Parse a single transcript.jsonl file into structured telemetry."""
    if not transcript_path.exists():
        return None

    # transcript_path is <brain>/<conv_id>/.system_generated/logs/transcript.jsonl
    try:
        conv_id = transcript_path.parents[2].name
    except IndexError:
        conv_id = transcript_path.parent.name

    title = ""
    steps: list[dict[str, Any]] = []
    tool_counts: Counter[str] = Counter()
    tool_error_counts: Counter[str] = Counter()
    tool_nonzero_counts: Counter[str] = Counter()
    skill_counts: Counter[str] = Counter()
    subagent_count = 0
    done_generic = 0
    total_generic = 0
    error_count = 0
    background_task_count = 0
    nonzero_exit_count = 0

    prev_ts: datetime | None = None
    prev_planner_ts: datetime | None = None
    prev_model: str | None = None
    prev_hit_rate: float | None = None
    planner_idx = 0
    last_planner_tools: list[str] = []
    generic_idx_in_turn = 0

    try:
        raw_lines = transcript_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        step_type = obj.get("type")
        status = str(obj.get("status") or "")
        ts = _parse_ts(obj.get("created_at"))
        duration_sec = 0.0
        if ts is not None and prev_ts is not None:
            delta = (ts - prev_ts).total_seconds()
            duration_sec = max(0.0, min(300.0, delta))
        if ts is not None:
            prev_ts = ts

        if step_type == "USER_INPUT":
            if not title:
                title = _clean_title(obj.get("content"))
            last_planner_tools = []
            generic_idx_in_turn = 0
            continue

        if step_type == "GENERIC":
            mapped_tool = (
                last_planner_tools[generic_idx_in_turn]
                if generic_idx_in_turn < len(last_planner_tools)
                else (last_planner_tools[0] if len(last_planner_tools) == 1 else None)
            )
            generic_idx_in_turn += 1

            if status == "RUNNING":
                background_task_count += 1
                continue

            total_generic += 1
            if status in ("DONE", ""):
                done_generic += 1
                content = str(obj.get("content") or "")
                if (
                    "Command exited with code " in content
                    and "Command exited with code 0." not in content
                ):
                    nonzero_exit_count += 1
                    if mapped_tool:
                        tool_nonzero_counts[mapped_tool] += 1
            else:
                error_count += 1
                if mapped_tool:
                    tool_error_counts[mapped_tool] += 1
                if steps:
                    steps[-1]["tool_errors"] = steps[-1].get("tool_errors", 0) + 1
            continue

        if step_type == "PLANNER_RESPONSE":
            planner_idx += 1
            model = str(obj.get("model") or "unknown")
            input_tokens = int(obj.get("input_tokens") or 0)
            cache_read_tokens = int(obj.get("cache_read_tokens") or 0)
            output_tokens = int(obj.get("output_tokens") or 0)
            total_input = input_tokens + cache_read_tokens
            hit_rate = (cache_read_tokens / total_input) if total_input > 0 else 0.0

            idle_gap_sec = (
                max(0.0, (ts - prev_planner_ts).total_seconds())
                if (ts is not None and prev_planner_ts is not None)
                else 0.0
            )
            switched_model = prev_model is not None and model != prev_model
            if planner_idx == 1:
                turn_bucket = "first_turn"
            elif switched_model:
                turn_bucket = "model_switch"
            elif idle_gap_sec > 300:
                turn_bucket = "ttl_expired"
            else:
                turn_bucket = "warm_active"

            cache_drop = False
            if planner_idx >= 2 and total_input > 0:
                if prev_hit_rate is not None and (prev_hit_rate - hit_rate) > 0.25:
                    cache_drop = True
                elif input_tokens > 15000 and hit_rate < 0.5:
                    cache_drop = True

            cache_drop_reason = ""
            if cache_drop:
                if switched_model:
                    cache_drop_reason = "model_switch"
                elif idle_gap_sec > 300:
                    cache_drop_reason = "ttl_expired"
                elif input_tokens >= 15000:
                    cache_drop_reason = "context_spike"
                else:
                    cache_drop_reason = "other"

            actual_cost, cache_savings = calculate_cost(
                model, input_tokens, cache_read_tokens, output_tokens, pricing
            )

            raw_tcs = obj.get("tool_calls") or []
            step_tools: list[str] = []
            if isinstance(raw_tcs, list):
                for tc in raw_tcs:
                    if not isinstance(tc, dict):
                        continue
                    tname = str(tc.get("name") or "")
                    if not tname:
                        continue
                    step_tools.append(tname)
                    tool_counts[tname] += 1
                    if tname == "invoke_subagent":
                        subagent_count += 1
                    elif tname == "read_file":
                        args = tc.get("args")
                        if isinstance(args, dict):
                            p = str(args.get("Path") or "")
                            sname = _extract_skill_name(p)
                            if sname:
                                skill_counts[sname] += 1

            last_planner_tools = step_tools
            generic_idx_in_turn = 0
            step_tool_errors = 0
            if status and status not in ("DONE", "RUNNING"):
                error_count += 1
                step_tool_errors = 1
                if len(step_tools) == 1:
                    tool_error_counts[step_tools[0]] += 1

            steps.append(
                {
                    "step_index": int(obj.get("step_index") or planner_idx),
                    "planner_turn": planner_idx,
                    "model": model,
                    "prev_model": prev_model or "",
                    "input_tokens": input_tokens,
                    "cache_read_tokens": cache_read_tokens,
                    "output_tokens": output_tokens,
                    "total_input": total_input,
                    "cache_hit_rate": round(hit_rate, 4),
                    "cache_drop": cache_drop,
                    "cache_drop_reason": cache_drop_reason,
                    "turn_bucket": turn_bucket,
                    "idle_gap_sec": round(idle_gap_sec, 1),
                    "actual_cost": round(actual_cost, 6),
                    "cache_savings": round(cache_savings, 6),
                    "tools": step_tools,
                    "tool_errors": step_tool_errors,
                    "status": status or "DONE",
                    "created_at": obj.get("created_at") or "",
                    "duration_sec": round(duration_sec, 2),
                }
            )
            if total_input > 0:
                prev_hit_rate = hit_rate
            prev_model = model
            if ts is not None:
                prev_planner_ts = ts

    if not steps and not title:
        return None

    total_in = sum(s["input_tokens"] for s in steps)
    total_cr = sum(s["cache_read_tokens"] for s in steps)
    total_out = sum(s["output_tokens"] for s in steps)
    denom = total_in + total_cr
    conv_hit_rate = (total_cr / denom) if denom > 0 else 0.0
    total_cost = sum(s["actual_cost"] for s in steps)
    total_saved = sum(s["cache_savings"] for s in steps)
    last_ts = next((s["created_at"] for s in reversed(steps) if s["created_at"]), "")
    primary_model = Counter(s["model"] for s in steps).most_common(1)[0][0] if steps else "unknown"

    return {
        "conversation_id": conv_id,
        "title": title or f"Session {conv_id[:8]}",
        "primary_model": primary_model,
        "created_at": steps[0]["created_at"] if steps else "",
        "updated_at": last_ts,
        "step_count": len(steps),
        "input_tokens": total_in,
        "cache_read_tokens": total_cr,
        "output_tokens": total_out,
        "cache_hit_rate": round(conv_hit_rate, 4),
        "actual_cost": round(total_cost, 6),
        "cache_savings": round(total_saved, 6),
        "cache_drop_count": sum(1 for s in steps if s["cache_drop"]),
        "tool_call_count": sum(tool_counts.values()),
        "done_generic": done_generic,
        "total_generic": total_generic,
        "error_count": error_count,
        "background_task_count": background_task_count,
        "nonzero_exit_count": nonzero_exit_count,
        "subagent_count": subagent_count,
        "tool_counts": dict(tool_counts),
        "tool_error_counts": dict(tool_error_counts),
        "tool_nonzero_counts": dict(tool_nonzero_counts),
        "skill_counts": dict(skill_counts),
        "steps": steps,
    }


def _iter_transcripts(brain_dir: Path) -> list[Path]:
    if not brain_dir.exists():
        return []
    return sorted(brain_dir.glob("*/.system_generated/logs/transcript.jsonl"))


def load_overview(
    brain_dir: str | Path,
    pricing: dict[str, dict[str, float]],
    days: int = 14,
    model_filter: str | None = None,
) -> dict[str, Any]:
    """Aggregate global telemetry across conversations."""
    bdir = Path(brain_dir)
    cutoff: datetime | None = None
    if days and days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    parsed_convs: list[dict[str, Any]] = []
    available_models: set[str] = set()

    for path in _iter_transcripts(bdir):
        conv = parse_conversation(path, pricing)
        if not conv:
            continue
        for s in conv["steps"]:
            available_models.add(s["model"])

        if cutoff is not None:
            dt = _parse_ts(conv["updated_at"]) or _parse_ts(conv["created_at"])
            if dt is not None and dt < cutoff:
                continue

        if model_filter and model_filter != "all":
            if not any(s["model"] == model_filter for s in conv["steps"]):
                continue

        parsed_convs.append(conv)

    # Sort newest first
    parsed_convs.sort(
        key=lambda c: c["updated_at"] or c["created_at"] or "",
        reverse=True,
    )

    total_in = 0
    total_cr = 0
    total_out = 0
    total_cost = 0.0
    total_saved = 0.0
    total_done_generic = 0
    total_generic = 0
    total_errors = 0
    total_background_tasks = 0
    total_nonzero_exits = 0
    total_cache_drops = 0
    total_subagents = 0

    daily_map: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"date": "", "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "cost": 0.0, "calls": 0}
    )
    model_map: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"model": "", "calls": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "actual_cost": 0.0, "cache_savings": 0.0}
    )
    bucket_map: dict[str, dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "input_tokens": 0, "cache_read_tokens": 0}
    )
    global_tools: Counter[str] = Counter()
    global_tool_errors: Counter[str] = Counter()
    global_tool_nonzero: Counter[str] = Counter()
    global_skills: Counter[str] = Counter()

    for conv in parsed_convs:
        total_done_generic += conv["done_generic"]
        total_generic += conv["total_generic"]
        total_errors += conv["error_count"]
        total_background_tasks += conv.get("background_task_count", 0)
        total_nonzero_exits += conv.get("nonzero_exit_count", 0)
        total_subagents += conv["subagent_count"]
        global_tools.update(conv["tool_counts"])
        global_tool_errors.update(conv["tool_error_counts"])
        global_tool_nonzero.update(conv.get("tool_nonzero_counts", {}))
        global_skills.update(conv["skill_counts"])

        for s in conv["steps"]:
            if model_filter and model_filter != "all" and s["model"] != model_filter:
                continue
            total_in += s["input_tokens"]
            total_cr += s["cache_read_tokens"]
            total_out += s["output_tokens"]
            total_cost += s["actual_cost"]
            total_saved += s["cache_savings"]
            if s.get("cache_drop"):
                total_cache_drops += 1

            tb = s.get("turn_bucket") or "warm_active"
            b = bucket_map[tb]
            b["calls"] += 1
            b["input_tokens"] += s["input_tokens"]
            b["cache_read_tokens"] += s["cache_read_tokens"]

            day_key = (s["created_at"] or "")[:10] or "unknown"
            d = daily_map[day_key]
            d["date"] = day_key
            d["input_tokens"] += s["input_tokens"]
            d["cache_read_tokens"] += s["cache_read_tokens"]
            d["output_tokens"] += s["output_tokens"]
            d["cost"] += s["actual_cost"]
            d["calls"] += 1

            m = model_map[s["model"]]
            m["model"] = s["model"]
            m["calls"] += 1
            m["input_tokens"] += s["input_tokens"]
            m["cache_read_tokens"] += s["cache_read_tokens"]
            m["output_tokens"] += s["output_tokens"]
            m["actual_cost"] += s["actual_cost"]
            m["cache_savings"] += s["cache_savings"]

    denom = total_in + total_cr
    global_hit_rate = (total_cr / denom) if denom > 0 else 0.0
    exec_success_rate = (total_done_generic / total_generic) if total_generic > 0 else 1.0

    daily_series = []
    for day_key in sorted(daily_map.keys()):
        if day_key == "unknown":
            continue
        d = daily_map[day_key]
        d_denom = d["input_tokens"] + d["cache_read_tokens"]
        daily_series.append(
            {
                "date": d["date"],
                "input_tokens": d["input_tokens"],
                "cache_read_tokens": d["cache_read_tokens"],
                "output_tokens": d["output_tokens"],
                "cache_hit_rate": round((d["cache_read_tokens"] / d_denom) if d_denom > 0 else 0.0, 4),
                "cost": round(d["cost"], 6),
                "calls": d["calls"],
            }
        )

    model_breakdown = []
    for m in model_map.values():
        m_denom = m["input_tokens"] + m["cache_read_tokens"]
        model_breakdown.append(
            {
                "model": m["model"],
                "calls": m["calls"],
                "input_tokens": m["input_tokens"],
                "cache_read_tokens": m["cache_read_tokens"],
                "output_tokens": m["output_tokens"],
                "cache_hit_rate": round((m["cache_read_tokens"] / m_denom) if m_denom > 0 else 0.0, 4),
                "actual_cost": round(m["actual_cost"], 6),
                "cache_savings": round(m["cache_savings"], 6),
            }
        )
    model_breakdown.sort(key=lambda x: x["actual_cost"], reverse=True)

    tool_stats = [
        {
            "name": name,
            "calls": count,
            "errors": global_tool_errors.get(name, 0),
            "nonzero_exits": global_tool_nonzero.get(name, 0),
        }
        for name, count in global_tools.most_common(15)
    ]

    bucket_labels = [
        ("model_switch", "In-Session Model Switch"),
        ("ttl_expired", "Idle TTL Expired (>5m)"),
        ("warm_active", "Warm Active (≤5m)"),
        ("first_turn", "First-Turn Cold Base"),
    ]
    causes = []
    for key, label in bucket_labels:
        b = bucket_map[key]
        b_denom = b["input_tokens"] + b["cache_read_tokens"]
        causes.append(
            {
                "key": key,
                "label": label,
                "calls": b["calls"],
                "input_tokens": b["input_tokens"],
                "cache_read_tokens": b["cache_read_tokens"],
                "cache_hit_rate": round((b["cache_read_tokens"] / b_denom) if b_denom > 0 else 0.0, 4),
                "uncached_share": round((b["input_tokens"] / total_in) if total_in > 0 else 0.0, 4),
            }
        )
    causes.sort(key=lambda c: c["input_tokens"], reverse=True)
    warm_b = bucket_map["warm_active"]
    warm_denom = warm_b["input_tokens"] + warm_b["cache_read_tokens"]
    warm_hit_rate = (warm_b["cache_read_tokens"] / warm_denom) if warm_denom > 0 else 0.0

    compact_conversations = [
        {
            "conversation_id": c["conversation_id"],
            "title": c["title"],
            "primary_model": c["primary_model"],
            "updated_at": c["updated_at"],
            "step_count": c["step_count"],
            "input_tokens": c["input_tokens"],
            "cache_read_tokens": c["cache_read_tokens"],
            "output_tokens": c["output_tokens"],
            "cache_hit_rate": c["cache_hit_rate"],
            "actual_cost": c["actual_cost"],
            "cache_savings": c["cache_savings"],
            "cache_drop_count": c["cache_drop_count"],
            "tool_call_count": c["tool_call_count"],
            "error_count": c["error_count"],
        }
        for c in parsed_convs[:100]
    ]

    return {
        "days": days,
        "model_filter": model_filter or "all",
        "available_models": sorted(available_models),
        "kpis": {
            "cache_hit_rate": round(global_hit_rate, 4),
            "total_input_tokens": total_in,
            "total_cache_read_tokens": total_cr,
            "total_output_tokens": total_out,
            "actual_cost": round(total_cost, 6),
            "cache_savings": round(total_saved, 6),
            "tool_call_count": sum(global_tools.values()),
            "execution_success_rate": round(exec_success_rate, 4),
            "error_count": total_errors,
            "background_task_count": total_background_tasks,
            "nonzero_exit_count": total_nonzero_exits,
            "cache_drop_count": total_cache_drops,
            "conversation_count": len(parsed_convs),
        },
        "cache_diagnostics": {
            "warm_hit_rate": round(warm_hit_rate, 4),
            "causes": causes,
        },
        "daily_series": daily_series,
        "model_breakdown": model_breakdown,
        "tool_stats": tool_stats,
        "skill_subagent_stats": {
            "subagent_calls": total_subagents,
            "skills": [
                {"name": name, "activations": count}
                for name, count in global_skills.most_common(10)
            ],
        },
        "conversations": compact_conversations,
    }


def load_conversation_detail(
    brain_dir: str | Path,
    pricing: dict[str, dict[str, float]],
    conversation_id: str,
) -> dict[str, Any]:
    """Load full step-by-step telemetry for a single conversation."""
    bdir = Path(brain_dir)
    transcript_path = bdir / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"
    conv = parse_conversation(transcript_path, pricing)
    if not conv:
        return {"error": f"Conversation not found: {conversation_id}", "steps": []}
    return conv
