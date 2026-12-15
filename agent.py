"""Multi-turn tool-using campaign planning agent."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import db_tools
from config import TRACES_DIR, get_gemini_model
from llm_client import call_gemini
from media_inspector import get_cached_media_inspection, inspect_media_asset
from prompts import SYSTEM_INSTRUCTION, TOOL_DECLARATIONS


def _strip_json_fences(text: str) -> str:
    s = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", s, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return s


def _prefetch_evidence(case_row: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Deterministically retrieve baseline evidence via tools before Turn 1."""
    case_id = case_row["case_id"]
    campaign_id = case_row["campaign_id"]
    as_of = case_row["as_of"]
    q_text = case_row["question"]
    ov = float(case_row["outcome_value_usd"]) if case_row.get("outcome_value_usd") not in (None, "") else None
    ic = float(case_row["incentive_cost_usd"]) if case_row.get("incentive_cost_usd") not in (None, "") else None

    calls_log: list[dict[str, Any]] = []

    brief = db_tools.get_campaign_brief(campaign_id)
    calls_log.append({"tool": "get_campaign_brief", "args": {"campaign_id": campaign_id}, "result": brief})

    metrics_args = {
        "case_id": case_id,
        "as_of": as_of,
        "success_event": case_row["success_event"],
        "secondary_metric": case_row["secondary_metric"],
        "secondary_operator": case_row["secondary_operator"],
        "secondary_limit_pct": float(case_row["secondary_limit_pct"]),
        "objective": case_row["objective"],
        "outcome_value_usd": ov,
        "incentive_cost_usd": ic,
    }
    metrics = db_tools.query_delivery_and_metrics(**metrics_args)
    calls_log.append({"tool": "query_delivery_and_metrics", "args": metrics_args, "result": metrics})

    ab_args = {
        "case_id": case_id,
        "as_of": as_of,
        "success_event": case_row["success_event"],
        "secondary_metric": case_row["secondary_metric"],
        "secondary_operator": case_row["secondary_operator"],
        "secondary_limit_pct": float(case_row["secondary_limit_pct"]),
    }
    ab_tests = db_tools.get_ab_tests(**ab_args)
    calls_log.append({"tool": "get_ab_tests", "args": ab_args, "result": {"ab_tests": ab_tests}})

    # Ad catalog (keep only ads appearing in deliveries/limits/peer ads/question to keep tokens lean)
    relevant_ad_ids = {s["ad_variant_id"] for s in metrics["summary_by_ad_scope"]}
    relevant_ad_ids.update(lim["ad_id"] for lim in metrics["all_visible_ad_limits"])
    relevant_ad_ids.update(re.findall(r"ad_\d+", q_text))
    all_ads = db_tools.get_ads_catalog(campaign_id)
    ads_out = []
    for ad in all_ads:
        if ad["ad_id"] in relevant_ad_ids or ad["ad_source"] == "peer":
            item = dict(ad)
            if ad["media_path"]:
                cached = get_cached_media_inspection(ad["media_path"])
                if cached is not None:
                    item["media_inspection"] = cached.get("inspection", cached)
            ads_out.append(item)
    calls_log.append(
        {
            "tool": "inspect_ads_and_media",
            "args": {"campaign_id": campaign_id, "inspect_media": False},
            "result": {"campaign_id": campaign_id, "ads": ads_out},
        }
    )

    ref_deliveries: list[dict[str, Any]] = []
    for did in sorted(set(re.findall(r"delivery_\d+", q_text))):
        d_info = db_tools.get_delivery_by_id(did, as_of)
        if isinstance(d_info, dict) and d_info.get("ad") and d_info["ad"].get("media_path"):
            cached = get_cached_media_inspection(d_info["ad"]["media_path"])
            if cached is not None:
                d_info["ad"]["media_inspection"] = cached.get("inspection", cached)
        ref_deliveries.append(d_info)
        calls_log.append(
            {"tool": "get_delivery_by_id", "args": {"delivery_id": did, "as_of": as_of}, "result": d_info}
        )

    video_segments: list[dict[str, Any]] = []
    if re.search(r"\b(video|opening|timestamp|segment|playback|playbacks)\b", q_text, re.I):
        vs_dids = [d["delivery_id"] for d in metrics["deliveries"] if d.get("has_vs")]
        for did in vs_dids:
            segs = db_tools.get_video_segments(did, as_of)
            seg_obj = {"delivery_id": did, "segments": segs}
            video_segments.append(seg_obj)
            calls_log.append(
                {"tool": "get_video_segments", "args": {"delivery_id": did, "as_of": as_of}, "result": seg_obj}
            )

    bundle = {
        "campaign_brief": brief,
        "delivery_and_metrics": metrics,
        "ab_tests": ab_tests,
        "ads_catalog": ads_out,
    }
    if ref_deliveries:
        bundle["referenced_deliveries"] = ref_deliveries
    if video_segments:
        bundle["video_segment_metrics"] = video_segments

    return bundle, calls_log


def _format_request_prompt(case_row: dict[str, Any], bundle: dict[str, Any]) -> str:
    payload = {
        "case_id": case_row["case_id"],
        "campaign_id": case_row["campaign_id"],
        "as_of": case_row["as_of"],
        "decision_deadline": case_row["decision_deadline"],
        "budget_usd": float(case_row["budget_usd"]),
        "objective": case_row["objective"],
        "success_event": case_row["success_event"],
        "outcome_value_usd": (
            float(case_row["outcome_value_usd"])
            if case_row.get("outcome_value_usd") not in (None, "")
            else None
        ),
        "incentive_cost_usd": (
            float(case_row["incentive_cost_usd"])
            if case_row.get("incentive_cost_usd") not in (None, "")
            else None
        ),
        "secondary_metric": case_row["secondary_metric"],
        "secondary_operator": case_row["secondary_operator"],
        "secondary_limit_pct": float(case_row["secondary_limit_pct"]),
        "question": case_row["question"],
    }
    return (
        "Analyze this marketing budget request using the retrieved evidence below "
        "(call `inspect_ads_and_media(..., inspect_media=true)` only if an uncached media file's visual/video details could change the decision) "
        "and output ONLY the single valid campaign plan JSON object.\n\n"
        f"Request:\n{json.dumps(payload, separators=(',', ':'), ensure_ascii=False)}\n\n"
        f"Retrieved Evidence (at cutoff as_of={case_row['as_of']}):\n"
        f"{json.dumps(bundle, separators=(',', ':'), ensure_ascii=False)}"
    )


def _execute_tool(
    name: str,
    args: dict[str, Any],
    case_row: dict[str, Any],
) -> dict[str, Any]:
    case_id = case_row["case_id"]
    as_of = case_row["as_of"]

    if name == "get_campaign_brief":
        return db_tools.get_campaign_brief(args.get("campaign_id") or case_row["campaign_id"])

    if name == "query_delivery_and_metrics":
        ov = args.get("outcome_value_usd")
        ic = args.get("incentive_cost_usd")
        return db_tools.query_delivery_and_metrics(
            case_id=args.get("case_id") or case_id,
            as_of=args.get("as_of") or as_of,
            success_event=args.get("success_event") or case_row["success_event"],
            secondary_metric=args.get("secondary_metric") or case_row["secondary_metric"],
            secondary_operator=args.get("secondary_operator") or case_row["secondary_operator"],
            secondary_limit_pct=float(args.get("secondary_limit_pct", case_row["secondary_limit_pct"])),
            objective=args.get("objective") or case_row["objective"],
            outcome_value_usd=float(ov) if ov is not None else (
                float(case_row["outcome_value_usd"]) if case_row.get("outcome_value_usd") not in (None, "") else None
            ),
            incentive_cost_usd=float(ic) if ic is not None else (
                float(case_row["incentive_cost_usd"]) if case_row.get("incentive_cost_usd") not in (None, "") else None
            ),
        )

    if name == "get_ab_tests":
        return {
            "ab_tests": db_tools.get_ab_tests(
                case_id=args.get("case_id") or case_id,
                as_of=args.get("as_of") or as_of,
                success_event=args.get("success_event") or case_row["success_event"],
                secondary_metric=args.get("secondary_metric") or case_row["secondary_metric"],
                secondary_operator=args.get("secondary_operator") or case_row["secondary_operator"],
                secondary_limit_pct=float(args.get("secondary_limit_pct", case_row["secondary_limit_pct"])),
            )
        }

    if name == "get_video_segments":
        return {
            "delivery_id": args["delivery_id"],
            "segments": db_tools.get_video_segments(args["delivery_id"], args.get("as_of") or as_of),
        }

    if name == "get_delivery_by_id":
        return db_tools.get_delivery_by_id(args["delivery_id"], args.get("as_of") or as_of)

    if name == "inspect_ads_and_media":
        cid = args.get("campaign_id") or case_row["campaign_id"]
        ad_ids = args.get("ad_ids")
        inspect_media = bool(args.get("inspect_media", False))
        ads = db_tools.get_ads_catalog(cid, ad_ids=ad_ids)
        target_set = set(ad_ids) if ad_ids else None
        enriched = []
        for ad in ads:
            if target_set is not None and ad["ad_id"] not in target_set:
                continue
            item = dict(ad)
            if inspect_media and ad["media_path"]:
                item["media_inspection"] = inspect_media_asset(
                    ad["media_path"], case_id=case_id, ad_id=ad["ad_id"]
                )
            enriched.append(item)
        return {"campaign_id": cid, "ads": enriched}

    if name == "validate_and_check_plan":
        raw_plan = args.get("plan_json", "")
        if isinstance(raw_plan, dict):
            parsed = raw_plan
        else:
            try:
                parsed = json.loads(_strip_json_fences(str(raw_plan)))
            except json.JSONDecodeError as exc:
                return {"valid": False, "errors": [f"Invalid JSON in plan_json: {exc}"], "warnings": []}
        return db_tools.validate_plan(case_row, parsed)

    return {"error": f"Unknown tool: {name}"}


def _clean_number(val: float | int) -> float | int:
    f = float(val)
    if abs(f - round(f)) < 1e-6:
        return int(round(f))
    return round(f, 2)


def run_case(case_row: dict[str, Any], *, max_turns: int = 8, save_trace: bool = True) -> dict[str, Any]:
    """Run the tool-augmented agent on a single request row and return output row + trace."""
    t_start = time.monotonic()
    case_id = case_row["case_id"]
    model = get_gemini_model()

    bundle, prefetch_calls = _prefetch_evidence(case_row)
    trace_steps: list[dict[str, Any]] = [
        {"turn": 0, "type": "tool_calls", "calls": prefetch_calls}
    ]

    contents: list[dict[str, Any]] = [
        {"role": "user", "parts": [{"text": _format_request_prompt(case_row, bundle)}]}
    ]

    usage_events: list[dict[str, Any]] = []
    last_validation: dict[str, Any] | None = None
    last_validated_plan: dict[str, Any] | None = None
    final_plan: dict[str, Any] | None = None

    for turn in range(1, max_turns + 1):
        resp = call_gemini(
            model=model,
            contents=contents,
            system_instruction=SYSTEM_INSTRUCTION,
            tools=TOOL_DECLARATIONS,
            temperature=0.0,
            purpose="agent_turn",
            case_id=case_id,
        )
        if "_recorded_usage" in resp:
            usage_events.append(resp["_recorded_usage"])

        cands = resp.get("candidates") or []
        if not cands:
            raise RuntimeError(f"Empty candidates from Gemini for {case_id}: {resp}")

        model_content = cands[0].get("content") or {}
        parts = model_content.get("parts") or []
        contents.append({"role": "model", "parts": parts})

        fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
        text_parts = [p["text"] for p in parts if "text" in p]

        if fn_calls:
            fn_response_parts = []
            step_calls = []
            for fc in fn_calls:
                tname = fc["name"]
                targs = fc.get("args") or {}
                tres = _execute_tool(tname, targs, case_row)
                if tname == "validate_and_check_plan":
                    last_validation = tres
                    if tres.get("valid"):
                        raw_p = targs.get("plan_json", "")
                        try:
                            last_validated_plan = (
                                raw_p if isinstance(raw_p, dict) else json.loads(_strip_json_fences(str(raw_p)))
                            )
                        except json.JSONDecodeError:
                            pass
                step_calls.append({"tool": tname, "args": targs, "result": tres})
                fn_response_parts.append(
                    {
                        "functionResponse": {
                            "name": tname,
                            "response": {"result": tres},
                        }
                    }
                )
            trace_steps.append({"turn": turn, "type": "tool_calls", "calls": step_calls})
            if (
                len(fn_calls) == 1
                and fn_calls[0]["name"] == "validate_and_check_plan"
                and last_validation is not None
                and last_validation.get("valid")
                and not last_validation.get("warnings")
                and last_validated_plan is not None
            ):
                final_plan = last_validated_plan
                break
            contents.append({"role": "user", "parts": fn_response_parts})
            continue

        raw_text = "\n".join(text_parts).strip()
        trace_steps.append({"turn": turn, "type": "model_text", "text": raw_text})

        if raw_text.upper().startswith("CONFIRMED") and last_validated_plan is not None:
            final_plan = last_validated_plan
            break

        try:
            candidate_plan = json.loads(_strip_json_fences(raw_text))
        except json.JSONDecodeError as exc:
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                f"Your response could not be parsed as valid JSON ({exc}). "
                                "Return ONLY a single valid JSON object with the 7 required keys."
                            )
                        }
                    ],
                }
            )
            continue

        val = db_tools.validate_plan(case_row, candidate_plan)
        last_validation = val
        if val["valid"] and (not val["warnings"] or turn >= max_turns - 1):
            final_plan = candidate_plan
            break
        if val["valid"] and val["warnings"] and turn == 1:
            # Give the model one chance to inspect warnings (e.g., missed cheaper candidate in same scope)
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                f"Deterministic check passed with warnings: {json.dumps(val['warnings'])}. "
                                "If a better candidate in that scope should be funded instead (no creative/placement/minimum-outcome rule excludes it), update and return the corrected JSON; otherwise keep your choice and return the final JSON."
                            )
                        }
                    ],
                }
            )
            continue
        if val["valid"]:
            final_plan = candidate_plan
            break

        contents.append(
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            f"Deterministic validation failed with errors: {json.dumps(val['errors'])}. "
                            "Fix every error and return ONLY the corrected JSON object."
                        )
                    }
                ],
            }
        )

    if final_plan is None:
        raise RuntimeError(f"Agent failed to produce valid JSON plan for {case_id} within {max_turns} turns.")

    for a in final_plan.get("allocations_json", []):
        if "allocation_usd" in a and a["allocation_usd"] is not None:
            a["allocation_usd"] = _clean_number(a["allocation_usd"])

    csv_row = {
        "case_id": case_id,
        "allocations_json": json.dumps(final_plan["allocations_json"], separators=(",", ":"), ensure_ascii=False),
        "unallocated_budget_usd": str(_clean_number(final_plan["unallocated_budget_usd"])),
        "decision_metrics_json": json.dumps(final_plan["decision_metrics_json"], separators=(",", ":"), ensure_ascii=False),
        "creative_recommendations_json": json.dumps(final_plan["creative_recommendations_json"], separators=(",", ":"), ensure_ascii=False),
        "comparisons_json": json.dumps(final_plan["comparisons_json"], separators=(",", ":"), ensure_ascii=False),
        "evidence_refs_json": json.dumps(final_plan["evidence_refs_json"], separators=(",", ":"), ensure_ascii=False),
        "rationale": " ".join(str(final_plan["rationale"]).split()),
    }

    duration_ms = int((time.monotonic() - t_start) * 1000)
    trace_obj = {
        "case_id": case_id,
        "campaign_id": case_row["campaign_id"],
        "as_of": case_row["as_of"],
        "model": model,
        "duration_ms": duration_ms,
        "request": case_row,
        "steps": trace_steps,
        "validation": last_validation,
        "final_plan": final_plan,
        "usage_events": usage_events,
        "total_prompt_tokens": sum(u["prompt_tokens"] for u in usage_events),
        "total_output_tokens": sum(u["billable_output_tokens"] for u in usage_events),
        "total_cost_usd": round(sum(u["estimated_cost_usd"] for u in usage_events), 8),
    }

    if save_trace:
        TRACES_DIR.mkdir(parents=True, exist_ok=True)
        (TRACES_DIR / f"{case_id}.json").write_text(
            json.dumps(trace_obj, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    return {"csv_row": csv_row, "trace": trace_obj}
