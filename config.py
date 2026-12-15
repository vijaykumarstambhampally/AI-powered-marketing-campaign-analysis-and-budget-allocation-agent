"""Configuration, environment loading, paths, and model pricing."""

from __future__ import annotations

import os
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CODE_DIR.parent
DATASET_DIR = REPO_ROOT / "dataset"
OUTPUT_CSV_PATH = REPO_ROOT / "output.csv"
TRACES_DIR = CODE_DIR / "traces"
EVALUATION_DIR = CODE_DIR / "evaluation"
CACHE_DIR = CODE_DIR / ".cache"
MEDIA_CACHE_PATH = CACHE_DIR / "media_descriptions.json"
USAGE_LOG_PATH = EVALUATION_DIR / "usage_events.jsonl"
USAGE_REPORT_PATH = EVALUATION_DIR / "usage_report.md"
EVALUATION_REPORT_PATH = EVALUATION_DIR / "evaluation.md"

REQUIRED_CSV_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]

# USD per 1,000,000 tokens (standard paid-tier rates; overrideable via env if needed).
MODEL_PRICING_PER_1M: dict[str, dict[str, float]] = {
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50, "cached_input": 0.03},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50, "cached_input": 0.025},
    "gemini-3.5-flash": {"input": 1.50, "output": 9.00, "cached_input": 0.15},
    "gemini-3.6-flash": {"input": 1.50, "output": 9.00, "cached_input": 0.15},
    "gemini-3.8-flash": {"input": 1.50, "output": 9.00, "cached_input": 0.15},
    "gemini-flash-latest": {"input": 1.50, "output": 9.00, "cached_input": 0.15},
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50, "cached_input": 0.03},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40, "cached_input": 0.01},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00, "cached_input": 0.125},
}


def load_dotenv_files() -> None:
    """Load key=value pairs from .env files without overriding existing env vars."""
    candidates = [REPO_ROOT / ".env", CODE_DIR / ".env"]
    for env_path in candidates:
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


load_dotenv_files()


def get_gemini_api_key() -> str:
    """Return configured Gemini API key or raise a clear configuration error."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key or key == "your_gemini_api_key_here":
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to .env at the repo root or export it in your environment."
        )
    return key


def get_gemini_model() -> str:
    m = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    if m == "gemini-2.5-flash":
        return "gemini-3.5-flash-lite"
    return m


def get_gemini_media_model() -> str:
    m = os.environ.get("GEMINI_MEDIA_MODEL", get_gemini_model()).strip()
    if m == "gemini-2.5-flash":
        return "gemini-3.5-flash-lite"
    return m


def get_max_workers() -> int:
    try:
        return max(1, int(os.environ.get("MAX_WORKERS", "8")))
    except ValueError:
        return 8


def get_timeout_seconds() -> int:
    try:
        return max(15, int(os.environ.get("GEMINI_TIMEOUT_SECONDS", "120")))
    except ValueError:
        return 120


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
) -> float:
    """Estimate USD cost for a model call given token counts."""
    rates = MODEL_PRICING_PER_1M.get(model)
    if rates is None:
        for prefix, candidate in MODEL_PRICING_PER_1M.items():
            if model.startswith(prefix):
                rates = candidate
                break
    if rates is None:
        rates = MODEL_PRICING_PER_1M["gemini-3.5-flash-lite"]

    uncached_input = max(0, prompt_tokens - cached_tokens)
    cost = (
        (uncached_input / 1_000_000.0) * rates["input"]
        + (cached_tokens / 1_000_000.0) * rates["cached_input"]
        + (output_tokens / 1_000_000.0) * rates["output"]
    )
    return cost
