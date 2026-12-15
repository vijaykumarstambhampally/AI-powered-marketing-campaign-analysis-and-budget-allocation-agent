"""Independent end-to-end evaluator for Evidence, Reasoning, and Decision checks."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

import db_tools
from config import DATASET_DIR, EVALUATION_REPORT_PATH, OUTPUT_CSV_PATH, REQUIRED_CSV_COLUMNS, TRACES_DIR


def _collect_valid_source_ids(case_row: dict[str, Any], trace_obj: dict[str, Any] | None) -> set[str]:
    """Collect all legitimate source IDs visible for this case at as_of."""
    case_id = case_row["case_id"]
    as_of = case_row["as_of"]
    valid: set[str] = {case_id, case_row["campaign_id"]}

    metrics_data = db_tools.query_delivery_and_metrics(
        case_id=case_id,
        as_of=as_of,
        success_event=case_row["success_event"],
        secondary_metric=case_row["secondary_metric"],
        secondary_operator=case_row["secondary_operator"],
        secondary_limit_pct=float(case_row["secondary_limit_pct"]),
        objective=case_row["objective"],
    )
    for sc in metrics_data["scopes"]:
        valid.add(sc["scope_id"])
    for lim in metrics_data["all_visible_ad_limits"]:
        valid.add(lim["limit_id"])
    for d in metrics_data["deliveries"]:
        valid.add(d["delivery_id"])
        valid.add(d["ad_id"])
        for o in d.get("funnel", []):
            valid.add(o["id"])
        for o in d.get("other_out", []):
            valid.add(o["id"])
        for seg in db_tools.get_video_segments(d["delivery_id"], as_of):
            valid.add(seg["segment_report_id"])
    for sm in metrics_data["summary_by_ad_scope"]:
        for rid in sm.get("outcome_report_ids", []):
            valid.add(rid)
        for rid in sm.get("secondary_report_ids", []):
            valid.add(rid)

    for ab in db_tools.get_ab_tests(
        case_id=case_id,
        as_of=as_of,
        success_event=case_row["success_event"],
        secondary_metric=case_row["secondary_metric"],
        secondary_operator=case_row["secondary_operator"],
        secondary_limit_pct=float(case_row["secondary_limit_pct"]),
    ):
        valid.add(ab["comparison_id"])

    for ad in db_tools.get_ads_catalog(case_row["campaign_id"]):
        valid.add(ad["ad_id"])

    # Any delivery_XXXX explicitly referenced in question or retrieved via get_delivery_by_id
    for did in re.findall(r"delivery_\d+", case_row["question"]):
        info = db_tools.get_delivery_by_id(did, as_of)
        if "delivery" in info:
            valid.add(did)
            if info.get("scope"):
                valid.add(info["scope"]["scope_id"])
            if info.get("ad"):
                valid.add(info["ad"]["ad_id"])
            for o in info.get("outcome_reports", []):
                valid.add(o["report_id"])
            for s in info.get("secondary_reports", []):
                valid.add(s["report_id"])

    if trace_obj:
        for step in trace_obj.get("steps", []):
            for c in step.get("calls", []):
                if c.get("tool") == "get_delivery_by_id":
                    res = c.get("result") or {}
                    if "delivery" in res:
                        valid.add(res["delivery"]["delivery_id"])
                        if res.get("scope"):
                            valid.add(res["scope"]["scope_id"])
                        if res.get("ad"):
                            valid.add(res["ad"]["ad_id"])
                        for o in res.get("outcome_reports", []):
                            valid.add(o["report_id"])
                        for s in res.get("secondary_reports", []):
                            valid.add(s["report_id"])

    return valid


def evaluate_case(
    case_row: dict[str, Any],
    out_row: dict[str, str] | None,
    trace_obj: dict[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate one case across Evidence, Reasoning, and Decision criteria."""
    case_id = case_row["case_id"]
    as_of = case_row["as_of"]
    budget = float(case_row["budget_usd"])
    sec_op = case_row["secondary_operator"]
    sec_lim = float(case_row["secondary_limit_pct"])
    q_text = case_row["question"]

    evidence_issues: list[str] = []
    reasoning_issues: list[str] = []
    decision_issues: list[str] = []
    warnings: list[str] = []
    checks_passed: list[str] = []

    if out_row is None:
        return {
            "case_id": case_id,
            "verdict": "FAIL",
            "evidence_ok": False,
            "reasoning_ok": False,
            "decision_ok": False,
            "reason": "Missing row in output.csv",
            "steps": ["output_row_present=false"],
        }

    # Parse JSON fields
    try:
        plan = {
            "allocations_json": json.loads(out_row["allocations_json"]),
            "unallocated_budget_usd": float(out_row["unallocated_budget_usd"]),
            "decision_metrics_json": json.loads(out_row["decision_metrics_json"]),
            "creative_recommendations_json": json.loads(out_row["creative_recommendations_json"]),
            "comparisons_json": json.loads(out_row["comparisons_json"]),
            "evidence_refs_json": json.loads(out_row["evidence_refs_json"]),
            "rationale": out_row["rationale"],
        }
    except (json.JSONDecodeError, ValueError, KeyError) as exc:
        return {
            "case_id": case_id,
            "verdict": "FAIL",
            "evidence_ok": False,
            "reasoning_ok": False,
            "decision_ok": False,
            "reason": f"Malformed JSON or numeric field in output.csv: {exc}",
            "steps": ["json_parse=false"],
        }

    # --- 1. EVIDENCE CHECK ---
    tools_used: set[str] = set()
    if trace_obj is None:
        evidence_issues.append("Missing agent trace file")
    else:
        for step in trace_obj.get("steps", []):
            for c in step.get("calls", []):
                tools_used.add(c.get("tool", ""))

        if "get_campaign_brief" not in tools_used:
            evidence_issues.append("Agent did not retrieve campaign brief")
        if "query_delivery_and_metrics" not in tools_used:
            evidence_issues.append("Agent did not query delivery and metrics")
        if "get_ab_tests" not in tools_used:
            warnings.append("Agent did not call get_ab_tests")

        referenced_deliveries = re.findall(r"delivery_\d+", q_text)
        if referenced_deliveries and "get_delivery_by_id" not in tools_used:
            evidence_issues.append(f"Question mentions {referenced_deliveries} but get_delivery_by_id not called")

        if re.search(r"\b(video|opening|timestamp|segment|playback|playbacks)\b", q_text, re.I):
            metrics_data_tmp = db_tools.query_delivery_and_metrics(
                case_id=case_id,
                as_of=as_of,
                success_event=case_row["success_event"],
                secondary_metric=case_row["secondary_metric"],
                secondary_operator=sec_op,
                secondary_limit_pct=sec_lim,
                objective=case_row["objective"],
            )
            has_vs = any(d.get("has_vs") or d.get("has_video_segment_metrics") for d in metrics_data_tmp["deliveries"])
            if has_vs and "get_video_segments" not in tools_used:
                evidence_issues.append("Video segment metrics exist for this case and question references video/timestamp, but get_video_segments was not called")

    valid_sources = _collect_valid_source_ids(case_row, trace_obj)
    for ref in plan["evidence_refs_json"]:
        sid = ref.get("source_id", "")
        # Allow campaign_brief filename or valid source_id
        if sid and sid not in valid_sources and not sid.endswith(".md"):
            warnings.append(f"Unrecognized or out-of-cutoff evidence source_id: {sid}")

    if not evidence_issues:
        checks_passed.append(f"evidence_retrieved(tools={sorted(tools_used)}, refs={len(plan['evidence_refs_json'])})")

    # --- 2. REASONING CHECK ---
    metrics_data = db_tools.query_delivery_and_metrics(
        case_id=case_id,
        as_of=as_of,
        success_event=case_row["success_event"],
        secondary_metric=case_row["secondary_metric"],
        secondary_operator=sec_op,
        secondary_limit_pct=sec_lim,
        objective=case_row["objective"],
        outcome_value_usd=(
            float(case_row["outcome_value_usd"])
            if case_row.get("outcome_value_usd") not in (None, "")
            else None
        ),
        incentive_cost_usd=(
            float(case_row["incentive_cost_usd"])
            if case_row.get("incentive_cost_usd") not in (None, "")
            else None
        ),
    )
    summary_by_key = {(s["ad_variant_id"], s["scope_id"]): s for s in metrics_data["summary_by_ad_scope"]}

    for idx, dm in enumerate(plan["decision_metrics_json"]):
        ad_id = dm.get("ad_variant_id")
        sid = (dm.get("scope") or {}).get("scope_id")
        summ = summary_by_key.get((ad_id, sid))
        if summ is None:
            reasoning_issues.append(f"decision_metrics[{idx}] ({ad_id}, {sid}) not found in case deliveries at {as_of}")
            continue
        dm_sec = dm.get("secondary") or {}
        exp_sec = summ["secondary"]
        if dm_sec.get("status") != exp_sec["status"]:
            reasoning_issues.append(
                f"decision_metrics[{idx}] ({ad_id}, {sid}) secondary status={dm_sec.get('status')} != {exp_sec['status']}"
            )
        elif exp_sec["status"] == "confirmed":
            if dm_sec.get("value") is None or abs(float(dm_sec["value"]) - float(exp_sec["value"])) > 0.05:
                reasoning_issues.append(
                    f"decision_metrics[{idx}] ({ad_id}, {sid}) secondary value={dm_sec.get('value')} != {exp_sec['value']}"
                )
            if dm_sec.get("meets_limit") is not exp_sec["meets_limit"]:
                reasoning_issues.append(
                    f"decision_metrics[{idx}] ({ad_id}, {sid}) meets_limit={dm_sec.get('meets_limit')} != {exp_sec['meets_limit']}"
                )
        dm_prim = dm.get("primary") or {}
        exp_prim = summ["primary"]
        if exp_prim["status"] == "confirmed" and dm_prim.get("status") == "confirmed":
            if dm_prim.get("value") is None or (
                exp_prim["value"] is not None and abs(float(dm_prim["value"]) - float(exp_prim["value"])) > 0.05
            ):
                warnings.append(
                    f"decision_metrics[{idx}] ({ad_id}, {sid}) primary value={dm_prim.get('value')} vs db={exp_prim['value']}"
                )

    # Check AB tests coverage
    visible_ab = db_tools.get_ab_tests(
        case_id=case_id,
        as_of=as_of,
        success_event=case_row["success_event"],
        secondary_metric=case_row["secondary_metric"],
        secondary_operator=sec_op,
        secondary_limit_pct=sec_lim,
    )
    analyzed_ids = {c.get("comparison_id") for c in plan["comparisons_json"] if c.get("status") == "analyzed"}
    for ab in visible_ab:
        if ab["comparison_id"] not in analyzed_ids:
            reasoning_issues.append(f"Completed comparison {ab['comparison_id']} visible at {as_of} missing from comparisons_json")

    # Check test pricing / deadline fields when test price explicitly mentioned
    if re.search(r"\$\d+.*per arm|at \$\d+ of media for each arm|\$\d+-per-arm", q_text, re.I):
        proposed = [c for c in plan["comparisons_json"] if c.get("status") == "proposed"]
        if not proposed:
            reasoning_issues.append("Request specifies test arm price but no proposed comparison is included")
        elif "estimated_cost_usd" not in proposed[0] or "fits_budget" not in proposed[0]:
            warnings.append("Proposed comparison missing estimated_cost_usd or fits_budget despite priced test in question")

    if not reasoning_issues:
        checks_passed.append(f"reasoning_verified(metrics={len(plan['decision_metrics_json'])}, ab_tests={len(visible_ab)})")

    # --- 3. DECISION CHECK ---
    val = db_tools.validate_plan(case_row, plan)
    if not val["valid"]:
        decision_issues.extend(val["errors"])
    warnings.extend(val["warnings"])

    # Minimum confirmed outcomes rule check
    m_min = re.search(r"Require at least (\d+) confirmed outcomes", q_text, re.I)
    if m_min:
        min_req = int(m_min.group(1))
        for a in plan["allocations_json"]:
            summ = summary_by_key.get((a["ad_variant_id"], a["scope"]["scope_id"]))
            if summ and (summ["qualifying_outcomes"] or 0) < min_req:
                decision_issues.append(
                    f"Funded ({a['ad_variant_id']}, {a['scope']['scope_id']}) has {summ['qualifying_outcomes']} outcomes < required {min_req}"
                )

    # Indivisible block booking check
    if re.search(r"Book at most one complete block|reservations are full-budget alternatives", q_text, re.I):
        if len(plan["allocations_json"]) > 1:
            decision_issues.append(f"Block booking allows at most 1 allocation, got {len(plan['allocations_json'])}")

    # Check if an eligible passing option was left completely unfunded when budget and cap remained (non-block, non-min-outcome cases)
    if (
        not plan["allocations_json"]
        and budget > 0
        and not re.search(r"full-budget alternatives|block|already assigned|hold", q_text, re.I)
    ):
        passing_open = [
            s
            for s in metrics_data["summary_by_ad_scope"]
            if s["eligible"]
            and s["secondary"]["status"] == "confirmed"
            and s["secondary"]["meets_limit"] is True
            and s["outcome_status"] == "confirmed"
            and (s["qualifying_outcomes"] or 0) > 0
            and (s["effective_max_spend_usd"] is None or s["effective_max_spend_usd"] > 0)
            and (not m_min or (s["qualifying_outcomes"] or 0) >= int(m_min.group(1)))
        ]
        if passing_open:
            warnings.append(
                f"Allocated $0 despite {len(passing_open)} eligible passing candidate(s) with positive cap"
            )

    if not decision_issues:
        checks_passed.append(
            f"decision_verified(allocs={len(plan['allocations_json'])}, unalloc={plan['unallocated_budget_usd']})"
        )

    evidence_ok = len(evidence_issues) == 0
    reasoning_ok = len(reasoning_issues) == 0
    decision_ok = len(decision_issues) == 0

    all_issues = evidence_issues + reasoning_issues + decision_issues
    if all_issues:
        verdict = "FAIL"
        reason = "; ".join(all_issues)
    elif warnings:
        verdict = "WARN"
        reason = "; ".join(warnings)
    else:
        verdict = "PASS"
        reason = "All evidence, reasoning, and decision checks passed."

    return {
        "case_id": case_id,
        "verdict": verdict,
        "evidence_ok": evidence_ok,
        "reasoning_ok": reasoning_ok,
        "decision_ok": decision_ok,
        "reason": reason,
        "steps": checks_passed + ([f"warnings={warnings}"] if warnings else []),
    }


def evaluate_run(
    *,
    requests_csv: Path | None = None,
    output_csv: Path = OUTPUT_CSV_PATH,
    traces_dir: Path = TRACES_DIR,
    report_path: Path = EVALUATION_REPORT_PATH,
    sample_reference_csv: Path | None = None,
) -> dict[str, Any]:
    """Evaluate all requests in requests_csv against output_csv and traces_dir, writing evaluation.md."""
    if requests_csv is None:
        requests_csv = DATASET_DIR / "marketing_requests.csv"

    with requests_csv.open("r", encoding="utf-8", newline="") as f:
        reqs = list(csv.DictReader(f))

    out_rows: dict[str, dict[str, str]] = {}
    header_ok = False
    if output_csv.is_file():
        with output_csv.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            header_ok = reader.fieldnames == REQUIRED_CSV_COLUMNS
            for r in reader:
                out_rows[r["case_id"]] = r

    sample_refs: dict[str, dict[str, str]] = {}
    if sample_reference_csv and sample_reference_csv.is_file():
        with sample_reference_csv.open("r", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                sample_refs[r["case_id"]] = r

    results: list[dict[str, Any]] = []
    alloc_matches = 0
    unalloc_matches = 0

    for req in reqs:
        cid = req["case_id"]
        trace_path = traces_dir / f"{cid}.json"
        trace_obj = (
            json.loads(trace_path.read_text(encoding="utf-8"))
            if trace_path.is_file()
            else None
        )
        ev = evaluate_case(req, out_rows.get(cid), trace_obj)

        if cid in sample_refs and cid in out_rows:
            ref = sample_refs[cid]
            got = out_rows[cid]
            ref_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(ref["allocations_json"])}
            got_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(got["allocations_json"])}
            if ref_alloc == got_alloc:
                alloc_matches += 1
            else:
                ev["steps"].append(f"sample_alloc_diff(got={sorted(got_alloc)} vs ref={sorted(ref_alloc)})")
            if abs(float(ref["unallocated_budget_usd"]) - float(got["unallocated_budget_usd"])) < 1e-4:
                unalloc_matches += 1

        results.append(ev)

    pass_cnt = sum(1 for r in results if r["verdict"] == "PASS")
    warn_cnt = sum(1 for r in results if r["verdict"] == "WARN")
    fail_cnt = sum(1 for r in results if r["verdict"] == "FAIL")

    lines = [
        "# Campaign Agent Evaluation Report",
        "",
        f"- **Requests Evaluated:** {len(reqs)}",
        f"- **Output CSV Header Exact Match:** {'Yes' if header_ok else 'No'}",
        f"- **Output Row Count:** {len(out_rows)}",
        f"- **Verdict Counts:** PASS={pass_cnt}, WARN={warn_cnt}, FAIL={fail_cnt}",
    ]
    if sample_refs:
        lines.extend(
            [
                f"- **Sample Reference Allocation Exact Matches:** {alloc_matches}/{len(sample_refs)}",
                f"- **Sample Reference Unallocated Budget Matches:** {unalloc_matches}/{len(sample_refs)}",
            ]
        )

    lines.extend(
        [
            "",
            "## Per-Case Verdicts",
            "",
            "| Case ID | Verdict | Evidence | Reasoning | Decision | Reason | Steps |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for r in results:
        reason_clean = r["reason"].replace("|", "/").replace("\n", " ")
        steps_clean = "; ".join(r["steps"]).replace("|", "/").replace("\n", " ")
        lines.append(
            f"| {r['case_id']} | {r['verdict']} | "
            f"{'PASS' if r['evidence_ok'] else 'FAIL'} | "
            f"{'PASS' if r['reasoning_ok'] else 'FAIL'} | "
            f"{'PASS' if r['decision_ok'] else 'FAIL'} | "
            f"{reason_clean} | {steps_clean} |"
        )

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return {
        "total": len(reqs),
        "header_ok": header_ok,
        "output_rows": len(out_rows),
        "pass": pass_cnt,
        "warn": warn_cnt,
        "fail": fail_cnt,
        "alloc_matches": alloc_matches if sample_refs else None,
    }
