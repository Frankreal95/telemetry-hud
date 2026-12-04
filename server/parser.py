"""Antigravity session projections. Titles and tool drilldowns live only in memory."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

from .pricing import calculate_cost

TRANSCRIPT = ".system_generated/logs/transcript.jsonl"
TOKENS = ("input_tokens", "cache_read_tokens", "output_tokens")
BUCKETS = {"model_switch": "In-Session Model Switch", "ttl_expired": "Idle TTL Expired (>5m)",
           "warm_active": "Warm Active (≤5m)", "first_turn": "First-Turn Cold Base"}
COMPACT = ("conversation_id", "title", "primary_model", "updated_at", "step_count", *TOKENS,
           "cache_hit_rate", "actual_cost", "cache_savings", "cache_drop_count", "tool_call_count", "error_count")


def timestamp(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (AttributeError, ValueError):
        return None


def attribution(first, switched, gap, previous, rate, uncached):
    bucket = ("first_turn" if first else "model_switch" if switched else
              "ttl_expired" if gap > 300 else "warm_active")
    drop = not first and rate is not None and (
        (previous is not None and previous - rate > .25) or (uncached > 15000 and rate < .5))
    reason = bucket if bucket != "warm_active" else "context_spike" if uncached >= 15000 else "other"
    return bucket, reason if drop else ""


def parse_conversation(transcript_path, pricing, *, lines=None, parse_errors=None, usage_rows=None):
    if lines is None:
        try:
            with transcript_path.open("rb") as stream:
                return parse_conversation(transcript_path, pricing, lines=stream, parse_errors=parse_errors, usage_rows=usage_rows)
        except FileNotFoundError:
            return None
    conv_id = transcript_path.parents[2].name
    steps, planned = [], []
    counts, tools, errors, exits, skills = (Counter() for _ in range(5))
    title = ""
    prev_time = planner_time = prev_rate = None
    prev_model = ""
    generic = 0
    for line_number, raw in enumerate(lines):
        try:
            obj = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            if parse_errors is not None and raw.endswith(b"\n") and b"PLANNER_RESPONSE" in raw:
                parse_errors["invalid"] += 1
            continue
        if not isinstance(obj, dict):
            continue
        kind, status = obj.get("type"), obj.get("status") or "DONE"
        ts = timestamp(obj.get("created_at"))
        duration = min(300, max(0, (ts - prev_time).total_seconds())) if ts and prev_time else 0
        prev_time = ts or prev_time
        if kind == "USER_INPUT":
            if not title and isinstance(obj.get("content"), str):
                title = " ".join(obj["content"].split())
                if len(title) > 80:
                    title = title[:77] + "..."
            planned, generic = [], 0
        elif kind == "GENERIC":
            tool = planned[generic] if generic < len(planned) else planned[0] if len(planned) == 1 else None
            generic += 1
            if status == "RUNNING":
                counts["background_task_count"] += 1
                continue
            counts["total_generic"] += 1
            if status == "DONE":
                counts["done_generic"] += 1
                if re.search(r"Command exited with code -?[1-9]\d*\b", str(obj.get("content", ""))):
                    counts["nonzero_exit_count"] += 1
                    exits[tool] += 1
            else:
                counts["error_count"] += 1
                errors[tool] += 1
                if steps:
                    steps[-1]["tool_errors"] += 1
        elif kind == "PLANNER_RESPONSE":
            model = obj.get("model") or "unknown"
            try:
                uncached, read, output = (max(0, int(obj.get(k) or 0)) for k in TOKENS)
                index = int(obj["step_index"]) if obj.get("step_index") is not None else len(steps) + 1
                if not isinstance(model, str):
                    raise ValueError("Invalid planner model")
            except (TypeError, ValueError, OverflowError):
                if parse_errors is not None:
                    parse_errors["invalid"] += 1
                continue
            if ts and usage_rows is not None:
                identity = index if obj.get("step_index") is not None else f"line:{line_number}"
                usage_rows.append((f"ag:{conv_id}:{identity}", int(ts.timestamp() * 1000), model, uncached, read, output))
            total = uncached + read
            rate = read / total if total else None
            gap = max(0, (ts - planner_time).total_seconds()) if ts and planner_time else 0
            bucket, reason = attribution(not steps, model != prev_model, gap, prev_rate, rate, uncached)
            planned, generic, activated = [], 0, []
            for call in obj.get("tool_calls") or ():
                if not isinstance(call, dict) or not isinstance(name := call.get("name"), str) or not name:
                    continue
                planned.append(name)
                args = call.get("args")
                if name == "read_file" and isinstance(args, dict):
                    path = Path(str(args.get("Path") or ""))
                    if path.name == "SKILL.md":
                        activated.append(path.parent.name or path.name)
            tools.update(planned)
            skills.update(activated)
            failed = int(status not in ("DONE", "RUNNING"))
            counts["error_count"] += failed
            if failed and len(planned) == 1:
                errors[planned[0]] += 1
            cost, saved = calculate_cost(model, uncached, read, output, pricing)
            turn = len(steps) + 1
            steps.append(dict(step_index=index, planner_turn=turn, model=model,
                              prev_model=prev_model, input_tokens=uncached, cache_read_tokens=read,
                              output_tokens=output, total_input=total, cache_hit_rate=round(rate or 0, 4),
                              input_cache_read_rate=rate, cache_drop=bool(reason), cache_drop_reason=reason,
                              turn_bucket=bucket, idle_gap_sec=round(gap, 1), actual_cost=round(cost, 6),
                              cache_savings=round(saved, 6), tools=planned, skills=activated, tool_errors=failed,
                              status=status, created_at=obj.get("created_at") or "", duration_sec=round(duration, 2)))
            prev_model, planner_time, prev_rate = model, ts or planner_time, rate
    if not steps and not title:
        return None
    totals = {k: sum(s[k] for s in steps) for k in TOKENS}
    for field in ("actual_cost", "cache_savings"):
        totals[field] = round(sum(s[field] for s in steps), 6)
    denom = totals["input_tokens"] + totals["cache_read_tokens"]
    counts.update({k: 0 for k in ("done_generic", "total_generic", "error_count",
                                  "background_task_count", "nonzero_exit_count")})
    models = Counter(s["model"] for s in steps)
    return dict(conversation_id=conv_id, title=title or f"Session {conv_id[:8]}", **totals, **counts,
                primary_model=max(models, key=models.get) if models else "unknown", step_count=len(steps),
                created_at=steps[0]["created_at"] if steps else "",
                updated_at=next((s["created_at"] for s in reversed(steps) if s["created_at"]), ""),
                cache_hit_rate=round(totals["cache_read_tokens"] / denom, 4) if denom else 0,
                input_cache_read_rate=totals["cache_read_tokens"] / denom if denom else None,
                cache_drop_count=sum(s["cache_drop"] for s in steps), tool_call_count=tools.total(),
                subagent_count=tools["invoke_subagent"], tool_counts=dict(tools), skill_counts=dict(skills),
                tool_error_counts={k: v for k, v in errors.items() if k},
                tool_nonzero_counts={k: v for k, v in exits.items() if k}, steps=steps)


def project_overview(conversations, days=14, model_filter=None):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days > 0 else None
    models, selected = set(), []
    daily, by_model, buckets = (defaultdict(Counter) for _ in range(3))
    totals, ops, tools, errors, exits, skills = (Counter() for _ in range(6))
    for conv in conversations:
        steps = conv["steps"]
        models.update(s["model"] for s in steps)
        updated = timestamp(conv["updated_at"])
        if cutoff and updated and updated < cutoff:
            continue
        if model_filter and model_filter != "all":
            steps = [s for s in steps if s["model"] == model_filter]
            if not steps:
                continue
        selected.append({k: conv[k] for k in COMPACT})
        ops.update({k: conv[k] for k in ("done_generic", "total_generic", "error_count",
                    "background_task_count", "nonzero_exit_count", "subagent_count")})
        for target, field in ((tools, "tool_counts"), (errors, "tool_error_counts"),
                              (exits, "tool_nonzero_counts"), (skills, "skill_counts")):
            target.update(conv[field])
        for step in steps:
            values = {k: step[k] for k in (*TOKENS, "actual_cost", "cache_savings")}
            values["calls"] = 1
            for target in (totals, daily[step["created_at"][:10]], by_model[step["model"]], buckets[step["turn_bucket"]]):
                target.update(values)
            totals["drops"] += step["cache_drop"]

    def metrics(row, fields):
        values = {key: round(row[key], 6) for key in fields}
        denominator = row["input_tokens"] + row["cache_read_tokens"]
        return dict(**values, cache_hit_rate=round(row["cache_read_tokens"] / denominator, 4) if denominator else 0)

    fields = (*TOKENS, "calls")
    causes = []
    for key, label in BUCKETS.items():
        row = buckets[key]
        causes.append(dict(key=key, label=label, **metrics(row, fields[:2] + ("calls",)),
                           uncached_share=round(row["input_tokens"] / (totals["input_tokens"] or 1), 4)))
    daily_series = [dict(date=k, cost=round(row["actual_cost"], 6), **metrics(row, fields))
                    for k, row in sorted(daily.items()) if k]
    breakdown = [dict(model=k, **metrics(row, (*fields, "actual_cost", "cache_savings")))
                 for k, row in by_model.items()]
    selected.sort(key=lambda c: c["updated_at"], reverse=True)
    kpis = metrics(totals, ("actual_cost", "cache_savings"))
    kpis.update({"total_" + key: totals[key] for key in TOKENS})
    kpis.update({key: ops[key] for key in ("error_count", "background_task_count", "nonzero_exit_count")})
    success = ops["done_generic"] / ops["total_generic"] if ops["total_generic"] else 1
    kpis.update(tool_call_count=tools.total(), execution_success_rate=round(success, 4),
                cache_drop_count=totals["drops"], conversation_count=len(selected))
    return {
        "days": days, "model_filter": model_filter or "all", "available_models": sorted(models),
        "kpis": kpis, "conversations": selected[:100], "daily_series": daily_series,
        "model_breakdown": sorted(breakdown, key=lambda r: -r["actual_cost"]),
        "cache_diagnostics": {
            "warm_hit_rate": metrics(buckets["warm_active"], ())["cache_hit_rate"],
            "causes": sorted(causes, key=lambda c: -c["input_tokens"]),
        },
        "tool_stats": [dict(name=k, calls=n, errors=errors[k], nonzero_exits=exits[k])
                       for k, n in tools.most_common(15)],
        "skill_subagent_stats": {
            "subagent_calls": ops["subagent_count"],
            "skills": [dict(name=k, activations=n) for k, n in skills.most_common(10)],
        },
    }


def load_overview(brain_dir, pricing, days=14, model_filter=None):
    sessions = (parse_conversation(path, pricing) for path in sorted(Path(brain_dir).glob(f"*/{TRANSCRIPT}")))
    return project_overview(filter(None, sessions), days, model_filter)


def load_conversation_detail(brain_dir, pricing, conversation_id):
    if conversation_id and Path(conversation_id).name == conversation_id and conversation_id != "..":
        detail = parse_conversation(Path(brain_dir) / conversation_id / TRANSCRIPT, pricing)
        if detail:
            return detail
    return {"error": f"Conversation not found: {conversation_id}", "steps": []}
