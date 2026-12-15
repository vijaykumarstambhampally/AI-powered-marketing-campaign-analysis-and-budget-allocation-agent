"""Main entry point to run the marketing campaign planning agent and evaluator."""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import run_case  # noqa: E402
from config import (  # noqa: E402
    DATASET_DIR,
    EVALUATION_REPORT_PATH,
    OUTPUT_CSV_PATH,
    REQUIRED_CSV_COLUMNS,
    TRACES_DIR,
    USAGE_REPORT_PATH,
    get_max_workers,
)
from evaluator import evaluate_run  # noqa: E402
from llm_client import GLOBAL_USAGE  # noqa: E402
from usage_reporter import generate_usage_report  # noqa: E402


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=REQUIRED_CSV_COLUMNS,
            lineterminator="\n",
            quoting=csv.QUOTE_MINIMAL,
        )
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the campaign budget & creative agent.")
    parser.add_argument("--sample", action="store_true", help="Run on sample_marketing_requests.csv instead of marketing_requests.csv")
    parser.add_argument("--requests", type=Path, default=None, help="Custom input requests CSV path")
    parser.add_argument("--output", type=Path, default=None, help="Output CSV path (defaults to repo root output.csv, or code/evaluation/sample_run_output.csv with --sample)")
    parser.add_argument("--cases", type=str, default="", help="Comma-separated case_ids to run (subset)")
    parser.add_argument("--limit", type=int, default=0, help="Limit to first N requests")
    parser.add_argument("--workers", type=int, default=get_max_workers(), help="Parallel worker threads")
    parser.add_argument("--model", type=str, default="", help="Override GEMINI_MODEL and GEMINI_MEDIA_MODEL")
    parser.add_argument("--resume", action="store_true", help="Reuse completed traces in code/traces/ and only run missing cases")
    parser.add_argument("--skip-eval", action="store_true", help="Skip running evaluator after generation")
    args = parser.parse_args()

    if args.model:
        import os
        os.environ["GEMINI_MODEL"] = args.model
        os.environ["GEMINI_MEDIA_MODEL"] = args.model

    req_path = args.requests
    if req_path is None:
        req_path = DATASET_DIR / ("sample_marketing_requests.csv" if args.sample else "marketing_requests.csv")

    out_path = args.output
    if out_path is None:
        out_path = (CODE_DIR / "evaluation" / "sample_run_output.csv") if args.sample else OUTPUT_CSV_PATH

    with req_path.open("r", encoding="utf-8", newline="") as f:
        requests_list = list(csv.DictReader(f))

    if args.cases:
        want = {c.strip() for c in args.cases.split(",") if c.strip()}
        requests_list = [r for r in requests_list if r["case_id"] in want]
    if args.limit and args.limit > 0:
        requests_list = requests_list[: args.limit]

    if not requests_list:
        raise RuntimeError("No requests selected to run.")

    results_by_id: dict[str, dict[str, str]] = {}
    pending_requests = []

    if args.resume:
        from agent import _clean_number
        for r in requests_list:
            tp = TRACES_DIR / f"{r['case_id']}.json"
            if tp.is_file():
                try:
                    t = json.loads(tp.read_text(encoding="utf-8"))
                    fp = t.get("final_plan")
                    if fp and t.get("validation", {}).get("valid"):
                        for a in fp.get("allocations_json", []):
                            if "allocation_usd" in a and a["allocation_usd"] is not None:
                                a["allocation_usd"] = _clean_number(a["allocation_usd"])
                        results_by_id[r["case_id"]] = {
                            "case_id": r["case_id"],
                            "allocations_json": json.dumps(fp["allocations_json"], separators=(",", ":"), ensure_ascii=False),
                            "unallocated_budget_usd": str(_clean_number(fp["unallocated_budget_usd"])),
                            "decision_metrics_json": json.dumps(fp["decision_metrics_json"], separators=(",", ":"), ensure_ascii=False),
                            "creative_recommendations_json": json.dumps(fp["creative_recommendations_json"], separators=(",", ":"), ensure_ascii=False),
                            "comparisons_json": json.dumps(fp["comparisons_json"], separators=(",", ":"), ensure_ascii=False),
                            "evidence_refs_json": json.dumps(fp["evidence_refs_json"], separators=(",", ":"), ensure_ascii=False),
                            "rationale": " ".join(str(fp["rationale"]).split()),
                        }
                        continue
                except Exception:
                    pass
            pending_requests.append(r)
    else:
        GLOBAL_USAGE.reset()
        pending_requests = requests_list

    t0 = time.monotonic()
    total = len(pending_requests)
    print(f"Running {total} pending request(s) (reused {len(results_by_id)}) from {req_path.name} with {args.workers} worker(s)...", flush=True)

    errors: list[tuple[str, str]] = []
    done = 0

    if pending_requests:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            future_map = {pool.submit(run_case, row): row["case_id"] for row in pending_requests}
            for fut in as_completed(future_map):
                cid = future_map[fut]
                done += 1
                try:
                    res = fut.result()
                    results_by_id[cid] = res["csv_row"]
                    if done % 10 == 0 or done == total:
                        elapsed = time.monotonic() - t0
                        print(f"[{done}/{total}] completed {cid} ({elapsed:.1f}s)", flush=True)
                except Exception as exc:
                    errors.append((cid, str(exc)))
                    print(f"[{done}/{total}] ERROR on {cid}: {exc}", file=sys.stderr, flush=True)

    if errors:
        raise RuntimeError(f"{len(errors)} case(s) failed: {errors[:5]}")

    ordered_rows = [results_by_id[r["case_id"]] for r in requests_list]
    _write_csv(out_path, ordered_rows)
    print(f"Wrote {len(ordered_rows)} rows to {out_path}", flush=True)

    usage_summary = generate_usage_report(
        num_requests=len(ordered_rows),
        report_path=(CODE_DIR / "evaluation" / "sample_usage_report.md") if args.sample else USAGE_REPORT_PATH,
    )
    print(f"Usage summary: {json.dumps(usage_summary)}", flush=True)

    if not args.skip_eval:
        eval_summary = evaluate_run(
            requests_csv=req_path,
            output_csv=out_path,
            traces_dir=TRACES_DIR,
            report_path=(CODE_DIR / "evaluation" / "sample_evaluation.md") if args.sample else EVALUATION_REPORT_PATH,
            sample_reference_csv=(DATASET_DIR / "sample_output.csv") if args.sample else None,
        )
        print(f"Evaluation summary: {json.dumps(eval_summary)}", flush=True)


if __name__ == "__main__":
    main()
