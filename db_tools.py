"""Cutoff-aware SQLite queries, campaign brief lookup, and deterministic plan validation."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from config import DATASET_DIR


def _connect(db_name: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(DATASET_DIR / f"{db_name}.sqlite"))
    conn.row_factory = sqlite3.Row
    return conn


def _query(db_name: str, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    conn = _connect(db_name)
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


_BRIEF_INDEX: dict[str, Path] | None = None


def _get_brief_index() -> dict[str, Path]:
    global _BRIEF_INDEX
    if _BRIEF_INDEX is not None:
        return _BRIEF_INDEX
    idx: dict[str, Path] = {}
    brief_dir = DATASET_DIR / "campaign_briefs"
    for p in sorted(brief_dir.glob("*.md")):
        txt = p.read_text(encoding="utf-8")
        m = re.search(r"Campaign ID\*\*?\s*`?(campaign_\d+)`?", txt)
        if m:
            idx[m.group(1)] = p
    _BRIEF_INDEX = idx
    return idx


def get_campaign_brief(campaign_id: str) -> dict[str, Any]:
    """Retrieve the campaign brief markdown for campaign_id."""
    idx = _get_brief_index()
    p = idx.get(campaign_id)
    if not p:
        return {"error": f"No brief found for {campaign_id}"}
    return {
        "campaign_id": campaign_id,
        "brief_file": p.name,
        "content": p.read_text(encoding="utf-8").strip(),
    }


def get_case_scopes(case_id: str) -> list[dict[str, Any]]:
    """Return all case_scopes rows belonging to case_id."""
    return _query(
        "case_scopes",
        "SELECT * FROM case_scopes WHERE case_id = ? ORDER BY scope_id",
        (case_id,),
    )


def check_secondary_limit(
    value_pct: float | None, operator: str, limit_pct: float
) -> bool | None:
    """Evaluate secondary metric against operator and limit_pct."""
    if value_pct is None:
        return None
    if operator == "<=":
        return value_pct <= limit_pct + 1e-9
    if operator == "<":
        return value_pct < limit_pct - 1e-9
    if operator == ">=":
        return value_pct >= limit_pct - 1e-9
    if operator == ">":
        return value_pct > limit_pct + 1e-9
    return None


def _get_latest_outcome_reports(
    delivery_id: str, as_of: str
) -> list[dict[str, Any]]:
    rows = _query(
        "outcome_reports",
        """
        SELECT * FROM outcome_reports
        WHERE delivery_id = ? AND reported_on <= ?
        ORDER BY reported_on DESC, report_id DESC
        """,
        (delivery_id, as_of),
    )
    seen: set[str] = set()
    latest: list[dict[str, Any]] = []
    for r in rows:
        if r["event"] not in seen:
            seen.add(r["event"])
            latest.append(r)
    return latest


def _get_latest_secondary_reports(
    delivery_id: str, as_of: str
) -> list[dict[str, Any]]:
    rows = _query(
        "secondary_reports",
        """
        SELECT * FROM secondary_reports
        WHERE delivery_id = ? AND reported_on <= ?
        ORDER BY reported_on DESC, report_id DESC
        """,
        (delivery_id, as_of),
    )
    seen: set[str] = set()
    latest: list[dict[str, Any]] = []
    for r in rows:
        if r["metric"] not in seen:
            seen.add(r["metric"])
            latest.append(r)
    return latest


def _get_ad_limits_for_scope_ad(
    scope_id: str, ad_id: str, as_of: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    rows = _query(
        "ad_limits",
        """
        SELECT * FROM ad_limits
        WHERE scope_id = ? AND ad_id = ? AND reported_on <= ?
        ORDER BY effective_on DESC, reported_on DESC, limit_id DESC
        """,
        (scope_id, ad_id, as_of),
    )
    active = None
    upcoming = []
    for r in rows:
        if r["effective_on"] <= as_of:
            if active is None:
                active = r
        else:
            upcoming.append(r)
    return active, upcoming


def query_delivery_and_metrics(
    case_id: str,
    as_of: str,
    success_event: str,
    secondary_metric: str,
    secondary_operator: str,
    secondary_limit_pct: float,
    objective: str,
    outcome_value_usd: float | None = None,
    incentive_cost_usd: float | None = None,
) -> dict[str, Any]:
    """Retrieve all scopes, deliveries, outcome/secondary reports, ad limits, and computed metrics by as_of."""
    scopes = get_case_scopes(case_id)
    if not scopes:
        return {"case_id": case_id, "scopes": [], "deliveries": [], "summary_by_ad_scope": []}

    scope_map = {s["scope_id"]: s for s in scopes}
    placeholders = ",".join("?" for _ in scopes)
    deliveries = _query(
        "delivery_report",
        f"""
        SELECT * FROM delivery_report
        WHERE scope_id IN ({placeholders}) AND delivery_date <= ?
        ORDER BY scope_id, ad_id, delivery_date, delivery_id
        """,
        (*scope_map.keys(), as_of),
    )

    # Check which deliveries have video_segment_metrics visible by as_of
    vs_delivery_ids: set[str] = set()
    if deliveries:
        d_ph = ",".join("?" for _ in deliveries)
        vs_rows = _query(
            "video_segment_metrics",
            f"SELECT DISTINCT delivery_id FROM video_segment_metrics WHERE delivery_id IN ({d_ph}) AND reported_on <= ?",
            (*[d["delivery_id"] for d in deliveries], as_of),
        )
        vs_delivery_ids = {r["delivery_id"] for r in vs_rows}

    # Check which deliveries are part of ab_tests visible by as_of
    ab_map: dict[str, list[dict[str, Any]]] = {}
    if deliveries:
        d_ph = ",".join("?" for _ in deliveries)
        ab_rows = _query(
            "ab_tests",
            f"SELECT comparison_id, arm_id, delivery_id, reported_on FROM ab_tests WHERE delivery_id IN ({d_ph}) AND reported_on <= ?",
            (*[d["delivery_id"] for d in deliveries], as_of),
        )
        for r in ab_rows:
            ab_map.setdefault(r["delivery_id"], []).append(
                {"comparison_id": r["comparison_id"], "arm_id": r["arm_id"], "reported_on": r["reported_on"]}
            )

    enriched_deliveries: list[dict[str, Any]] = []
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for d in deliveries:
        did = d["delivery_id"]
        sid = d["scope_id"]
        ad_id = d["ad_id"]
        outcomes = _get_latest_outcome_reports(did, as_of)
        secondaries = _get_latest_secondary_reports(did, as_of)

        target_outcome = next(
            (o for o in outcomes if o["event"] == success_event and o["stage"] == "outcome"),
            None,
        )
        if target_outcome is None:
            target_outcome = next((o for o in outcomes if o["event"] == success_event), None)

        target_secondary = next(
            (s for s in secondaries if s["metric"] == secondary_metric),
            None,
        )

        # Ultra-compact per-delivery record to preserve IDs/funnel counts while minimizing tokens
        rec = {
            "delivery_id": d["delivery_id"],
            "scope_id": sid,
            "ad_id": ad_id,
            "date": d["delivery_date"],
            "impressions": d["impressions"],
            "clicks": d["clicks"],
            "spend_usd": d["spend_usd"],
            "funnel": [
                {"id": o["report_id"], "ev": o["event"], "n": o["count"]}
                for o in outcomes
                if o["stage"] == "funnel"
            ],
            "other_out": [
                {"id": o["report_id"], "ev": o["event"], "n": o["count"]}
                for o in outcomes
                if o["stage"] == "outcome" and o["event"] != success_event
            ],
            "has_vs": did in vs_delivery_ids,
        }
        if d["video_starts"] is not None:
            rec["v_starts"] = d["video_starts"]
        if ab_map.get(did):
            rec["ab"] = ab_map[did]
        enriched_deliveries.append(rec)
        grouped.setdefault((ad_id, sid), []).append(
            {
                **rec,
                "target_outcome_report": target_outcome,
                "target_secondary_report": target_secondary,
                "all_visible_outcome_reports": outcomes,
                "all_visible_secondary_reports": secondaries,
            }
        )

    # Also capture any ad_limits on (scope_id, ad_id) even if no delivery exists
    all_scope_limits: list[dict[str, Any]] = _query(
        "ad_limits",
        f"SELECT * FROM ad_limits WHERE scope_id IN ({placeholders}) AND reported_on <= ? ORDER BY effective_on DESC, reported_on DESC",
        (*scope_map.keys(), as_of),
    )

    summaries: list[dict[str, Any]] = []
    for (ad_id, sid), grp in sorted(grouped.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        sc = scope_map[sid]
        spend_usd = round(sum(float(x["spend_usd"]) for x in grp), 2)
        impressions = sum(int(x["impressions"]) for x in grp)
        clicks = sum(int(x["clicks"]) for x in grp)

        # Primary outcome aggregation
        out_reports = [x["target_outcome_report"] for x in grp]
        if any(r is None for r in out_reports):
            out_status = "unavailable"
            qualifying_outcomes = None
            out_settles_on = None
        elif any(r["count"] is None for r in out_reports):
            out_status = "pending"
            qualifying_outcomes = None
            out_settles_on = max((r["settles_on"] for r in out_reports if r["settles_on"]), default=None)
        else:
            out_status = "confirmed"
            qualifying_outcomes = sum(int(r["count"]) for r in out_reports)
            out_settles_on = None

        # Secondary metric aggregation
        sec_reports = [x["target_secondary_report"] for x in grp]
        if any(r is None for r in sec_reports):
            sec_status = "unavailable"
            sec_num = None
            sec_den = None
            sec_val = None
            sec_settles_on = None
            sec_window = None
        elif any(r["numerator"] is None for r in sec_reports):
            sec_status = "pending"
            sec_num = None
            sec_den = sum(int(r["denominator"]) for r in sec_reports if r["denominator"] is not None) or None
            sec_val = None
            sec_settles_on = max((r["settles_on"] for r in sec_reports if r["settles_on"]), default=None)
            sec_window = sec_reports[0]["window_days"]
        else:
            sec_num = sum(int(r["numerator"]) for r in sec_reports)
            sec_den = sum(int(r["denominator"]) for r in sec_reports)
            if sec_den == 0:
                sec_status = "unavailable"
                sec_val = None
            else:
                sec_status = "confirmed"
                sec_val = round(100.0 * sec_num / sec_den, 2)
            sec_settles_on = None
            sec_window = sec_reports[0]["window_days"]

        meets_limit = (
            check_secondary_limit(sec_val, secondary_operator, secondary_limit_pct)
            if sec_status == "confirmed"
            else None
        )

        # Compute primary metric value
        if objective == "cost_per_outcome":
            if out_status == "confirmed" and qualifying_outcomes and qualifying_outcomes > 0:
                prim_val: float | int | None = round(spend_usd / qualifying_outcomes, 2)
                prim_status = "confirmed"
            elif out_status == "confirmed":
                prim_val = None
                prim_status = "unavailable"
            else:
                prim_val = None
                prim_status = out_status
            prim_unit = "USD"
        elif objective == "max_confirmed_outcomes":
            prim_val = qualifying_outcomes
            prim_status = out_status
            prim_unit = "count"
        elif objective == "net_value":
            prim_unit = "USD"
            if out_status == "confirmed" and qualifying_outcomes is not None:
                if outcome_value_usd is not None:
                    unit_val = outcome_value_usd - (incentive_cost_usd or 0.0)
                    prim_val = round(qualifying_outcomes * unit_val - spend_usd, 2)
                    prim_status = "confirmed"
                else:
                    prim_val = None
                    prim_status = "needs_unit_value_from_terms"
            else:
                prim_val = None
                prim_status = out_status
        else:
            prim_val = None
            prim_status = out_status
            prim_unit = "USD"

        active_limit, upcoming_limits = _get_ad_limits_for_scope_ad(sid, ad_id, as_of)

        # Effective cap calculation
        caps = []
        if sc["eligible"] == 0:
            effective_cap = 0.0
        else:
            if sc["max_spend_usd"] is not None:
                caps.append(float(sc["max_spend_usd"]))
            if active_limit is not None and active_limit["max_spend_usd"] is not None:
                caps.append(float(active_limit["max_spend_usd"]))
            effective_cap = min(caps) if caps else None

        summaries.append(
            {
                "ad_variant_id": ad_id,
                "scope_id": sid,
                "eligible": bool(sc["eligible"]),
                "effective_max_spend_usd": effective_cap,
                "scope_max_spend_usd": sc["max_spend_usd"],
                "active_ad_limit": (
                    {
                        "limit_id": active_limit["limit_id"],
                        "max_spend_usd": active_limit["max_spend_usd"],
                        "remaining_capacity": active_limit["remaining_capacity"],
                        "effective_on": active_limit["effective_on"],
                        "reason": active_limit["reason"],
                    }
                    if active_limit
                    else None
                ),
                "upcoming_ad_limits": [
                    {
                        "limit_id": u["limit_id"],
                        "max_spend_usd": u["max_spend_usd"],
                        "effective_on": u["effective_on"],
                        "reason": u["reason"],
                    }
                    for u in upcoming_limits
                ] if upcoming_limits else [],
                "delivery_ids": [x["delivery_id"] for x in grp],
                "video_segment_delivery_ids": [x["delivery_id"] for x in grp if x.get("has_vs")],
                "spend_usd": spend_usd,
                "qualifying_outcomes": qualifying_outcomes,
                "outcomes_per_100_usd": (
                    round(100.0 * qualifying_outcomes / spend_usd, 2)
                    if qualifying_outcomes is not None and spend_usd > 0
                    else None
                ),
                "outcome_report_ids": [
                    x["target_outcome_report"]["report_id"]
                    for x in grp
                    if x["target_outcome_report"] is not None
                ],
                "outcome_status": out_status,
                "outcome_settles_on": out_settles_on,
                "primary": {
                    "name": objective,
                    "value": prim_val,
                    "unit": prim_unit,
                    "status": prim_status,
                },
                "secondary": {
                    "name": secondary_metric,
                    "value": sec_val,
                    "unit": "percent",
                    "numerator": sec_num,
                    "denominator": sec_den,
                    "window_days": sec_window,
                    "status": sec_status,
                    "settles_on": sec_settles_on,
                    "operator": secondary_operator,
                    "limit": secondary_limit_pct,
                    "meets_limit": meets_limit,
                },
                "secondary_report_ids": [
                    x["target_secondary_report"]["report_id"]
                    for x in grp
                    if x["target_secondary_report"] is not None
                ],
            }
        )

    # Sort summaries: eligible + secondary passing first, ordered by primary metric best-first
    def _sort_key(s: dict[str, Any]) -> tuple[Any, ...]:
        elig_rank = 0 if s["eligible"] else 1
        sec_rank = 0 if s["secondary"]["meets_limit"] is True else (1 if s["secondary"]["status"] == "pending" else 2)
        pv = s["primary"]["value"]
        if pv is None:
            prim_rank = 1e12
        elif objective == "cost_per_outcome":
            prim_rank = float(pv)
        else:
            prim_rank = -float(pv)
        return (elig_rank, sec_rank, prim_rank, s["scope_id"], s["ad_variant_id"])

    summaries.sort(key=_sort_key)

    return {
        "case_id": case_id,
        "as_of": as_of,
        "scopes": scopes,
        "all_visible_ad_limits": all_scope_limits,
        "summary_by_ad_scope": summaries,
        "deliveries": enriched_deliveries,
    }


def get_ab_tests(
    case_id: str,
    as_of: str,
    success_event: str,
    secondary_metric: str,
    secondary_operator: str,
    secondary_limit_pct: float,
) -> list[dict[str, Any]]:
    """Retrieve all completed/visible A/B comparisons linked to case_id by as_of."""
    scopes = get_case_scopes(case_id)
    if not scopes:
        return []
    sids = [s["scope_id"] for s in scopes]
    s_ph = ",".join("?" for _ in sids)
    deliveries = _query(
        "delivery_report",
        f"SELECT * FROM delivery_report WHERE scope_id IN ({s_ph}) AND delivery_date <= ?",
        (*sids, as_of),
    )
    if not deliveries:
        return []
    del_map = {d["delivery_id"]: d for d in deliveries}
    d_ph = ",".join("?" for _ in deliveries)
    ab_rows = _query(
        "ab_tests",
        f"SELECT * FROM ab_tests WHERE delivery_id IN ({d_ph}) AND reported_on <= ? ORDER BY comparison_id, arm_id, delivery_id",
        (*del_map.keys(), as_of),
    )
    if not ab_rows:
        return []

    by_comp: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for r in ab_rows:
        by_comp.setdefault(r["comparison_id"], {}).setdefault(r["arm_id"], []).append(r)

    results: list[dict[str, Any]] = []
    for comp_id, arms_dict in sorted(by_comp.items()):
        arms_out = []
        for arm_id, arm_rows in sorted(arms_dict.items()):
            dids = [r["delivery_id"] for r in arm_rows]
            dels = [del_map[did] for did in dids if did in del_map]
            spend = round(sum(float(d["spend_usd"]) for d in dels), 2)
            impr = sum(int(d["impressions"]) for d in dels)
            clicks = sum(int(d["clicks"]) for d in dels)
            ad_ids = sorted({d["ad_id"] for d in dels})
            scope_ids = sorted({d["scope_id"] for d in dels})

            # Outcomes
            out_reps = []
            for did in dids:
                reps = _get_latest_outcome_reports(did, as_of)
                match = next((o for o in reps if o["event"] == success_event and o["stage"] == "outcome"), None)
                if match is None:
                    match = next((o for o in reps if o["event"] == success_event), None)
                out_reps.append(match)
            if any(r is None for r in out_reps) or any(r["count"] is None for r in out_reps):
                outcomes = None
                cpo = None
            else:
                outcomes = sum(int(r["count"]) for r in out_reps)
                cpo = round(spend / outcomes, 2) if outcomes > 0 else None

            # Secondary
            sec_reps = []
            for did in dids:
                reps = _get_latest_secondary_reports(did, as_of)
                sec_reps.append(next((s for s in reps if s["metric"] == secondary_metric), None))
            if any(r is None for r in sec_reps) or any(r["numerator"] is None for r in sec_reps):
                sec_num = None
                sec_den = None
                sec_pct = None
                meets = None
            else:
                sec_num = sum(int(r["numerator"]) for r in sec_reps)
                sec_den = sum(int(r["denominator"]) for r in sec_reps)
                sec_pct = round(100.0 * sec_num / sec_den, 2) if sec_den > 0 else None
                meets = check_secondary_limit(sec_pct, secondary_operator, secondary_limit_pct)

            arms_out.append(
                {
                    "arm_id": arm_id,
                    "ad_ids": ad_ids,
                    "scope_ids": scope_ids,
                    "delivery_ids": dids,
                    "assignment_method": arm_rows[0]["assignment_method"],
                    "changed_element": arm_rows[0]["changed_element"],
                    "held_fixed": arm_rows[0]["held_fixed"],
                    "reported_on": arm_rows[0]["reported_on"],
                    "spend_usd": spend,
                    "impressions": impr,
                    "clicks": clicks,
                    "qualifying_outcomes": outcomes,
                    "cost_per_outcome_usd": cpo,
                    "outcome_report_ids": [r["report_id"] for r in out_reps if r],
                    "secondary_numerator": sec_num,
                    "secondary_denominator": sec_den,
                    "secondary_rate_pct": sec_pct,
                    "meets_limit": meets,
                    "secondary_report_ids": [r["report_id"] for r in sec_reps if r],
                }
            )
        results.append({"comparison_id": comp_id, "arms": arms_out})
    return results


def _ms_to_ts(ms: int) -> str:
    sec = ms / 1000.0
    mins = int(sec // 60)
    rem = sec - mins * 60
    if abs(rem - round(rem)) < 1e-6:
        return f"{mins:02d}:{int(round(rem)):02d}"
    return f"{mins:02d}:{rem:04.1f}"


def get_video_segments(delivery_id: str, as_of: str) -> list[dict[str, Any]]:
    """Retrieve video segment engagement metrics for a delivery_id visible by as_of."""
    rows = _query(
        "video_segment_metrics",
        """
        SELECT * FROM video_segment_metrics
        WHERE delivery_id = ? AND reported_on <= ?
        ORDER BY segment_start_ms, segment_end_ms
        """,
        (delivery_id, as_of),
    )
    out = []
    for r in rows:
        starts = r["playbacks_at_start"]
        cta = r["cta_clicks"]
        rate = round(100.0 * cta / starts, 2) if (starts and cta is not None) else None
        out.append(
            {
                **r,
                "timestamp_range": f"{_ms_to_ts(r['segment_start_ms'])}–{_ms_to_ts(r['segment_end_ms'])}",
                "cta_clicks_per_100_starts": rate,
            }
        )
    return out


def get_delivery_by_id(delivery_id: str, as_of: str) -> dict[str, Any]:
    """Look up a specific delivery_id (including peer/past campaign reference extracts) visible by as_of."""
    rows = _query(
        "delivery_report",
        "SELECT * FROM delivery_report WHERE delivery_id = ? AND delivery_date <= ?",
        (delivery_id, as_of),
    )
    if not rows:
        return {"error": f"Delivery {delivery_id} not found or after cutoff {as_of}"}
    d = rows[0]
    scope = _query("case_scopes", "SELECT * FROM case_scopes WHERE scope_id = ?", (d["scope_id"],))
    ad = _query("ads", "SELECT * FROM ads WHERE ad_id = ?", (d["ad_id"],))
    outcomes = _get_latest_outcome_reports(delivery_id, as_of)
    secondaries = _get_latest_secondary_reports(delivery_id, as_of)
    return {
        "delivery": d,
        "scope": scope[0] if scope else None,
        "ad": ad[0] if ad else None,
        "outcome_reports": outcomes,
        "secondary_reports": secondaries,
    }


def get_ads_catalog(campaign_id: str, ad_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Return ad copy, CTA, media_path, ad_source, and brand for campaign_id (and/or specific ad_ids)."""
    if ad_ids:
        ph = ",".join("?" for _ in ad_ids)
        return _query(
            "ads",
            f"SELECT * FROM ads WHERE campaign_id = ? OR ad_id IN ({ph}) ORDER BY ad_source, ad_id",
            (campaign_id, *ad_ids),
        )
    return _query(
        "ads",
        "SELECT * FROM ads WHERE campaign_id = ? ORDER BY ad_source, ad_id",
        (campaign_id,),
    )


def validate_plan(case_row: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """Deterministically validate a proposed campaign plan against SQLite ground truth and output contract."""
    errors: list[str] = []
    warnings: list[str] = []

    case_id = case_row["case_id"]
    as_of = case_row["as_of"]
    budget = float(case_row["budget_usd"])
    success_event = case_row["success_event"]
    sec_metric = case_row["secondary_metric"]
    sec_op = case_row["secondary_operator"]
    sec_limit = float(case_row["secondary_limit_pct"])
    objective = case_row["objective"]
    val_usd = float(case_row["outcome_value_usd"]) if case_row.get("outcome_value_usd") not in (None, "") else None
    inc_usd = float(case_row["incentive_cost_usd"]) if case_row.get("incentive_cost_usd") not in (None, "") else None

    required_keys = [
        "allocations_json",
        "unallocated_budget_usd",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
        "rationale",
    ]
    for k in required_keys:
        if k not in plan:
            errors.append(f"Missing top-level field: {k}")
    if errors:
        return {"valid": False, "errors": errors, "warnings": warnings}

    list_fields = [
        "allocations_json",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
    ]
    for lf in list_fields:
        if not isinstance(plan[lf], list) or not all(isinstance(x, dict) for x in plan[lf]):
            errors.append(f"{lf} must be a JSON array of objects.")

    if not isinstance(plan["rationale"], str) or not plan["rationale"].strip():
        errors.append("rationale must be a non-empty string.")

    try:
        unalloc = float(plan["unallocated_budget_usd"])
    except (TypeError, ValueError):
        errors.append("unallocated_budget_usd must be numeric.")
        unalloc = 0.0

    if unalloc < -1e-6:
        errors.append(f"unallocated_budget_usd cannot be negative: {unalloc}")

    if errors:
        return {"valid": False, "errors": errors, "warnings": warnings}

    metrics_data = query_delivery_and_metrics(
        case_id=case_id,
        as_of=as_of,
        success_event=success_event,
        secondary_metric=sec_metric,
        secondary_operator=sec_op,
        secondary_limit_pct=sec_limit,
        objective=objective,
        outcome_value_usd=val_usd,
        incentive_cost_usd=inc_usd,
    )
    scopes_by_id = {s["scope_id"]: s for s in metrics_data["scopes"]}
    summary_by_key = {
        (s["ad_variant_id"], s["scope_id"]): s for s in metrics_data["summary_by_ad_scope"]
    }
    campaign_ads = {
        a["ad_id"]: a for a in get_ads_catalog(case_row["campaign_id"]) if a["ad_source"] == "campaign"
    }

    total_alloc = 0.0
    spend_per_scope: dict[str, float] = {}
    seen_alloc_pairs: set[tuple[str, str]] = set()

    for idx, a in enumerate(plan["allocations_json"]):
        ad_id = a.get("ad_variant_id")
        sc_obj = a.get("scope")
        sid = sc_obj.get("scope_id") if isinstance(sc_obj, dict) else None
        amt = a.get("allocation_usd")
        if not ad_id or not sid or amt is None:
            errors.append(f"Allocation[{idx}] missing ad_variant_id, scope.scope_id, or allocation_usd.")
            continue
        try:
            amt_f = float(amt)
        except (TypeError, ValueError):
            errors.append(f"Allocation[{idx}] allocation_usd is not numeric: {amt}")
            continue
        if amt_f <= 0:
            errors.append(f"Allocation[{idx}] allocation_usd must be > 0 (got {amt_f}).")
        if (ad_id, sid) in seen_alloc_pairs:
            errors.append(f"Duplicate allocation for ({ad_id}, {sid}). Combine into one entry.")
        seen_alloc_pairs.add((ad_id, sid))

        total_alloc += amt_f
        spend_per_scope[sid] = spend_per_scope.get(sid, 0.0) + amt_f

        if sid not in scopes_by_id:
            errors.append(f"Allocation[{idx}] scope_id {sid} does not belong to {case_id}.")
            continue
        if scopes_by_id[sid]["eligible"] != 1:
            errors.append(f"Allocation[{idx}] scope_id {sid} is ineligible (eligible=0).")
        if ad_id not in campaign_ads:
            errors.append(f"Allocation[{idx}] ad_variant_id {ad_id} is not a campaign ad for {case_row['campaign_id']}.")

        summ = summary_by_key.get((ad_id, sid))
        if summ is None:
            errors.append(f"Allocation[{idx}] ({ad_id}, {sid}) has no historical delivery by {as_of}.")
            continue

        sec = summ["secondary"]
        if sec["status"] != "confirmed":
            errors.append(
                f"Allocation[{idx}] ({ad_id}, {sid}) secondary metric status is '{sec['status']}', not 'confirmed'."
            )
        elif sec["meets_limit"] is not True:
            errors.append(
                f"Allocation[{idx}] ({ad_id}, {sid}) fails secondary limit ({sec['value']}% {sec_op} {sec_limit}%)."
            )

        if summ["outcome_status"] != "confirmed":
            errors.append(
                f"Allocation[{idx}] ({ad_id}, {sid}) outcome status is '{summ['outcome_status']}', not 'confirmed'."
            )
        elif summ["qualifying_outcomes"] == 0:
            errors.append(
                f"Allocation[{idx}] ({ad_id}, {sid}) has 0 confirmed qualifying outcomes."
            )

        active_lim = summ["active_ad_limit"]
        if active_lim is not None and active_lim["max_spend_usd"] is not None:
            if amt_f > float(active_lim["max_spend_usd"]) + 1e-6:
                errors.append(
                    f"Allocation[{idx}] ({ad_id}, {sid})=${amt_f} exceeds active ad_limit ${active_lim['max_spend_usd']} ({active_lim['limit_id']})."
                )

        # Catch common mistake: subtracting historical spend_usd from cap or budget
        hist_spend = float(summ["spend_usd"])
        eff_cap = summ["effective_max_spend_usd"]
        if hist_spend > 0:
            if eff_cap is not None and abs(amt_f - (float(eff_cap) - hist_spend)) < 0.05 and abs(amt_f - float(eff_cap)) > 0.05:
                errors.append(
                    f"Allocation[{idx}] ({ad_id}, {sid})=${amt_f} appears to subtract historical spend_usd (${hist_spend}) from cap (${eff_cap}). Caps are fresh ceilings for this decision—do not subtract historical spend_usd."
                )
            if abs(amt_f - (budget - hist_spend)) < 0.05 and abs(amt_f - budget) > 0.05:
                errors.append(
                    f"Allocation[{idx}] ({ad_id}, {sid})=${amt_f} appears to subtract historical spend_usd (${hist_spend}) from budget (${budget}). Do not subtract historical spend_usd."
                )

    for sid, sp in spend_per_scope.items():
        sc = scopes_by_id.get(sid)
        if sc and sc["max_spend_usd"] is not None and sp > float(sc["max_spend_usd"]) + 1e-6:
            errors.append(
                f"Total allocated to {sid} (${sp}) exceeds scope max_spend_usd (${sc['max_spend_usd']})."
            )

    if abs((total_alloc + unalloc) - budget) > 1e-4:
        errors.append(
            f"Budget mismatch: sum(allocations)={total_alloc} + unallocated={unalloc} != budget={budget}."
        )

    # Check decision_metrics_json sanity
    for idx, dm in enumerate(plan["decision_metrics_json"]):
        ad_id = dm.get("ad_variant_id")
        sc_obj = dm.get("scope")
        sid = sc_obj.get("scope_id") if isinstance(sc_obj, dict) else None
        if not ad_id or not sid:
            errors.append(f"decision_metrics_json[{idx}] missing ad_variant_id or scope.scope_id.")
            continue
        prim = dm.get("primary") or {}
        sec = dm.get("secondary") or {}
        if prim.get("status") not in {"confirmed", "pending", "unavailable", "partial_window", "projected"}:
            errors.append(f"decision_metrics_json[{idx}].primary.status invalid: {prim.get('status')}")
        if sec.get("status") not in {"confirmed", "pending", "unavailable", "partial_window", "projected"}:
            errors.append(f"decision_metrics_json[{idx}].secondary.status invalid: {sec.get('status')}")
        summ = summary_by_key.get((ad_id, sid))
        if summ is None:
            errors.append(
                f"decision_metrics_json[{idx}] ({ad_id}, {sid}) has no delivery at cutoff {as_of}. Only report existing deliveries."
            )
            continue
        if prim.get("status") == "confirmed" and summ["primary"]["status"] == "confirmed":
            db_pv = summ["primary"]["value"]
            if db_pv is not None and (prim.get("value") is None or abs(float(prim["value"]) - float(db_pv)) > 0.05):
                errors.append(
                    f"decision_metrics_json[{idx}] ({ad_id}, {sid}) primary.value={prim.get('value')} does not match DB value {db_pv}. Report observed historical value (put stress-test/what-if calculations in rationale, not decision_metrics_json)."
                )
        if summ is not None and sec.get("status") == "confirmed" and summ["secondary"]["status"] == "confirmed":
            db_sv = summ["secondary"]["value"]
            db_ml = summ["secondary"]["meets_limit"]
            if db_sv is not None and (sec.get("value") is None or abs(float(sec["value"]) - float(db_sv)) > 0.05):
                errors.append(
                    f"decision_metrics_json[{idx}] ({ad_id}, {sid}) secondary.value={sec.get('value')} does not match DB value {db_sv}. Report observed historical value (put stress-test calculations in rationale)."
                )
            if sec.get("meets_limit") is not db_ml:
                errors.append(
                    f"decision_metrics_json[{idx}] ({ad_id}, {sid}) secondary.meets_limit={sec.get('meets_limit')} != DB {db_ml}."
                )
        elif sec.get("status") == "confirmed" and sec.get("value") is not None:
            expected_meets = check_secondary_limit(float(sec["value"]), sec_op, sec_limit)
            if sec.get("meets_limit") is not expected_meets:
                warnings.append(
                    f"decision_metrics_json[{idx}] secondary.meets_limit={sec.get('meets_limit')} vs expected={expected_meets} for {sec['value']} {sec_op} {sec_limit}."
                )

    # Check allocation fill-order among funded placements (higher efficiency must fill cap before lower efficiency)
    if objective == "cost_per_outcome" and len(plan["allocations_json"]) >= 2:
        funded_items = []
        for a in plan["allocations_json"]:
            sm = summary_by_key.get((a["ad_variant_id"], a["scope"]["scope_id"]))
            if sm and sm["primary"]["value"] is not None:
                funded_items.append((float(sm["primary"]["value"]), float(a["allocation_usd"]), sm))
        for i in range(len(funded_items)):
            for j in range(len(funded_items)):
                cpo_better, amt_better, sm_better = funded_items[i]
                cpo_worse, amt_worse, sm_worse = funded_items[j]
                cap_better = sm_better["effective_max_spend_usd"]
                if (
                    cpo_better < cpo_worse - 1e-4
                    and cap_better is not None
                    and amt_better < cap_better - 1e-4
                    and amt_worse > 0
                ):
                    errors.append(
                        f"Suboptimal fill order: ({sm_better['ad_variant_id']}, {sm_better['scope_id']}) has better cost_per_outcome (${cpo_better} vs ${cpo_worse}) but only received ${amt_better} out of its ${cap_better} cap while ${amt_worse} went to ({sm_worse['ad_variant_id']}, {sm_worse['scope_id']}). Fill the most efficient passing placement up to its cap first."
                    )

    # Warn if a strictly better passing candidate in the same scope was bypassed (skip for indivisible block bookings where projected block outcomes differ from raw historical counts)
    is_block_case = bool(re.search(r"Book at most one complete block|reservations are full-budget alternatives", case_row.get("question", ""), re.I))
    funded_amounts = {
        (a["ad_variant_id"], a["scope"]["scope_id"]): float(a["allocation_usd"])
        for a in plan["allocations_json"]
    }
    for a in ([] if is_block_case else plan["allocations_json"]):
        ad_id = a["ad_variant_id"]
        sid = a["scope"]["scope_id"]
        chosen = summary_by_key.get((ad_id, sid))
        if not chosen or chosen["primary"]["value"] is None:
            continue
        for cand in metrics_data["summary_by_ad_scope"]:
            if cand["scope_id"] != sid or cand["ad_variant_id"] == ad_id:
                continue
            cand_cap = cand["effective_max_spend_usd"]
            if (cand["ad_variant_id"], sid) in funded_amounts:
                if cand_cap is None or funded_amounts[(cand["ad_variant_id"], sid)] >= cand_cap - 1e-4:
                    continue
            if (
                cand["eligible"]
                and cand["secondary"]["status"] == "confirmed"
                and cand["secondary"]["meets_limit"] is True
                and cand["primary"]["status"] == "confirmed"
                and cand["primary"]["value"] is not None
                and (cand["effective_max_spend_usd"] is None or cand["effective_max_spend_usd"] > 0)
            ):
                better = (
                    (objective == "cost_per_outcome" and float(cand["primary"]["value"]) < float(chosen["primary"]["value"]) - 1e-4)
                    or (objective in ("max_confirmed_outcomes", "net_value") and float(cand["primary"]["value"]) > float(chosen["primary"]["value"]) + 1e-4)
                )
                if better:
                    warnings.append(
                        f"In {sid}, {cand['ad_variant_id']} has better {objective} ({cand['primary']['value']} vs {chosen['primary']['value']}) and passes secondary limits; only prefer {ad_id} if {cand['ad_variant_id']} is disqualified by a creative/placement/minimum-outcome/block rule in the question."
                    )

    # Check creative_recommendations_json schema
    for idx, cr in enumerate(plan["creative_recommendations_json"]):
        if "ad_variant_id" not in cr:
            errors.append(f"creative_recommendations_json[{idx}] must include 'ad_variant_id' (string or null).")
        if not cr.get("element") or not cr.get("proposed_change"):
            errors.append(f"creative_recommendations_json[{idx}] must have non-empty 'element' and 'proposed_change'.")

    # Check comparisons_json schema
    for idx, cp in enumerate(plan["comparisons_json"]):
        st = cp.get("status")
        if st not in {"analyzed", "proposed"}:
            errors.append(f"comparisons_json[{idx}].status must be 'analyzed' or 'proposed'.")
        for lf in ("arms", "varied", "held_fixed"):
            val_lf = cp.get(lf)
            if not isinstance(val_lf, list) or not all(isinstance(s, str) for s in val_lf):
                errors.append(f"comparisons_json[{idx}].{lf} must be a list of strings.")
        if st == "analyzed":
            if not cp.get("comparison_id") or not cp.get("finding"):
                errors.append(f"comparisons_json[{idx}] (analyzed) must include non-empty 'comparison_id' and 'finding'.")
        elif st == "proposed":
            if cp.get("comparison_id") is not None:
                errors.append(f"comparisons_json[{idx}] (proposed) must have 'comparison_id': null.")
            if not cp.get("decision_rule"):
                errors.append(f"comparisons_json[{idx}] (proposed) must include 'decision_rule'.")

    # Check evidence_refs_json non-empty and structured
    if not plan["evidence_refs_json"]:
        errors.append("evidence_refs_json must not be empty.")
    for idx, ref in enumerate(plan["evidence_refs_json"]):
        if not ref.get("source_id") or not ref.get("detail"):
            errors.append(f"evidence_refs_json[{idx}] must have non-empty source_id and detail.")

    return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings}
