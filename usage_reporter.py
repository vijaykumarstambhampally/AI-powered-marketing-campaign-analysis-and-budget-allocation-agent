"""Generate evaluation/usage_report.md from usage_events.jsonl."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from config import MODEL_PRICING_PER_1M, USAGE_LOG_PATH, USAGE_REPORT_PATH


def load_usage_events(log_path: Path = USAGE_LOG_PATH) -> list[dict[str, Any]]:
    if not log_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def generate_usage_report(
    *,
    num_requests: int,
    log_path: Path = USAGE_LOG_PATH,
    report_path: Path = USAGE_REPORT_PATH,
) -> dict[str, Any]:
    """Compute per-model and overall token/cost totals and write usage_report.md."""
    events = load_usage_events(log_path)

    by_model: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "calls": 0,
            "prompt_tokens": 0,
            "output_tokens": 0,
            "thoughts_tokens": 0,
            "billable_output_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
        }
    )
    by_purpose: dict[str, int] = defaultdict(int)

    for ev in events:
        key = (ev.get("provider", "google"), ev.get("model", "unknown"))
        agg = by_model[key]
        agg["calls"] += 1
        agg["prompt_tokens"] += int(ev.get("prompt_tokens", 0))
        agg["output_tokens"] += int(ev.get("output_tokens", 0))
        agg["thoughts_tokens"] += int(ev.get("thoughts_tokens", 0))
        agg["billable_output_tokens"] += int(ev.get("billable_output_tokens", ev.get("output_tokens", 0)))
        agg["cached_tokens"] += int(ev.get("cached_tokens", 0))
        agg["total_tokens"] += int(ev.get("total_tokens", 0))
        agg["estimated_cost_usd"] += float(ev.get("estimated_cost_usd", 0.0))

        p = str(ev.get("purpose", "agent_turn"))
        p_group = "media_inspect" if p.startswith("media_inspect") else p
        by_purpose[p_group] += 1

    tot_calls = sum(v["calls"] for v in by_model.values())
    tot_prompt = sum(v["prompt_tokens"] for v in by_model.values())
    tot_out = sum(v["billable_output_tokens"] for v in by_model.values())
    tot_thoughts = sum(v["thoughts_tokens"] for v in by_model.values())
    tot_cand = sum(v["output_tokens"] for v in by_model.values())
    tot_cached = sum(v["cached_tokens"] for v in by_model.values())
    tot_tokens = sum(v["total_tokens"] for v in by_model.values())
    tot_cost = sum(v["estimated_cost_usd"] for v in by_model.values())

    denom = max(1, num_requests)
    avg_tokens = tot_tokens / denom
    avg_cost = tot_cost / denom

    lines = [
        "# Token Usage and Cost Report",
        "",
        f"- **Scored Requests in Run:** {num_requests}",
        f"- **Total Model Calls:** {tot_calls}",
        f"- **Total Input Tokens:** {tot_prompt:,}",
        f"- **Total Output Tokens (Candidates + Thinking):** {tot_out:,} (candidates: {tot_cand:,}, thinking: {tot_thoughts:,})",
        f"- **Total Cached Input Tokens:** {tot_cached:,}",
        f"- **Total Tokens:** {tot_tokens:,}",
        f"- **Average Tokens per Request:** {avg_tokens:,.2f}",
        f"- **Estimated Total Cost (USD):** \\${tot_cost:.6f}",
        f"- **Estimated Cost per Request (USD):** \\${avg_cost:.6f}",
        "",
        "## Breakdown by Provider and Model",
        "",
        "| Provider | Model | Calls | Input Tokens | Output Tokens (incl. Thinking) | Cached Tokens | Total Tokens | Avg Tokens / Request | Estimated Cost (USD) | Avg Cost / Request (USD) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for (provider, model), agg in sorted(by_model.items()):
        lines.append(
            f"| {provider} | `{model}` | {agg['calls']:,} | {agg['prompt_tokens']:,} | "
            f"{agg['billable_output_tokens']:,} | {agg['cached_tokens']:,} | {agg['total_tokens']:,} | "
            f"{agg['total_tokens'] / denom:,.2f} | \\${agg['estimated_cost_usd']:.6f} | \\${agg['estimated_cost_usd'] / denom:.6f} |"
        )

    lines.extend(
        [
            "",
            "## Call Purpose Breakdown",
            "",
            "| Purpose | Model Calls |",
            "| --- | ---: |",
        ]
    )
    for p_group, cnt in sorted(by_purpose.items()):
        lines.append(f"| `{p_group}` | {cnt:,} |")

    lines.extend(
        [
            "",
            "## Pricing Assumptions (USD per 1M Tokens)",
            "",
            "| Model | Input | Output (incl. Thinking) | Cached Input |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    for model_name, rates in sorted(MODEL_PRICING_PER_1M.items()):
        lines.append(
            f"| `{model_name}` | \\${rates['input']:.3f} | \\${rates['output']:.3f} | \\${rates['cached_input']:.3f} |"
        )

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return {
        "num_requests": num_requests,
        "total_calls": tot_calls,
        "prompt_tokens": tot_prompt,
        "output_tokens": tot_out,
        "total_tokens": tot_tokens,
        "avg_tokens_per_request": avg_tokens,
        "estimated_cost_usd": tot_cost,
        "avg_cost_per_request_usd": avg_cost,
    }
