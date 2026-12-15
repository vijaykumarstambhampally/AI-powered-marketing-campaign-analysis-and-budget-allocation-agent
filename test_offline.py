"""Offline unit checks for db_tools and evaluator without requiring API calls."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

import db_tools  # noqa: E402
import evaluator  # noqa: E402
from config import DATASET_DIR  # noqa: E402


def main() -> None:
    with (DATASET_DIR / "marketing_requests.csv").open("r", encoding="utf-8") as f:
        scored = {r["case_id"]: r for r in csv.DictReader(f)}

    for cid in ["case_36", "case_54", "case_59", "case_63", "case_76", "case_82", "case_145"]:
        r = scored[cid]
        m = db_tools.query_delivery_and_metrics(
            case_id=cid,
            as_of=r["as_of"],
            success_event=r["success_event"],
            secondary_metric=r["secondary_metric"],
            secondary_operator=r["secondary_operator"],
            secondary_limit_pct=float(r["secondary_limit_pct"]),
            objective=r["objective"],
            outcome_value_usd=float(r["outcome_value_usd"]) if r["outcome_value_usd"] else None,
            incentive_cost_usd=float(r["incentive_cost_usd"]) if r["incentive_cost_usd"] else None,
        )
        scope_reg = {sc["scope_id"]: sc["region"] for sc in m["scopes"]}
        print(f"=== {cid} ({r['objective']}, as_of={r['as_of']}) ===")
        for s in m["summary_by_ad_scope"]:
            print(
                " ",
                s["ad_variant_id"],
                s["scope_id"],
                scope_reg.get(s["scope_id"]),
                f"elig={s['eligible']}",
                f"eff_cap={s['effective_max_spend_usd']}",
                f"spend={s['spend_usd']}",
                f"out={s['qualifying_outcomes']}",
                f"prim={s['primary']}",
                f"sec={s['secondary']['value']} ({s['secondary']['status']}, meets={s['secondary']['meets_limit']})",
            )

    with (DATASET_DIR / "sample_marketing_requests.csv").open("r", encoding="utf-8") as f:
        sreqs = list(csv.DictReader(f))
    with (DATASET_DIR / "sample_output.csv").open("r", encoding="utf-8") as f:
        souts = {r["case_id"]: r for r in csv.DictReader(f)}

    rd_fail = 0
    for sr in sreqs:
        ev = evaluator.evaluate_case(sr, souts[sr["case_id"]], None)
        if not ev["reasoning_ok"] or not ev["decision_ok"]:
            print("SAMPLE EVAL ISSUE:", sr["case_id"], ev)
            rd_fail += 1
    print(f"Sample reasoning+decision failures across {len(sreqs)} worked plans: {rd_fail}")


if __name__ == "__main__":
    main()
