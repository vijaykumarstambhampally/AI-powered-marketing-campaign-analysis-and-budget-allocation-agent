"""Standalone evaluator CLI entry point."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from config import DATASET_DIR, EVALUATION_REPORT_PATH, OUTPUT_CSV_PATH, TRACES_DIR  # noqa: E402
from evaluator import evaluate_run  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate agent output.csv and traces.")
    parser.add_argument("--sample", action="store_true", help="Evaluate against sample_marketing_requests.csv and sample_output.csv")
    parser.add_argument("--requests", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=OUTPUT_CSV_PATH)
    parser.add_argument("--traces", type=Path, default=TRACES_DIR)
    parser.add_argument("--report", type=Path, default=EVALUATION_REPORT_PATH)
    args = parser.parse_args()

    req_csv = args.requests
    sample_ref = None
    if args.sample:
        req_csv = req_csv or (DATASET_DIR / "sample_marketing_requests.csv")
        sample_ref = DATASET_DIR / "sample_output.csv"

    summary = evaluate_run(
        requests_csv=req_csv,
        output_csv=args.output,
        traces_dir=args.traces,
        report_path=args.report,
        sample_reference_csv=sample_ref,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
